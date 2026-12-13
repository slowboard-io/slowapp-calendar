"""AI tagging and its cache: a series is asked about once; unchanged events make no AI call."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta

import replay
from calapp import ai, sync

NOW = datetime.fromisoformat(replay.NOW).astimezone(replay.TZ)


def run(r, state, now=NOW, docs=None, key=replay.AI_KEY, **kw):
    tagger = ai.tagger(r, key, "jev", replay.AI_BASE) if key else None
    return sync.run(now, replay.sources(r), docs or sync.Docs(), state, tagger=tagger, **kw)


class Cache(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def state(self):
        return sync.State(self.dir)

    def test_unchanged_events_make_no_ai_call(self):
        r = replay.Replay()
        st = self.state()
        first = run(r, st)
        st.save()
        self.assertEqual(len(r.ai_calls()), 1)
        self.assertEqual(first.report["got"], 17)
        # The next day's first sync after 05:00 is the daily run again: every series is cached.
        r2 = replay.Replay()
        st2 = self.state()
        second = run(r2, st2, now=NOW + timedelta(days=1), force_ai=True)
        self.assertEqual(r2.ai_calls(), [])
        self.assertEqual(second.report["asked"], 0)
        self.assertEqual([x.get("tag") for x in second.rows if x["date"] >= "2026-10-20"],
                         [x.get("tag") for x in first.rows if x["date"] >= "2026-10-20"])

    def test_only_a_new_or_renamed_series_is_sent(self):
        st = self.state()
        run(replay.Replay(), st)
        # Coffee with Sam is renamed in the calendar: a new hash, so it alone is asked about.
        ev = {s: st.state["events"][s] for s in st.state["events"]}
        for o in ev["google:alex@example.com"]:
            if o["title"] == "Coffee with Sam":
                o["title"] = "Coffee with Sam and Jo"
        tags = {"Coffee with Sam and Jo": ("regular", "social")}
        r = replay.Replay(ai_tags=tags)

        class Stale:                      # the sources return what's in state (no refetch of the fixture)
            def __init__(self, src):
                self.id, self.kind, self.label = src.id, src.kind, src.label

            def fetch(self, t0, t1, tz):
                return {}, ev[self.id]
        res = sync.run(NOW, [Stale(s) for s in replay.sources(r)], sync.Docs(), st,
                       tagger=ai.tagger(r, replay.AI_KEY, "jev", replay.AI_BASE), force_ai=True)
        self.assertEqual(len(r.ai_calls()), 1)
        sent = json.loads(r.ai_calls()[0]["body"])
        asked = [s["title"] for s in sent["state"]["month"] if s["id"] in sent["questions"]]
        self.assertEqual(asked, ["Coffee with Sam and Jo"])
        self.assertEqual(res.report["got"], 1)

    def test_daily_gate_and_force(self):
        r = replay.Replay()
        early = NOW.replace(hour=4, minute=45)
        res = run(r, self.state(), now=early)
        self.assertEqual(r.ai_calls(), [])                       # before 05:00: rules for now
        self.assertTrue(all(x.get("tag") for x in res.rows if x["cal"] != "holiday"))
        res = run(r, self.state(), now=early, force_ai=True)     # "Tag with AI now"
        self.assertEqual(len(r.ai_calls()), 1)
        st = self.state()
        st.state["ai_day"] = NOW.date().isoformat()              # today's run is done
        run(r, st)
        self.assertEqual(len(r.ai_calls()), 1)

    def test_failure_falls_back_to_rules_and_retries(self):
        st = self.state()
        res = run(replay.Replay(fail={"ai"}), st)
        self.assertIn("AI unavailable, rules for now", res.lines)
        self.assertFalse(st.state["ai"]["ok"])
        self.assertNotIn("ai_day", st.state)
        self.assertEqual(st.cache, {})
        r = replay.Replay()
        run(r, st)                                               # the next sync tries again
        self.assertEqual(len(r.ai_calls()), 1)
        self.assertEqual(st.state["ai_day"], "2026-10-19")

    def test_no_key_means_rules_only(self):
        r = replay.Replay()
        res = run(r, self.state(), key=None)
        self.assertEqual(r.ai_calls(), [])
        self.assertEqual(res.report["asked"], 0)

    def test_user_and_legacy_ai_tags(self):
        team = "google:alex@example.com|teamsync01"
        dentist = "google:alex@example.com|dentist2026@google.com"
        docs = sync.Docs(tags={team: {"tag": "important", "by": "user"},
                               dentist: {"tag": "regular", "by": "ai", "why": "calsync said so"},
                               "google:alex@example.com|coffeesam@google.com": {"tag": "important", "by": "rules"}})
        r = replay.Replay()
        st = self.state()
        res = run(r, st, docs=docs)
        sent = json.loads(r.ai_calls()[0]["body"])
        asked = {s["title"] for s in sent["state"]["month"] if s["id"] in sent["questions"]}
        self.assertNotIn("Weekly team sync", asked)              # the household's tag wins
        self.assertNotIn("Dentist", asked)                       # calsync's AI tag seeds the cache
        self.assertIn("Coffee with Sam", asked)                  # a rules tag is only for now
        by_title = {x["title"]: x["tag"] for x in res.rows if x["cal"] != "holiday"}
        self.assertEqual((by_title["Weekly team sync"], by_title["Dentist"]), ("important", "regular"))

    def test_what_is_sent(self):
        r = replay.Replay()
        run(r, self.state())
        call = r.ai_calls()[0]
        body = json.loads(call["body"])
        self.assertEqual(body["model"], "typesafe-jev-1.13.0")
        self.assertEqual({q["type"] for q in body["questions"].values()}, {"choice"})
        for private in ("Sam's place", "Bring lunch", "sales@vendor.example", replay.ICAL_URL, replay.GOOGLE_TOKEN):
            self.assertNotIn(private, call["body"].decode())

    def test_reply_is_checked(self):
        short = {"s0": "a|x", "s1": "a|y"}
        qs = {"s0": {}, "s1": {}}
        got = ai.parse_answers({"answers": {
            "s0": {"choice": "important", "confidence": 0.82, "probabilities": {"important": 0.91}},
            "s1": {"choice": "delete"}, "s9": {"choice": "hidden"}}}, qs, short)
        self.assertEqual(got, {"a|x": ("important", "91% important, confidence 0.82")})
        with self.assertRaises(ai.AIError):
            ai.parse_answers({"choices": []}, qs, short)

    def test_gemini_takes_the_month_as_text_and_its_own_header(self):
        seen = {}

        class Resp:
            def json(self):
                return {"answers": {}}

        def req(method, url, body, headers, timeout):
            seen.update(url=url, body=json.loads(body), headers=headers)
            return Resp()
        summary = {"a|x": dict(id="s0", title="Recycling", calendar="", weekdays=["Tue"], time="all day",
                               minutes=None, times_in_window=2, weekly=True, dates=["2026-10-20"])}
        ai.tagger(req, "k", "gemini")(["a|x"], summary)
        self.assertEqual(seen["url"], "https://generativelanguage.googleapis.com/v1beta/decisions")
        self.assertEqual(seen["headers"]["x-goog-api-key"], "k")
        self.assertIsInstance(seen["body"]["input"], str)
        self.assertEqual(seen["body"]["model"], "gemini-decision-1")

    def test_bin_days_are_regular_by_rules_too(self):
        from calapp import rules
        for t in ("Garbage + recycling", "Green bin pickup", "Compost"):
            self.assertEqual(rules.rules_tag(dict(title=t, start=None, end=None), 4), ("regular", "bin day"))
        self.assertEqual(rules.fixed_tag("Recyclingworks AGM"), None)

    def test_medical_is_important_and_therapy_regular_by_rules(self):
        from calapp import rules
        for t in ("Dentist", "Blood work at the lab", "Physiotherapy", "Dr. Chen follow-up"):
            self.assertEqual(rules.rules_tag(dict(title=t, start="09:00", end="09:30"), 1), ("important", "medical"))
        self.assertEqual(rules.rules_tag(dict(title="Therapy", start="16:00", end="17:00"), 6), ("regular", "therapy"))

    def test_a_business_meeting_with_a_couple_of_guests_is_hidden_by_rules(self):
        from calapp import rules
        o = dict(title="Acme launch demo", start="10:00", end="10:45")
        self.assertEqual(rules.rules_tag(dict(o, guests=0), 1)[0], "important")      # one-off, "launch": big
        tag, why = rules.rules_tag(dict(o, guests=3), 1)
        self.assertEqual(tag, "hidden")
        self.assertIn("business", why)

    def test_work_mail_counts_against_and_free_mail_doesnt(self):
        from calapp import occ, rules
        o = dict(title="Lunch", start="12:00", end="13:00", guests=1)
        self.assertEqual(rules.rules_tag(dict(o, organizer="gmail.com", guest_domains=["icloud.com"]), 1)[1], "one-off")
        self.assertIn("work mail", rules.rules_tag(dict(o, organizer="acme.com", guest_domains=["gmail.com"]), 1)[1])
        self.assertEqual(occ.domain("mailto:Sam@Acme.com"), "acme.com")
        self.assertEqual(occ.domains(["a@x.example", "b@x.example", "not an address", None]), ["x.example"])

    def test_the_ai_is_shown_the_guest_count_and_its_change_asks_again(self):
        o = dict(series="a|x", title="Intro: Acme", cal_key="k", date="2026-10-20", start="10:00", end="10:30",
                 repeating=False, holiday=False, guests=2)
        self.assertEqual(ai.series_summary([o], {})["a|x"]["guests"], 2)
        self.assertNotEqual(ai.series_hash(o, ""), ai.series_hash(dict(o, guests=0), ""))
        old = dict(o)
        del old["guests"]                                                        # a fetch saved before 0.2.2
        self.assertEqual(ai.series_hash(old, ""), ai.series_hash(dict(o, guests=0), ""))
        work = dict(o, organizer="acme.com", guest_domains=["acme.com", "gmail.com"])
        s = ai.series_summary([work], {})["a|x"]
        self.assertEqual((s["organizer"], s["guest_domains"]), ("acme.com", ["acme.com", "gmail.com"]))
        self.assertNotEqual(ai.series_hash(work, ""), ai.series_hash(o, ""))
        self.assertNotIn("@", json.dumps(s))
        self.assertIn("guests", ai.CRITERIA["hidden"])
        self.assertNotIn("medical", ai.CRITERIA["hidden"])

    def test_endpoint_and_prune(self):
        self.assertEqual(ai.endpoint("jev"), "https://inference.do-ai.run/v1/systemone")
        self.assertEqual(ai.endpoint("jev", "https://proxy.example/v1/"), "https://proxy.example/v1/systemone")
        self.assertEqual(ai.endpoint("nonsense"), "https://inference.do-ai.run/v1/systemone")
        cache = {"old": dict(tag="hidden", seen="2026-01-01"), "new": dict(tag="hidden", seen="2026-10-01")}
        self.assertEqual(list(ai.prune(cache, NOW.date())), ["new"])


if __name__ == "__main__":
    unittest.main()
