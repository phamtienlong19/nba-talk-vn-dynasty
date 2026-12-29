"""Commissioner-recorded violations: the file is validated, handed to the page, and shown on the team's card and My team page as written."""
import copy
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import _phone  # noqa: E402
import league_state as ls  # noqa: E402
import test_scenario_rendering as tsr  # noqa: E402
import violations as vi  # noqa: E402

IDS = {t["franchiseId"] for t in ls.load_inputs()["freeze"]["teams"]}
HCMC, DUNG = "franchise-05", "franchise-06"


class TestFile(unittest.TestCase):
    def test_the_recorded_violation_is_hcmc_week_3_with_points_not_set(self):
        recs = vi.load(IDS)
        rec = next(v for v in recs if v["id"] == "VIOL-2026-001")
        self.assertEqual((rec["franchiseId"], rec["kind"], rec["week"], rec["points"]), (HCMC, "TANK_VIOLATION", 3, None))
        ev = rec["evidence"]
        self.assertEqual((ev[0]["date"], ev[0]["slot"], ev[0]["player"]), ("2026-11-07", "IL", "Jalen Johnson"))

    def test_the_warnings_of_weeks_8_and_9_carry_no_points(self):
        warn = [v for v in vi.load(IDS) if v["kind"] == "TANK_WARNING"]
        self.assertTrue({(HCMC, 8), (HCMC, 9), (DUNG, 9)} <= {(v["franchiseId"], v["week"]) for v in warn})
        for v in warn:
            self.assertIsNone(v["points"], v["id"])
            self.assertIn("no points", v["pointsNote"])

    def write(self, mutate):
        with open(vi.PATH, encoding="utf-8") as f:
            doc = json.load(f)
        mutate(doc)
        d = tempfile.mkdtemp()
        p = os.path.join(d, "v.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return p

    def test_a_bad_record_is_refused(self):
        for name, mutate in (("franchise", lambda d: d["violations"][0].update(franchiseId="franchise-99")),
                             ("kind", lambda d: d["violations"][0].update(kind="OTHER")),
                             ("week", lambda d: d["violations"][0].update(week=0)),
                             ("points", lambda d: d["violations"][0].update(points=-1)),
                             ("warning with points", lambda d: d["violations"][0].update(kind="TANK_WARNING", points=1)),
                             ("date", lambda d: d["violations"][0]["evidence"][0].update(date="Nov 7")),
                             ("dollar", lambda d: d["violations"][0].update(detail="costs $5")),
                             ("repeat", lambda d: d["violations"].append(copy.deepcopy(d["violations"][0])))):
            with self.assertRaises(vi.ViolationError, msg=name):
                vi.load(IDS, self.write(mutate))

    def test_a_withdrawn_record_is_kept_in_the_file_and_not_shown(self):
        p = self.write(lambda d: d["violations"][0].update(status="WITHDRAWN"))
        self.assertNotIn("VIOL-2026-001", [v["id"] for v in vi.page_view(vi.load(IDS, p))])

    def test_the_page_view_carries_no_verdict_of_ours(self):
        text = json.dumps(vi.page_view(vi.load(IDS)))
        self.assertNotIn("$", text)
        for word in ("should", "penalty applied", "guilty", "deserves"):
            self.assertNotIn(word, text)


@unittest.skipUnless(tsr._chrome(), "no Chrome")
class TestPage(unittest.TestCase):
    JS = ("var cards=[].slice.call(document.querySelectorAll('section.team-card')).filter(function(c){return c.querySelector('.viol-tag');});"
          "R.cards=cards.map(function(c){c.querySelector('.tc-info').click();var v=c.querySelector('.viol'),hd=c.querySelector('header');"
          "return {name:c.querySelector('.team-name').textContent,tags:[].map.call(c.querySelectorAll('.viol-tag'),function(t){return [t.textContent,t.classList.contains('warn')];}),"
          "panel:v?v.textContent:'',amber:v.classList.contains('warn'),first:v&&v.parentNode.firstChild===v,over:hd.scrollWidth>hd.clientWidth+1};});"
          "R.sw=document.documentElement.scrollWidth;R.cw=document.documentElement.clientWidth;")

    def test_the_cards_show_each_record_and_fit_a_phone(self):
        r = _phone.phone_run(self.JS, wait_ms=2500)
        self.assertIsNone(r.get("error"), r)
        recs = vi.page_view(vi.load(IDS))
        self.assertEqual(len(r["cards"]), len({v["team"] for v in recs}))           # nobody else is tagged
        self.assertEqual(sum(len(c["tags"]) for c in r["cards"]), len(recs))
        hcmc = next(c for c in r["cards"] if "HCMC" in c["name"])
        for label, week, warn in (("Tank violation", "W3", False), ("Tank warning", "W8", True), ("Tank warning", "W9", True)):
            self.assertTrue(any(label in t and week in t and w is warn for t, w in hcmc["tags"]), hcmc["tags"])
        self.assertIn("Jalen Johnson", hcmc["panel"])
        self.assertIn("not set", hcmc["panel"])                                    # no points are invented
        self.assertIn("Warning only, no points", hcmc["panel"])
        self.assertFalse(hcmc["amber"])                                            # a violation keeps the violation colour
        dung = next(c for c in r["cards"] if c is not hcmc)
        self.assertTrue(dung["amber"])
        self.assertIn("W9", dung["tags"][0][0])
        for c in r["cards"]:
            self.assertTrue(c["first"])
            self.assertFalse(c["over"], c["name"])
        self.assertLessEqual(r["sw"], r["cw"])

    def test_the_commissioner_page_shows_warnings_without_asking_for_points(self):
        r = _phone.phone_run("document.querySelector('a.navcom').click();var x=document.getElementById('com-root');R.text=x.textContent;"
                             "R.nag=[].filter.call(x.querySelectorAll('.me-r'),function(n){return n.textContent.indexOf(': no points')>=0;}).map(function(n){return n.textContent;});"
                             "R.red=[].filter.call(x.querySelectorAll('.com-i.bad'),function(n){return n.textContent.indexOf('Tank warning')>=0;}).length;", wait_ms=2500)
        self.assertIsNone(r.get("error"), r)
        self.assertIn("Warning, no points", r["text"])
        self.assertTrue(any("Tank violation W3" in t for t in r["nag"]), r["nag"])
        self.assertFalse(any("warning" in t for t in r["nag"]), r["nag"])
        self.assertEqual(r["red"], 0)

    def test_my_team_page_lists_it_for_hcmc_only(self):
        js = ("document.getElementById('tb-me').click();R.mine=!!document.querySelector('#me-root .viol-c');R.row=(document.querySelector('#me-root .viol-c .me-r')||{}).textContent||'';"
              "var sel=document.querySelector('#me-root .me-sel');sel.value='franchise-01';sel.dispatchEvent(new Event('change'));R.other=!!document.querySelector('#me-root .viol-c');")
        r = _phone.phone_run(js, pre_js="localStorage.setItem('nbaTalkVN.myTeam','franchise-05')", wait_ms=2500)
        self.assertIsNone(r.get("error"), r)
        self.assertTrue(r["mine"])
        self.assertIn("Tank violation", r["row"])
        self.assertFalse(r["other"])


if __name__ == "__main__":
    unittest.main()
