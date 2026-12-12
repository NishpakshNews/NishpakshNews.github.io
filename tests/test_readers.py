"""Reader features (owner, Oct 9 2026): places, people, notifications, the recap, audio, videos, feed fields."""
import datetime as dt
import json

from nishpaksh import audio, notify, people, places, videos
from nishpaksh.db import (Store, audio_files, audio_requests, follows, insert, notifications, published,
                          push_subscriptions, recaps, select, story_links)
from nishpaksh.feed import card


def _store(tmp_path):
    s = Store(f"sqlite:///{tmp_path / 'r.db'}")
    s.init()
    return s


def _payload(head, sents, cat=None, pl=None, ppl=None, parents=None):
    paras = [[{"text": t, "class": c, "ids": [k]} for k, (t, c) in enumerate(sents)]]
    return {"headline": head, "narrative": {"paragraphs": paras, "section_keys": ["news"]},
            "category": cat or {}, "places": pl or [], "people": ppl or [], "parents": parents or [],
            "counts": {"independent_sources": 4},
            "timeline": [], "undated": [{"id": 1, "kind": "event", "text": sents[0][0], "speaker": None}],
            "contested": [], "established": [], "context": []}


def _publish(store, sid, at, payload, hi=None):
    store.exec(insert(published).values(story_id=sid, version=1, updated_at=at, headline_en=payload["headline"],
                                        headline_hi=hi or payload["headline"], payload_en=payload,
                                        payload_hi=dict(payload, headline=hi or payload["headline"])))


def test_places_are_kept_only_when_the_article_names_them():
    text = "Police in Gurugram arrested two men. The Centre said in New Delhi it would act."
    assert places.confirm(["haryana", "delhi", "kerala"], text) == ["haryana"]       # New Delhi alone is not Delhi
    assert places.confirm(["Delhi"], "A fire in north Delhi killed three.") == ["delhi"]
    assert places.confirm(["uttar pradesh"], "लखनऊ में बारिश") == ["uttar-pradesh"]   # a city, in Hindi
    assert places.confirm(["atlantis"], "Atlantis") == []


def test_people_without_titles_and_counted_by_surname():
    p = _payload("Supreme Court issues notice to Jharkhand DGP Tadasha Mishra",
                 [("The Supreme Court issued a notice to Jharkhand DGP Tadasha Mishra on Friday.", "established"),
                  ("Mishra did not reply, and Authorities said the hearing is next week.", "single")])
    p["undated"] = [{"id": 1, "kind": "event", "text": p["narrative"]["paragraphs"][0][0]["text"], "speaker": None},
                    {"id": 2, "kind": "claim", "text": "Mishra did not reply", "speaker": "Chief Justice Surya Kant"}]
    got = people.from_payload(p)
    assert "Tadasha Mishra" in got and "Supreme Court" in got
    assert "Authorities" not in got and not any("DGP" in g for g in got)
    assert people.matches("mishra", got) and not people.matches("modi", got)


def test_a_new_article_notifies_its_followers_once(tmp_path):
    s = _store(tmp_path)
    t0 = dt.datetime(2026, 10, 9, 10, 0)
    assert notify.queue_articles(s, t0) == 0                  # the first look only sets the starting point
    for reader, kind, key in [("r1", "section", "justice/courts"), ("r2", "place", "haryana"),
                              ("r3", "entity", "mishra"), ("r4", "section", "world"), ("r5", "story", "100"),
                              ("r6", "section", "business/domains/hr")]:
        s.exec(insert(follows).values(reader=reader, kind=kind, key=key))
    _publish(s, 200, t0 + dt.timedelta(minutes=5),
             _payload("Court orders Haryana DGP Tadasha Mishra to appear", [("The court ordered it.", "established"),
                                                                            ("He will appear.", "single")],
                      cat={"primary": ["justice"], "secondary": ["courts"]}, pl=["haryana"], ppl=["Tadasha Mishra"],
                      parents=[{"story_id": 100, "headline": "earlier"}]))
    _publish(s, 201, t0 + dt.timedelta(minutes=6),
             _payload("TCS to cut 12,000 jobs", [("TCS said it would cut jobs.", "established")],
                      cat={"primary": ["business"], "secondary": ["companies", "domains"], "tertiary": ["hr"]}))
    assert notify.queue_articles(s, t0 + dt.timedelta(minutes=10)) == 5
    rows = {(r["reader"], r["ref"]): r for r in s.rows(select(notifications))}
    assert set(rows) == {("r1", "200"), ("r2", "200"), ("r3", "200"), ("r5", "200"), ("r6", "201")}
    assert "Courts" in rows[("r1", "200")]["body"] and "50% established" in rows[("r1", "200")]["body"]
    assert rows[("r5", "200")]["body"].startswith("Update to a story you follow")
    assert notify.queue_articles(s, t0 + dt.timedelta(minutes=20)) == 0     # never twice

    s.exec(insert(push_subscriptions).values(endpoint="https://push/a", reader="r1", p256dh="k", auth="a", lang="en", failures=0))
    s.exec(insert(push_subscriptions).values(endpoint="https://push/gone", reader="r1", p256dh="k", auth="a", lang="en", failures=0))
    sent = []
    st = notify.send_pending(s, t0 + dt.timedelta(minutes=21),
                             pusher=lambda sub, data: (sent.append((sub["endpoint"], data["title"])), 410 if "gone" in sub["endpoint"] else 201)[1])
    assert st["pushed"] == 1 and st["gone"] == 1 and st["notifications"] == 5
    assert [e for e, _ in sent].count("https://push/a") == 1
    assert len(s.rows(select(push_subscriptions))) == 1
    assert all(r["sent_at"] for r in s.rows(select(notifications)))


def test_the_daily_recap_is_made_once_late_in_the_ist_day(tmp_path):
    s = _store(tmp_path)
    s.exec(insert(follows).values(reader="r1", kind="recap", key="daily"))
    day = dt.datetime(2026, 10, 9, 4, 0)                       # 09:30 IST
    _publish(s, 300, day, _payload("One", [("First lead.", "established"), ("Second.", "single")]), hi="एक")
    _publish(s, 301, day + dt.timedelta(hours=5), _payload("Two", [("Lead two.", "developing")]))
    assert notify.make_recap(s, day + dt.timedelta(hours=6)) is None          # 15:30 IST: not yet
    late = dt.datetime(2026, 10, 9, 17, 50)                    # 23:20 IST
    assert notify.make_recap(s, late) == "2026-10-09"
    assert notify.make_recap(s, late + dt.timedelta(minutes=30)) is None      # once a day
    r = s.one(select(recaps))
    assert [x["id"] for x in r["payload_en"]["stories"]] == [300, 301]
    assert r["payload_hi"]["stories"][0]["h"] == "एक"
    # no model: each story is told by its lead's first sentence, in its colour
    sec = r["payload_en"]["sections"][0]
    assert sec["key"] == "more" and sec["sents"][0] == {"t": "First lead.", "c": "established", "id": 300}
    n = s.one(select(notifications))
    assert n["kind"] == "recap" and n["url"].endswith("#/recap/2026-10-09")


class FakeVoices:
    def __init__(self, n=50):
        self.n = n
        self.calls = []

    def left(self):
        return self.n - len(self.calls)

    def speak(self, text, lang):
        if self.left() <= 0:
            return None
        self.calls.append((text, lang))
        return b"\x00\x00" * (audio.RATE * max(1, len(text) // 100)), "gemini-tts-test"


def test_audio_is_made_once_per_story_and_language_and_its_readers_are_told(tmp_path):
    s = _store(tmp_path)
    p = _payload("Headline here", [("A first sentence.", "established"), ("A second one.", "single")])
    p["narrative"]["paragraphs"].append([{"text": "Background line.", "class": "established"}])
    p["narrative"]["section_keys"] = ["news", "background"]
    _publish(s, 400, dt.datetime(2026, 10, 9, 10), p)
    for reader in ("a", "b"):
        s.exec(insert(audio_requests).values(reader=reader, story_id=400, lang="en", status="queued",
                                             requested_at=dt.datetime(2026, 10, 9, 11)))
    units = audio.article_units("Headline here", p, "en")
    assert [u["text"] for u in units] == ["Headline here", "A first sentence.", "A second one.", "Background.",
                                          "Background line."]
    assert [(u["p"], u["s"]) for u in units] == [(-1, -1), (0, 0), (0, 1), (1, -1), (1, 0)]
    out = tmp_path / "audio"
    v = FakeVoices()
    st = audio.work(s, out, v, encoder=lambda pcm, path: path.write_bytes(b"m4a"))
    assert st["made"] == ["400-en"]
    assert len(v.calls) == 1                                   # one chunk; two requests, one audio
    tm = json.loads((out / "400-en.json").read_text())
    assert [u["t"] for u in tm["units"]] == sorted(u["t"] for u in tm["units"]) and tm["units"][0]["t"] == 0
    assert {r["status"] for r in s.rows(select(audio_requests))} == {"done"}
    assert {(r["reader"], r["kind"], r["ref"]) for r in s.rows(select(notifications))} == {("a", "audio", "400-en"), ("b", "audio", "400-en")}
    assert s.one(select(audio_files))["url"] == "/audio/400-en.m4a"
    # nothing left to do; once the article leaves the live pages, its audio goes
    assert audio.work(s, out, v, encoder=lambda pcm, path: None)["made"] == []
    from nishpaksh.db import delete
    s.exec(delete(published).where(published.c.story_id == 400))
    assert audio.prune(s, out) == 1 and not list(out.glob("400-en.*"))


def test_audio_waits_when_the_day_has_too_few_calls_left(tmp_path):
    s = _store(tmp_path)
    p = _payload("H", [("x " * 400, "established")] * 6)
    _publish(s, 401, dt.datetime(2026, 10, 9, 10), p)
    s.exec(insert(audio_requests).values(reader="a", story_id=401, lang="hi", status="queued", requested_at=dt.datetime(2026, 10, 9, 11)))
    v = FakeVoices(n=1)
    st = audio.work(s, tmp_path / "o", v, encoder=lambda pcm, path: None)
    assert st["made"] == [] and st["waiting"] == 1 and v.calls == []          # no half-made audio
    assert s.one(select(audio_requests))["status"] == "queued"


def test_timing_shares_each_chunk_by_length():
    units = [{"text": "a" * 88, "p": 0, "s": 0}, {"text": "b" * 188, "p": 0, "s": 1}]
    tm = audio.timing([units], [10.0])
    assert tm[0]["t"] == 0 and 3.0 < tm[1]["t"] < 3.5


def test_videos_are_fetched_once_for_new_articles(tmp_path):
    """Oct 12 2026 design: two vague searches (English, Hindi), one details call, language only when sure."""
    s = _store(tmp_path)
    _publish(s, 500, dt.datetime.utcnow(), _payload("Floods in Assam", [("Floods.", "established")]), hi="असम में बाढ़")
    asked, details = [], []
    found = [{"id": {"videoId": "e1"}, "snippet": {"title": "Floods in Assam &amp; Bihar", "channelTitle": "PIB India",
                                                  "channelId": "pib", "publishedAt": "2026-10-09T10:00:00Z"}},
             {"id": {"videoId": "h1"}, "snippet": {"title": "असम में बाढ़ से हालात खराब, राहत के लिए सेना तैनात",
                                                  "channelTitle": "Some Channel", "channelId": "sc",
                                                  "publishedAt": "2026-10-09T11:00:00Z"}},
             {"id": {"videoId": "b1"}, "snippet": {"title": "অসমে বন্যা", "channelTitle": "Bangla",
                                                  "channelId": "bn", "publishedAt": "2026-10-09T11:00:00Z"}}]

    class R:
        def __init__(self, items):
            self.items = items

        def raise_for_status(self):
            pass

        def json(self):
            return {"items": self.items}

    def get(url, params, timeout):
        if "id" in params:                                     # the details call: language tags
            details.append(params["id"])
            return R([{"id": "e1", "snippet": {"defaultAudioLanguage": "en"}}])
        asked.append((params["relevanceLanguage"], params["q"]))
        return R(found)
    assert videos.fetch_new(s, key="k", get=get) == [500]
    assert [l for l, _ in asked][:2] == ["en", "hi"] and len(details) == 1
    from nishpaksh.db import videos as vt
    items = s.one(select(vt))["items"]
    got = {v["id"]: v["lang"] for v in items}
    assert got == {"e1": "en", "h1": "hi"}                      # the Bengali video is never shown
    assert videos.fetch_new(s, key="k", get=get) == []         # once
    assert videos.fetch_new(s, key="", get=get) == []          # no key: nothing


def test_videos_follow_the_ongoing_story_through_the_thread_and_skip_shorts(tmp_path):
    """Owner, Oct 13 2026: a follow-up's headline says only what is new, so the earlier headlines of its thread weigh
    in the ranking; YouTube Shorts (under MIN_SECONDS, or tagged #shorts) are never shown, not even to fill the card."""
    s = _store(tmp_path)
    now = dt.datetime.utcnow()
    _publish(s, 400, now - dt.timedelta(hours=40), _payload("Delhi Police detains CJP leader Abhijit",
                                                             [("Detained.", "established")]))
    _publish(s, 500, now, _payload("Court seeks report on bail plea", [("Court asked.", "established")]))
    s.exec(insert(story_links).values(parent_id=400, child_id=500, created_at=now, reason="t"))
    head = "Delhi Police detains CJP leader Abhijit"
    assert videos._thread(s, 500) == ([head], [head])
    assert videos._thread(s, 400) == ([], [])

    def item(vid, title):
        return {"id": {"videoId": vid}, "snippet": {"title": title, "channelTitle": "NDTV", "channelId": "c" + vid,
                                                    "publishedAt": "2026-10-12T10:00:00Z"}}
    found = [item("p1", "Abhijit detained: CJP leader taken into custody over the weekend"),
             item("sh", "Court bail plea update from the capital"),            # matches the NEW headline, but 40 s
             item("sh2", "CJP leader Abhijit detained and the story of the day #shorts"),
             item("x", "Cricket: India win the toss in Mumbai")]
    lengths = {"p1": "PT5M", "sh": "PT40S", "sh2": "PT10M", "x": "PT10M"}

    class R:
        def __init__(self, items):
            self.items = items

        def raise_for_status(self):
            pass

        def json(self):
            return {"items": self.items}

    def get(url, params, timeout):
        if "id" in params:
            assert params["part"] == "snippet,contentDetails"
            return R([{"id": v, "snippet": {"defaultAudioLanguage": "en"}, "contentDetails": {"duration": d}}
                      for v, d in lengths.items()])
        return R(found)
    assert videos.fetch_new(s, key="k", get=get) == [500]
    from nishpaksh.db import videos as vt
    ids = [v["id"] for v in s.one(select(vt))["items"]]
    assert ids[0] == "p1"                         # found only through the thread's earlier headline
    assert "sh" not in ids and "sh2" not in ids   # Shorts: by length, and by the #shorts tag


def test_feed_card_carries_length_places_and_people():
    p = _payload("H", [("One two three.", "established")], pl=["bihar"], ppl=["Nitish Kumar"])
    c = card({"story_id": 1, "updated_at": dt.datetime(2026, 10, 9), "headline_en": "H", "headline_hi": "ह",
              "payload_en": p, "payload_hi": p}, "en")
    assert c["w"] == 3 and c["pl"] == ["bihar"] and c["pp"] == ["Nitish Kumar"]


def test_section_paths_cover_every_level():
    assert notify.section_paths({"v": 2, "primary": ["business"], "secondary": ["economy"], "tertiary": ["jobs"]}) == \
        {"business", "business/economy", "business/economy/jobs"}
    assert "business/economy/jobs" in notify.section_paths({"primary": ["business"], "secondary": ["jobs"]})  # old key


def test_the_refresh_buttons_next_article_alert_is_sent_once_then_spent(tmp_path):
    s = _store(tmp_path)
    t0 = dt.datetime(2026, 10, 14, 10, 0)
    assert notify.queue_articles(s, t0) == 0
    s.exec(insert(follows).values(reader="r1", kind="next", key="any", created_at=t0 + dt.timedelta(minutes=1)))
    s.exec(insert(follows).values(reader="r2", kind="next", key="any", created_at=t0 + dt.timedelta(minutes=30)))
    cat = {"primary": ["justice"], "secondary": ["courts"]}
    body = [("The court ordered it.", "established"), ("He will appear.", "single")]
    _publish(s, 300, t0 + dt.timedelta(minutes=5), _payload("First article", body, cat=cat))
    _publish(s, 301, t0 + dt.timedelta(minutes=6), _payload("Second article", body, cat=cat))
    assert notify.queue_articles(s, t0 + dt.timedelta(minutes=10)) == 1       # r1 only, and for one article only
    rows = s.rows(select(notifications))
    assert [(r["reader"], r["ref"]) for r in rows] == [("r1", "300")]
    assert rows[0]["body"].startswith("New article")
    left = {r["reader"] for r in s.rows(select(follows.c.reader).where(follows.c.kind == "next"))}
    assert left == {"r2"}                                                      # r1's alert is spent; r2 asked later
    _publish(s, 302, t0 + dt.timedelta(minutes=40), _payload("Third article", body, cat=cat))
    assert notify.queue_articles(s, t0 + dt.timedelta(minutes=45)) == 1
    assert [(r["reader"], r["ref"]) for r in s.rows(select(notifications).where(notifications.c.reader == "r2"))] == [("r2", "302")]
    assert not s.rows(select(follows).where(follows.c.kind == "next"))


def test_a_followed_word_matches_anywhere_in_the_article_in_either_language():
    en = {"headline": "Monsoon floods in Bihar", "narrative": {"paragraphs": [[{"text": "The Kosi river rose overnight."}]]},
          "people": []}
    hi = {"headline": "बिहार में बाढ़", "narrative": {"paragraphs": [[{"text": "कोसी नदी उफान पर।"}]]}}
    text = notify.article_text(en, hi)
    rows = [{"reader": "a", "kind": "entity", "key": "kosi"}, {"reader": "b", "kind": "entity", "key": "बाढ़"},
            {"reader": "c", "kind": "entity", "key": "kos"}, {"reader": "d", "kind": "entity", "key": "kosi river"}]
    who = notify.reasons(en, rows, text)
    assert set(who) == {"a", "b", "d"}            # whole words only: "kos" is not "Kosi"


class FakeBrief:
    """The page model: briefs one section, and translates."""
    def __init__(self, brief):
        self.brief = brief
        self.prompts = []

    def call(self, tier, prompt, **k):
        from types import SimpleNamespace
        self.prompts.append(prompt)
        if "brief of the day" in prompt:
            return SimpleNamespace(data={"brief": self.brief})
        # a translation keeps the sentence's numbers, or compose.translation_problem rightly refuses it (Oct 14 2026)
        return SimpleNamespace(data={"0": "रेपो दर 5.5 प्रतिशत, बाज़ार 1.2 प्रतिशत।"})


def test_the_brief_is_checked_by_code_and_keeps_the_leads_colours(tmp_path):
    from nishpaksh import recap
    s = _store(tmp_path)
    at = dt.datetime(2026, 10, 9, 10, 0)
    biz = {"primary": ["business"]}
    rows = []
    for sid, sents in ((400, [("The Reserve Bank of India kept the repo rate unchanged at 5.5 per cent on Wednesday, "
                               "Governor Sanjay Malhotra said.", "established"), ("Markets rose 1.2 per cent.", "single")]),
                       (401, [("Police arrested two men in Pune, officials said.", "developing")])):
        _publish(s, sid, at, _payload(f"H{sid}", sents, cat=biz))
    rows = s.rows(select(published))
    fake = FakeBrief([{"id": "a400", "text": "The Reserve Bank of India kept the repo rate at 5.5 per cent and markets rose 1.2 per cent, Governor Sanjay Malhotra said."},
                      {"id": "a401", "text": "Police arrested three men in Pune."}])     # 3 is not in the lead
    en, hi, stats = recap.build(s, fake, rows, "2026-10-09")
    sec = en["sections"][0]
    assert sec["key"] == "business" and stats["written"] == 1 and stats["refused"] == 1
    a, b = sec["sents"]
    assert a["t"].startswith("The Reserve Bank") and a["c"] == "single"     # uses the second sentence: weakest colour
    assert b == {"t": "Police arrested two men in Pune, officials said.", "c": "developing", "id": 401}   # the lead
    assert hi["sections"][0]["sents"][0]["t"] == "रेपो दर 5.5 प्रतिशत, बाज़ार 1.2 प्रतिशत।"
    # what the recap's talk guide reads (live-token/recapbrief.ts): outlets and the lead's own sentences and colours
    st = {x["id"]: x for x in en["stories"]}
    assert st[400]["n"] == 4 and st[400]["h"] == "H400" and "sx" not in st[400]
    assert [x["c"] for x in st[400]["lead"]] == ["established", "single"] and st[400]["lead"][0]["t"].startswith("The Reserve Bank")


def test_brief_problems():
    from nishpaksh.recap import problem
    src = "Police allegedly beat the man, his family said, but officials did not comment."
    assert problem("Police allegedly beat the man, his family said, but officials did not comment.", src) is None
    assert problem("Police beat the man, his family said, but officials did not comment.", src) == "'allegedly' lost"
    assert problem("Police allegedly beat the man, but officials did not comment.", src) == "the speaker was left out"
    assert problem("Police arrested three men.", "Police arrested two men.") == "a number the lead does not have"
    assert problem("Police allegedly beat the man, his family said.", src) == "'not' lost or added"
    assert problem("The minister accused the police.", "The minister spoke about the police.").startswith("verb")
    assert problem("Reportedly, the bridge fell.", "The bridge fell.").startswith("hedge")
    assert problem("Modi met Trump.", "The PM met the US President.").startswith("a name")
    assert problem("The RBI held rates.", "The Reserve Bank of India held rates.") is None


def test_reader_tables_and_run_logs_go_to_the_readers_database(tmp_path):
    """Oct 10 2026: the newsroom moved into the GitHub job; reader tables and run logs stay on Supabase."""
    import pytest
    import sqlalchemy as sa
    from nishpaksh.db import Store, articles, diagnostics, follows, insert, published, select
    s = Store(f"sqlite:///{tmp_path / 'news.db'}")
    s.init()
    assert s.readers is not s
    s.exec(insert(follows).values(reader="r1", kind="section", key="politics"))
    s.exec(insert(diagnostics).values(kind="desk", report={}))
    s.exec(insert(published).values(story_id=1, version=1, headline_en="h"))
    news = sa.create_engine(f"sqlite:///{tmp_path / 'news.db'}")
    with news.connect() as c:
        assert c.execute(sa.text("select count(*) from follows")).scalar() == 0
        assert c.execute(sa.text("select count(*) from diagnostics")).scalar() == 0
        assert c.execute(sa.text("select count(*) from published")).scalar() == 1
    assert len(s.rows(select(follows))) == 1 and len(s.rows(select(diagnostics))) == 1
    with pytest.raises(RuntimeError, match="mixes"):
        s.rows(select(articles.c.id).where(articles.c.story_id.in_(select(follows.c.key))))


def test_bodies_keep_their_whole_name_titles_do_not_eat_them():
    """Since the titles registry (Oct 10 2026) "Supreme Court judge" and "Election Commissioner" made Supreme, Court and
    Election title words, so "The Supreme Court" was cleaned to nothing and "Election Commission" to "Commission":
    readers following them were never notified. A phrase ending in an institution word is a body and keeps its name."""
    assert people._clean("The Supreme Court") == "Supreme Court"
    assert people._clean("Election Commission") == "Election Commission"
    assert people._clean("Delhi Police") == "Delhi Police"
    assert people._clean("Chief Justice Surya Kant") == "Surya Kant"          # a person still loses the title
    assert people._clean("Supreme Court judge Ujjal Bhuyan") == "Ujjal Bhuyan"
    assert people._clean("The Court") == ""                                   # a bare body word is no name
    assert people._ok("Supreme Court") and not people._ok("Chief Justice")


def test_expired_audio_is_removed_after_36_hours_even_while_its_article_is_live(tmp_path):
    now = dt.datetime(2026, 10, 29, 12, 0, tzinfo=dt.timezone.utc)
    assert not audio.expired(now - dt.timedelta(hours=35, minutes=59), now)
    assert audio.expired(now - dt.timedelta(hours=36, minutes=1), now)
    assert not audio.expired(None, now)
    s = _store(tmp_path)
    p = _payload("Headline here", [("A first sentence.", "established")])
    _publish(s, 401, dt.datetime(2026, 10, 9, 10), p)
    out = tmp_path / "audio"
    out.mkdir()
    for k, hours in (("401-en", 40), ("401-hi", 2)):
        (out / f"{k}.m4a").write_bytes(b"x")
        s.exec(insert(audio_files).values(key=k, story_id=401, lang=k[-2:], url=f"/audio/{k}.m4a",
                                          made_at=audio.utcnow() - dt.timedelta(hours=hours)))
    assert audio.prune(s, out) == 1
    assert not (out / "401-en.m4a").exists() and (out / "401-hi.m4a").exists()


def test_videos_reads_only_recent_stories_and_no_video_lists(tmp_path):
    """Supabase egress (Dec 12 2026): the desk asks only about the stories it may fetch for, and only whether each
    already has videos, never the stored video lists themselves."""
    s = _store(tmp_path)
    now = dt.datetime.utcnow()
    from nishpaksh.db import videos as vt
    s.exec(insert(vt).values(story_id=1, fetched_at=now, items=[{"id": "a", "title": "x" * 50}]))
    s.exec(insert(vt).values(story_id=2, fetched_at=now, items=[]))
    s.exec(insert(vt).values(story_id=3, fetched_at=now, items=None))
    s.exec(insert(vt).values(story_id=4, fetched_at=now, items=[{"id": "b"}]))
    got = videos._have(s, [1, 2, 3, 99])
    assert set(got) == {1, 2, 3}                                  # story 4 was not asked about, 99 has no row
    assert [got[i]["items"] for i in (1, 2, 3)] == [True, False, False]
    assert all(isinstance(v["items"], bool) for v in got.values())
