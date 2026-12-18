"""The pending-trade form: scripts/log_trade.py, its issue template and its workflow. No network; data is a private copy (TempData)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
import league_state as ls  # noqa: E402
import log_trade as lt  # noqa: E402
import season_state as ss  # noqa: E402
from test_season_ops import TempData  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
NOW = "2026-12-20T10:00:00Z"


def load(td):
    si = ss.load_season(ls.load_inputs(td.dir), td.dir)
    return si, ss.season_state(si)


def two_players(si, state):
    """One player on each of two teams, with names unique enough to type in full."""
    a, b = "franchise-01", "franchise-12"
    ka = next(k for k in sorted(state["playerOwner"]) if state["playerOwner"][k] == a)
    kb = next(k for k in sorted(state["playerOwner"]) if state["playerOwner"][k] == b)
    return (ka, ls.player_name(si, ka)), (kb, ls.player_name(si, kb))


class TestParse(unittest.TestCase):
    def test_lines_arrows_and_form_headings(self):
        body = "### Trade lines\n\nWalter -> Bz\n- Bassey → LC\nOG Anunoby to Thịnh\n\n### Notes\n\n_No response_"
        self.assertEqual(lt.parse(body), [("Walter", "Bz"), ("Bassey", "LC"), ("OG Anunoby", "Thịnh")])

    def test_accents_and_case_are_ignored(self):
        self.assertEqual(lt.norm("Đạt"), lt.norm("dat"))
        self.assertEqual(lt.norm("Dončić"), lt.norm("doncic"))


class TestBuild(unittest.TestCase):
    def test_a_resolved_swap_becomes_an_agreed_entry_with_the_rule_check(self):
        with TempData() as td:
            si, state = load(td)
            (ka, na), (kb, nb) = two_players(si, state)
            res = lt.build(si, state, f"{na} -> sup fam\n{nb} -> Bsy", NOW, 12)
            self.assertEqual(res["status"], "OK", res["comment"])
            e = res["entry"]
            self.assertEqual((e["status"], e["type"], e["recordedAt"]), ("AGREED", "TRADE", NOW))
            self.assertEqual({(a["playerKey"], a["from"], a["to"]) for a in e["assets"]}, {(ka, "franchise-01", "franchise-12"), (kb, "franchise-12", "franchise-01")})
            self.assertIn("Rule check (facts, not a verdict)", res["comment"])
            self.assertIn("The commissioner decides", res["comment"])
            self.assertNotIn("$", res["comment"])
            self.assertNotIn("should", res["comment"].lower())                    # facts, never advice

    def test_unknown_ambiguous_wrong_team_and_duplicate_change_nothing(self):
        with TempData() as td:
            si, state = load(td)
            (ka, na), (kb, nb) = two_players(si, state)
            cases = {"Zzzz Nobody -> Bz": "no player on a roster matches", f"{na} -> Nowhere": "is not a team", f"{na} -> Bsy": "already on Bsy", "ab -> Bz": "no player"}
            for body, why in cases.items():
                res = lt.build(si, state, body, NOW)
                self.assertEqual(res["status"], "ASK", body)
                self.assertIn(why, res["comment"])
            from collections import Counter
            firsts = Counter(lt.norm(ls.player_name(si, k).split()[0]) for k in state["playerOwner"])
            common = next(f for f, n in firsts.items() if n > 1 and len(f) >= 3)   # a first name two players share
            amb = lt.build(si, state, f"{common} -> Bz", NOW)
            self.assertEqual(amb["status"], "ASK")
            self.assertIn("matches several", amb["comment"])
            self.assertEqual(lt.build(si, state, "no arrows here", NOW)["status"], "ASK")

    def test_the_same_trade_is_not_logged_twice(self):
        with TempData() as td:
            si, state = load(td)
            (ka, na), (kb, nb) = two_players(si, state)
            body = f"{na} -> sup fam\n{nb} -> Bsy"
            os.environ["ISSUE_BODY"], os.environ["ISSUE_NUMBER"] = body, "7"
            try:
                self.assertEqual(lt.main(["--out", os.path.join(td.root, "o1"), "--data-dir", td.dir]), 0)
                doc = ss._load(os.path.join(td.dir, "season_transactions.json"))
                self.assertEqual(doc["transactions"][-1]["status"], "AGREED")
                self.assertIn("issue #7", doc["transactions"][-1]["source"])
                n = len(doc["transactions"])
                self.assertEqual(lt.main(["--out", os.path.join(td.root, "o2"), "--data-dir", td.dir]), 0)
                self.assertEqual(len(ss._load(os.path.join(td.dir, "season_transactions.json"))["transactions"]), n)
                with open(os.path.join(td.root, "o2", "comment.md"), encoding="utf-8") as f:
                    self.assertIn("already logged", f.read())
            finally:
                os.environ.pop("ISSUE_BODY", None)
                os.environ.pop("ISSUE_NUMBER", None)


class TestWorkflowFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, ".github", "workflows", "log-pending-trade.yml"), encoding="utf-8") as f:
            cls.yml = f.read()
        with open(os.path.join(ROOT, ".github", "ISSUE_TEMPLATE", "pending-trade.yml"), encoding="utf-8") as f:
            cls.tpl = f.read()

    def test_only_the_owners_labelled_issue_runs_and_the_text_never_enters_a_shell(self):
        self.assertIn("github.event.issue.user.login == github.repository_owner", self.yml)
        self.assertIn("'pending-trade'", self.yml)
        body_uses = [l for l in self.yml.splitlines() if "issue.body" in l]
        self.assertEqual(len(body_uses), 1)
        self.assertTrue(body_uses[0].strip().startswith("ISSUE_BODY:"))      # an env value, not inside a run: script
        self.assertNotIn("issue.title", self.yml)

    def test_only_the_ledger_may_change_and_the_pr_merges_through_the_shared_helper(self):
        self.assertIn("data/2026-27/season_transactions", self.yml)
        self.assertIn("source scripts/bot_pr.sh", self.yml)
        self.assertIn("bot_pr_merge", self.yml)
        self.assertLess(self.yml.index("./validate.sh"), self.yml.index("Open the pull request"))
        self.assertNotIn("git push origin main", self.yml)

    def test_the_template_labels_the_issue(self):
        self.assertIn('labels: ["pending-trade"]', self.tpl)
        self.assertIn("id: lines", self.tpl)


if __name__ == "__main__":
    unittest.main()
