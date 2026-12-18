"""Update Yahoo Rosters workflow logic (scripts/update_yahoo_rosters.py + .github/workflows/update-yahoo-rosters.yml).

No test touches the network or a real Yahoo session. Data tests use a private copy of data/2026-27 pinned to the draft-night
snapshot (TempData), the real 2026-10-19 capture as the Yahoo side, and a fetcher that renders it as team pages."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _site  # noqa: E402  (the built page: index.html + the generated data blocks)
import copy
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))
import league_state as ls  # noqa: E402
import season_state as ss  # noqa: E402
import update_yahoo_rosters as up  # noqa: E402
import yahoo_rosters as yr  # noqa: E402
from test_season_ops import TempData  # noqa: E402
from test_yahoo_rosters import LOGIN_PAGE, REFERENCE  # noqa: E402
from test_yahoo_transactions import moves as txmoves, page as txpage, trade as txtrade  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "update-yahoo-rosters.yml")
JOKIC, MILLER = "478.p.5352", "478.p.10084"


def reference():
    with open(REFERENCE, encoding="utf-8") as f:
        return json.load(f)


class PageFetcher:
    """Serves each team page rendered from an observation (slot, status, NBA team and positions included)."""
    method = "fake"

    def __init__(self, obs, overrides=None, log=None):
        self.obs, self.overrides, self.urls, self.log = obs, overrides or {}, [], log

    def get(self, url):
        self.urls.append(url)
        if "/transactions?" in url:                                   # Yahoo's transaction log: unreadable unless a test supplies it
            return (503, url, "") if self.log is None else (200, url, self.log if url.endswith("count=0") else txpage("<tr><td>No recent transactions</td></tr>"))
        tid = int(url.rstrip("/").split("/")[-1])
        if tid in self.overrides:
            return self.overrides[tid]
        t = next((t for t in self.obs["teams"] if t["teamId"] == tid), None)
        if t is None:
            return 503, url, ""
        rows = ""
        for p in t["players"]:
            inj = (f'<span class="ysf-player-status Nowrap F-injury Fz-xxs"><span title="{p["injury"]}">{p["injury"]}</span></span>'
                   if p.get("injury") else "")
            meta = f'<span class="D-b"><span class="Fz-xxs">{p.get("nbaTeam", "")} - {p.get("positions", "")}</span></span>' if p.get("positions") else ""
            rows += (f'<tr><td><span class="pos-label" data-pos="{p["slot"]}">{p["slot"]}</span></td><td>'
                     f'<a class="Nowrap name F-link" href="https://sports.yahoo.com/nba/players/{p["playerId"]}">{p["name"]}</a>{inj}{meta}</td></tr>')
        return 200, url, (f'<html><head><title>NBA Talk VN - Dynasty - {t["teamName"]} | Fantasy Basketball | Yahoo! Sports</title>'
                          f'<link rel="canonical" href="https://basketball.fantasysports.yahoo.com/nba/85092/{tid}" /></head>'
                          f'<body><table id="statTable0"><tbody>{rows}</tbody></table></body></html>')

    def close(self):
        pass


def team(obs, tid):
    return next(t for t in obs["teams"] if t["teamId"] == tid)


def move(obs, pid, to_team):
    o = copy.deepcopy(obs)
    for t in o["teams"]:
        hit = [p for p in t["players"] if p["playerId"] == pid]
        if hit:
            t["players"].remove(hit[0])
            team(o, to_team)["players"].append(hit[0])
    return o


class RunCase(unittest.TestCase):
    cfg = yr.load_config()

    clock = 0

    def run_update(self, td, obs, apply=False, overrides=None, out=None, log=None):
        out = out or os.path.join(td.root, "out")
        RunCase.clock += 1                                               # every run is one minute later than the last
        now = f"2026-10-20T14:{RunCase.clock % 60:02d}:00Z" if RunCase.clock < 60 else "2026-10-20T15:00:00Z"
        return up.run(self.cfg, PageFetcher(obs, overrides, log), out, data_dir=td.dir, apply=apply, delay=0, now=now), out

    def snapshot_files(self, td):
        return sorted(os.listdir(os.path.join(td.dir, "rosters", "snapshots")))


class TestOutcomes(RunCase):
    def test_ready_applies_a_reviewed_snapshot_and_nothing_else(self):
        with TempData() as td:
            before = up.protected_files(td.dir)
            res, out = self.run_update(td, reference(), apply=True)
            self.assertEqual((res["outcome"], res["exit"]), ("READY", 0))
            after = up.protected_files(td.dir)
            self.assertEqual({k: v for k, v in after.items() if k in before}, before)           # frozen salaries, ledger, history untouched
            self.assertEqual(len(self.snapshot_files(td)), 2)                                    # draft-night + the new one
            si = td.si()
            self.assertEqual(si["rosterSnapshot"]["kind"], "VERIFIED_IMPORT")
            cur = ss.season_state(si)
            self.assertEqual(cur["playerOwner"][MILLER], "franchise-01")                         # the IL pickup is owned
            self.assertEqual(cur["slots"][MILLER], "IL")                                         # and keeps its IL label
            self.assertEqual(ls.team_cap(si, cur, "franchise-12"), 144)                          # top 9 over all owned players
            txns = ss._load(os.path.join(td.dir, "season_transactions.json"))["transactions"]
            self.assertEqual([t["txnId"] for t in txns], [t["txnId"] for t in ss._load(ss.TXN_PATH)["transactions"]])  # nothing manufactured
            report = res["report"]
            self.assertIn("Jordan Miller → Bsy **[IL]** `O`", report)
            self.assertIn("## Salary-cap effects (top 9 frozen salaries, IL included)", report)
            self.assertRegex(report, r"\| sup fam \| 15 \| 3 \| 144 → 144 \| 144 \| IN_RANGE")
            self.assertTrue(os.path.exists(os.path.join(out, "observation.json")))

    def test_second_run_is_no_change_and_dry_run_modifies_nothing(self):
        with TempData() as td:
            before = up.protected_files(td.dir)
            res, _ = self.run_update(td, reference(), apply=False)                               # dry run
            self.assertEqual(res["outcome"], "READY")
            self.assertEqual(up.protected_files(td.dir), before)
            self.run_update(td, reference(), apply=True)
            res, _ = self.run_update(td, reference(), apply=True)
            self.assertEqual((res["outcome"], res["exit"]), ("NO_CHANGE", 0))
            self.assertEqual(len(self.snapshot_files(td)), 2)                                    # no duplicate import

    def test_lineup_only_changes_are_not_a_roster_update(self):
        with TempData() as td:
            self.run_update(td, reference(), apply=True)
            o = reference()
            for p in team(o, 8)["players"]:
                if p["slot"] == "BN" and p["name"] == "Nikola Jokić":
                    p["slot"] = "Util"                                                           # a daily lineup move
            res, _ = self.run_update(td, o, apply=True)
            self.assertEqual(res["outcome"], "NO_CHANGE")
            self.assertIn("only moved between bench and lineup slots", res["report"])
            self.assertEqual(len(self.snapshot_files(td)), 2)

    def test_no_change_still_reports_compliance_flags(self):
        with TempData() as td:
            self.run_update(td, reference(), apply=True)
            o = reference()
            next(p for p in team(o, 8)["players"] if p["name"] == "Aaron Nesmith")["injury"] = "O"      # Out, in a lineup slot
            self.run_update(td, o, apply=True)                                                           # status change: applied
            res, _ = self.run_update(td, o, apply=True)                                                  # nothing changed since
            self.assertEqual(res["outcome"], "NO_CHANGE")
            rep = res["report"]
            self.assertRegex(rep, r"\*\*Compliance flags on the current rosters: [1-9]\d*\*\*")
            self.assertIn("Aaron Nesmith (team 8) is injured (status O)", rep)                           # injured but not on IL
            self.assertRegex(rep, r"DHA — position coverage: \*\*over\*\* short PG")
            self.assertGreater(res["flags"], 0)
            self.assertNotRegex(rep.lower(), r"tanking|violator")
            self.assertEqual(len(self.snapshot_files(td)), 3)                                            # still no extra snapshot

    def test_flag_count_adds_antitank_and_cross_checks(self):
        dc = {"antiTank": [1, 2], "metadataDrift": [1], "slotIneligible": [], "healthyOnIL": [1], "injuredOffIL": [1, 2, 3],
              "ilLabelsLost": [9], "payrollMismatch": [9]}
        self.assertEqual(up.flag_count(dc), 7)                          # integrity failures are not flags: they fail the run

    def test_il_move_and_status_change_are_material(self):
        with TempData() as td:
            self.run_update(td, reference(), apply=True)
            o = reference()
            for p in team(o, 6)["players"]:
                if p["name"] == "Nic Claxton":
                    p["slot"] = "IL"
            res, _ = self.run_update(td, o, apply=True)
            self.assertEqual(res["outcome"], "READY")
            self.assertIn("IL moves", res["report"])
            o2 = copy.deepcopy(o)
            next(p for p in team(o2, 8)["players"] if p["name"] == "Aaron Nesmith")["injury"] = "O"
            res, _ = self.run_update(td, o2, apply=True)
            self.assertEqual(res["outcome"], "READY")                                            # a status change alone is a change
            self.assertIn("## Status changes", res["report"])

    def test_unexplained_ownership_change_is_a_conflict_and_modifies_nothing(self):
        with TempData() as td:
            before = up.protected_files(td.dir)
            res, out = self.run_update(td, move(reference(), "5352", 16), apply=True)             # Jokić "moves" to sup fam
            self.assertEqual((res["outcome"], res["exit"]), ("CONFLICT", 0))
            self.assertIn("ownership change not in the ledger: Nikola Jokić", res["report"])
            self.assertIn("canonical data NOT modified", res["report"])
            self.assertEqual(up.protected_files(td.dir), before)
            self.assertEqual(len(self.snapshot_files(td)), 1)                                    # no snapshot written
            self.assertEqual(ss._load(os.path.join(td.dir, "rosters", "index.json"))["current"], "snapshots/RS-2026-10-14-DRAFT-NIGHT.json")

    @staticmethod
    def untraded():
        """A player on Bsy (Yahoo team 8) at draft night and in the capture whom no recorded trade moves: only the log can explain him leaving."""
        owned = {r["playerKey"] for r in ss._load(os.path.join(ss.DATA_DIR, "rosters", "snapshots", "RS-2026-10-14-DRAFT-NIGHT.json"))["teams"]["franchise-01"]}
        traded = {a.get("playerKey") for t in ss._load(ss.TXN_PATH)["transactions"] for a in t["assets"]}
        traded |= {a.get("playerKey") for t in ss._load(os.path.join(ss.DATA_DIR, "trades.json"))["trades"] for a in t.get("assets", ())}
        return next(p for p in team(reference(), 8)["players"] if f"478.p.{p['playerId']}" in owned - traded)

    def test_dropped_then_picked_up_is_not_a_conflict_and_merges_itself(self):
        who = self.untraded()
        pid, name = who["playerId"], who["name"]
        # dropped by Bsy (team 8) and claimed by sup fam (16), both after the draft-night rosters the first run starts from
        log = txpage(txmoves(16, "Oct 19, 6:00 pm", (pid, "Waiver")), txmoves(8, "Oct 17, 6:00 pm", (pid, " To Waivers")))
        with TempData() as td:
            res, _ = self.run_update(td, move(reference(), pid, 16), apply=True, log=log)
            self.assertEqual((res["outcome"], res["exit"]), ("READY", 0), res["report"][:1500])
            self.assertTrue(res["automerge"])
            self.assertIn("## Moves explained by Yahoo's transaction log", res["report"])
            self.assertIn(f"- {name}: dropped by **Bsy** 17 Oct 18:00 PT → added by **sup fam** 19 Oct 18:00 PT", res["report"])
            self.assertIn("pickups of dropped players: **1**", res["report"])
            self.assertEqual(ss.season_state(td.si())["playerOwner"][f"478.p.{pid}"], "franchise-12")
        with TempData() as td:                                                                     # the same log, but older than the rosters we hold
            self.run_update(td, reference(), apply=True)
            res, _ = self.run_update(td, move(reference(), pid, 16), apply=True, log=log)
            self.assertEqual(res["outcome"], "CONFLICT")

    def test_a_trade_in_the_log_or_an_unreadable_log_stays_a_conflict(self):
        who = self.untraded()
        pid = who["playerId"]
        traded = txpage(txtrade("Oct 19, 6:00 pm", [(16, [pid]), (8, ["1"])]))
        for log, unreadable in ((traded, False), (None, True)):
            with TempData() as td:
                before = up.protected_files(td.dir)
                res, _ = self.run_update(td, move(reference(), pid, 16), apply=True, log=log)
                self.assertEqual(res["outcome"], "CONFLICT")
                self.assertIn(f"ownership change not in the ledger: {who['name']}", res["report"])
                self.assertEqual("could not be used" in res["report"], unreadable)
                self.assertEqual(up.protected_files(td.dir), before)

    def swap_pair(self):
        """One untraded player on Bsy (Yahoo team 8) and one on sup fam (team 16), both on their teams at draft night."""
        snap = ss._load(os.path.join(ss.DATA_DIR, "rosters", "snapshots", "RS-2026-10-14-DRAFT-NIGHT.json"))["teams"]
        traded = {a.get("playerKey") for t in ss._load(ss.TXN_PATH)["transactions"] for a in t["assets"]}
        traded |= {a.get("playerKey") for t in ss._load(os.path.join(ss.DATA_DIR, "trades.json"))["trades"] for a in t.get("assets", ())}
        def pick(tid, fid):
            own = {r["playerKey"] for r in snap[fid]} - traded
            return next(p for p in team(reference(), tid)["players"] if f"478.p.{p['playerId']}" in own)
        return pick(8, "franchise-01"), pick(16, "franchise-12")

    def test_a_processed_player_for_player_trade_is_recorded_in_the_ledger_and_left_for_the_owner(self):
        a, b = self.swap_pair()
        log = txpage(txtrade("Oct 19, 6:00 pm", [(16, [a["playerId"]]), (8, [b["playerId"]])]))
        obs = move(move(reference(), a["playerId"], 16), b["playerId"], 8)
        with TempData() as td:
            res, _ = self.run_update(td, obs, apply=True, log=log)
            self.assertEqual((res["outcome"], res["exit"]), ("READY", 0), res["report"][:1500])
            self.assertTrue(res["automerge"])                                     # a trade the log explains in full merges like the rest (owner, 2026-12-18)
            self.assertIn("## Trades Yahoo processed", res["report"])
            led = ss._load(os.path.join(td.dir, "season_transactions.json"))["transactions"][-1]
            self.assertEqual((led["status"], led["type"], led["effectiveAt"]), ("COMPLETED", "TRADE", "2026-10-20T01:00:00Z"))
            self.assertEqual({(x["playerKey"], x["to"]) for x in led["assets"]},
                             {(f"478.p.{a['playerId']}", "franchise-12"), (f"478.p.{b['playerId']}", "franchise-01")})
            self.assertEqual(led["statusHistory"][-1]["by"], "Yahoo transaction log")
            self.assertEqual(ss.season_state(td.si())["playerOwner"][f"478.p.{a['playerId']}"], "franchise-12")
            again, _ = self.run_update(td, obs, apply=True, log=log)              # the next run sees nothing new
            self.assertEqual(again["outcome"], "NO_CHANGE")

    def test_a_one_sided_trade_row_stays_a_conflict(self):
        a, b = self.swap_pair()
        obs = move(move(reference(), a["playerId"], 16), b["playerId"], 8)
        with TempData() as td:
            before = up.protected_files(td.dir)
            res, _ = self.run_update(td, obs, apply=True, log=txpage(txtrade("Oct 19, 6:00 pm", [(16, [a["playerId"]])])))
            self.assertEqual(res["outcome"], "CONFLICT", res["report"][:800])
            self.assertEqual(up.protected_files(td.dir), before)

    def test_a_swap_with_a_pick_records_the_players_and_flags_the_pick_for_the_commissioner(self):
        a, b = self.swap_pair()
        obs = move(move(reference(), a["playerId"], 16), b["playerId"], 8)
        log = txpage(txtrade("Oct 19, 6:00 pm", [(16, [a["playerId"], "2027 Round 1 Pick (Bsy)"]), (8, [b["playerId"]])]))
        with TempData() as td:
            res, _ = self.run_update(td, obs, apply=True, log=log)
            self.assertEqual(res["outcome"], "READY", res["report"][:1000])
            self.assertIn("picks for the commissioner to reconcile: 2027 Round 1 Pick (Bsy)", res["report"])
            led = ss._load(os.path.join(td.dir, "season_transactions.json"))["transactions"][-1]
            self.assertEqual(led["status"], "COMPLETED")
            self.assertTrue(all(x["type"] == "player" for x in led["assets"]))      # picks are not invented as assets
            self.assertIn("2027 Round 1 Pick (Bsy)", led["note"])

    def test_a_logged_trade_yahoo_vetoed_is_voided_and_moves_nobody(self):
        who = self.untraded()
        other = next(p for p in team(reference(), 16)["players"])
        log = txpage(txtrade("Oct 19, 6:00 pm", [(16, [who["playerId"]]), (8, [other["playerId"]])], word="Vetoed Trade to"))
        with TempData() as td:
            path = os.path.join(td.dir, "season_transactions.json")
            doc = ss._load(path)
            doc["transactions"].append({"txnId": "PROP-TEST", "type": "TRADE", "status": "AGREED", "label": "T", "participants": ["franchise-01", "franchise-12"],
                                        "recordedAt": "2026-10-18T00:00:00Z", "statusHistory": [{"status": "AGREED", "at": "2026-10-18"}],
                                        "assets": [{"type": "player", "playerKey": f"478.p.{who['playerId']}", "name": who["name"], "from": "franchise-01", "to": "franchise-12"},
                                                   {"type": "player", "playerKey": f"478.p.{other['playerId']}", "name": other["name"], "from": "franchise-12", "to": "franchise-01"}]})
            ss._write(path, doc)
            obs = reference()                                                         # a real change elsewhere (a drop), so a snapshot is due
            spare = next(p for p in team(obs, 16)["players"] if p["playerId"] != other["playerId"])
            team(obs, 16)["players"].remove(spare)
            res, _ = self.run_update(td, obs, apply=True, log=log)
            after = ss._load(path)["transactions"]
            t = next(t for t in after if t["txnId"] == "PROP-TEST")
            self.assertEqual(t["status"], "VOID", res["report"][:1200])
            self.assertEqual(t["statusHistory"][-1]["by"], "Yahoo transaction log")
            self.assertIn("## Logged trades Yahoo vetoed", res["report"])

    def test_a_logged_agreed_trade_is_completed_not_duplicated(self):
        a, b = self.swap_pair()
        log = txpage(txtrade("Oct 19, 6:00 pm", [(16, [a["playerId"]]), (8, [b["playerId"]])]))
        obs = move(move(reference(), a["playerId"], 16), b["playerId"], 8)
        with TempData() as td:
            path = os.path.join(td.dir, "season_transactions.json")
            doc = ss._load(path)
            doc["transactions"].append({"txnId": "PROP-TEST", "type": "TRADE", "status": "AGREED", "label": "T", "participants": ["franchise-01", "franchise-12"],
                                        "recordedAt": "2026-10-19", "statusHistory": [{"status": "AGREED", "at": "2026-10-19"}],
                                        "assets": [{"type": "player", "playerKey": f"478.p.{a['playerId']}", "name": a["name"], "from": "franchise-01", "to": "franchise-12"},
                                                   {"type": "player", "playerKey": f"478.p.{b['playerId']}", "name": b["name"], "from": "franchise-12", "to": "franchise-01"}]})
            ss._write(path, doc)
            n = len(doc["transactions"])
            res, _ = self.run_update(td, obs, apply=True, log=log)
            self.assertEqual(res["outcome"], "READY", res["report"][:1000])
            after = ss._load(path)["transactions"]
            self.assertEqual(len(after), n)
            self.assertEqual(next(t for t in after if t["txnId"] == "PROP-TEST")["status"], "COMPLETED")

    def test_the_log_is_not_read_when_nobody_changed_team_and_no_trade_is_open(self):
        with TempData() as td:
            path = os.path.join(td.dir, "season_transactions.json")
            doc = ss._load(path)
            for t in doc["transactions"]:
                if t["status"] in ("PROPOSED", "AGREED"):
                    t["status"] = "VOID"
            ss._write(path, doc)
            fetcher = PageFetcher(reference())
            up.run(self.cfg, fetcher, os.path.join(td.root, "out"), data_dir=td.dir, delay=0, now="2026-10-20T14:00:00Z")
            self.assertFalse([u for u in fetcher.urls if "transactions" in u])

    def test_completed_trade_yahoo_does_not_show_is_a_conflict(self):
        with TempData() as td:
            o = move(move(reference(), "10290", 8), "10465", 16)    # Castle back to Bsy, Coward back to sup fam: PROP-2026-001 undone
            res, _ = self.run_update(td, o, apply=True)
            self.assertEqual(res["outcome"], "CONFLICT")
            self.assertIn("PROP-2026-001", res["report"])


class TestFailures(RunCase):
    def failed(self, obs, overrides=None):
        with TempData() as td:
            before = up.protected_files(td.dir)
            res, out = self.run_update(td, obs, apply=True, overrides=overrides)
            self.assertEqual((res["outcome"], res["exit"]), ("FAILED", 1))
            self.assertEqual(up.protected_files(td.dir), before)
            self.assertEqual(len(self.snapshot_files(td)), 1)
            self.assertFalse(os.path.exists(os.path.join(out, "observation.json")))              # a failed capture is not kept
            return res["report"]

    def test_authentication_failure_says_how_to_fix_it(self):
        report = self.failed(reference(), {5: (200, "https://login.yahoo.com/?done=x", LOGIN_PAGE)})
        self.assertIn("FETCH_AUTH_REQUIRED", report)
        self.assertIn("update the YAHOO_STORAGE_STATE secret", report)

    def test_incomplete_roster_set_fails(self):
        o = reference()
        o["teams"] = [t for t in o["teams"] if t["teamId"] != 9]
        report = self.failed(o)
        self.assertIn("INCOMPLETE_CAPTURE", report)

    def test_empty_roster_fails(self):
        o = reference()
        team(o, 9)["players"] = []
        self.assertIn("EMPTY_ROSTER", self.failed(o))

    def test_duplicate_yahoo_player_id_fails(self):
        o = reference()
        team(o, 9)["players"].append(copy.deepcopy(team(o, 8)["players"][0]))
        self.assertIn("DUPLICATE_OWNERSHIP", self.failed(o))

    def test_parse_failure_fails(self):
        self.assertIn("NO_ROSTER_TABLE", self.failed(reference(), {4: (200, "x", "<html><body><table><tr><td>x</td></tr></table></body></html>")}))

    def test_http_error_fails_after_one_retry(self):
        f = PageFetcher(reference(), {7: (503, "u", "")})
        teams, errors = yr.fetch_teams(self.cfg, self.cfg["teamIds"], f, delay=0, sleep=lambda s: None)
        self.assertEqual([(e["teamId"], e["code"], e["attempts"]) for e in errors], [(7, "HTTP_503", 2)])


class TestDoubleChecks(RunCase):
    def report(self, mutate):
        o = reference()
        mutate(o)
        with TempData() as td:
            res, _ = self.run_update(td, o)
            self.assertIn(res["outcome"], ("READY", "CONFLICT"), res["report"][:300])
            return res["report"]

    def test_metadata_drift_and_ineligible_slot_are_reported(self):
        def mutate(o):
            p = next(p for p in team(o, 8)["players"] if p["name"] == "Nikola Jokić")
            p["nbaTeam"], p["positions"] = "LAL", "PG"                 # team moved and eligibility changed on Yahoo
            p["slot"] = "PG"                                           # and a centre sits in the PG slot
        report = self.report(mutate)
        self.assertIn("Nikola Jokić: our data DEN C, Yahoo team page LAL PG", report)
        self.assertNotIn("Nikola Jokić (PG) is in the PG slot", report)    # he is PG-eligible on that page: consistent
        def mutate2(o):
            p = next(p for p in team(o, 8)["players"] if p["name"] == "Nikola Jokić")
            p["slot"] = "PG"                                           # slot ineligible for the page's own positions (C)
        self.assertIn("Nikola Jokić (C) is in the PG slot", self.report(mutate2))

    def test_il_consistency_flags_use_yahoos_il_eligibility(self):
        def mutate(o):
            next(p for p in team(o, 8)["players"] if p["name"] == "Nikola Jokić")["slot"] = "IL"          # healthy star parked on IL
            next(p for p in team(o, 8)["players"] if p["name"] == "Jordan Miller")["injury"] = None      # IL-eligible, no status: still fine
            next(p for p in team(o, 8)["players"] if p["name"] == "Grayson Allen")["injury"] = "OFS"     # out for the season, on the bench
            next(p for p in team(o, 2)["players"] if p["name"] == "Kristaps Porziņģis")["injury"] = None  # IL-eligible, benched, no status
        report = self.report(mutate)
        self.assertIn("Nikola Jokić (team 8) is on IL but Yahoo lists him as neither IL-eligible nor Out/injured", report)
        self.assertNotIn("Jordan Miller (team 8) is on IL", report)
        self.assertIn("Grayson Allen (team 8) is injured (", report)
        self.assertIn("Kristaps Porziņģis (team 2) is injured (IL-eligible per Yahoo) but sits in BN, not IL", report)

    def test_a_player_just_injured_is_not_flagged_when_the_registry_lags(self):
        """The registry's IL eligibility can be a day old: Out on IL is compliant even if it does not list IL yet."""
        def mutate(o):
            p = next(p for p in team(o, 8)["players"] if p["name"] == "Nikola Jokić")
            p["slot"], p["injury"] = "IL", "O"                      # healthy-looking star, registry says not IL-eligible, Yahoo says Out
        self.assertIn("- Parked on IL but not IL-eligible: none", self.report(mutate))

    def test_il_eligible_players_in_il_slots_are_not_flagged(self):
        report = self.report(lambda o: None)
        self.assertIn("- Parked on IL but not IL-eligible: none", report)

    def test_anti_tank_checks_are_reported_without_a_verdict(self):
        report = self.report(lambda o: None)
        self.assertIn("## Anti-tank roster checks (evidence only)", report)
        self.assertRegex(report, r"DHA — position coverage: \*\*over\*\* short PG")
        self.assertNotRegex(report.lower(), r"tanking|violator")

    def test_payroll_counts_il_players_in_the_top_nine(self):
        o = reference()
        with TempData() as td:
            res, _ = self.run_update(td, o, apply=True)
            si = td.si()
            cur = ss.season_state(si)
            for fid in si["franchises"]:
                caps = sorted((ls.player_cap(si, k) for k in ls.team_players(si, cur, fid)), reverse=True)
                self.assertEqual(ls.team_cap(si, cur, fid), sum(caps[:9]))
            il = [k for k, s in cur["slots"].items() if s in ss.SLOTS_IL]
            self.assertEqual(len(il), 15)                                                       # every IL player kept his label
            self.assertTrue(all(k in cur["playerOwner"] for k in il))                            # and is owned


class TestStorageState(unittest.TestCase):
    def write(self, state):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "state.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(state, f)
        return p

    def cookie(self, domain=".yahoo.com", expires=None):
        c = {"name": "T", "value": "SECRET-VALUE-NEVER-PRINT", "domain": domain, "path": "/"}
        if expires is not None:
            c["expires"] = expires
        return c

    def test_state_problems(self):
        self.assertTrue(yr.storage_state_problems(None))
        self.assertIn("no browser-state file", yr.storage_state_problems("/nonexistent")[0])
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        bad = os.path.join(d, "bad.json")
        with open(bad, "w") as f:
            f.write("not json")
        self.assertIn("not a valid Playwright storage state", yr.storage_state_problems(bad)[0])
        self.assertIn("no yahoo.com cookies", yr.storage_state_problems(self.write({"cookies": [self.cookie(".example.com")]}))[0])
        self.assertIn("expired", yr.storage_state_problems(self.write({"cookies": [self.cookie(expires=time.time() - 10)]}))[0])
        self.assertEqual(yr.storage_state_problems(self.write({"cookies": [self.cookie(expires=time.time() + 3600)]})), [])
        self.assertEqual(yr.storage_state_problems(self.write({"cookies": [self.cookie()]})), [])        # a session cookie has no expiry

    def test_bad_state_fails_clearly_without_network_and_never_leaks_the_secret(self):
        expired = self.write({"cookies": [self.cookie(expires=time.time() - 10)]})
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        before = up.protected_files(ls.DATA_DIR)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = up.main(["--engine", "browser", "--storage-state", expired, "--out", out])
        self.assertEqual(rc, 1)
        with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
            report = f.read()
        self.assertIn("AUTH_REQUIRED", report)
        self.assertIn("update the YAHOO_STORAGE_STATE secret", report)
        for text in (report, buf.getvalue()):
            self.assertNotIn("SECRET-VALUE-NEVER-PRINT", text)
        self.assertEqual(up.protected_files(ls.DATA_DIR), before)

    def test_session_problem_is_reported_even_when_playwright_is_not_installed(self):
        """CI installs no Playwright: the missing/expired session must still be the reported reason."""
        saved = {k: sys.modules.get(k) for k in ("playwright", "playwright.sync_api")}
        sys.modules["playwright"] = sys.modules["playwright.sync_api"] = None        # makes `import playwright` raise ImportError
        try:
            with self.assertRaises(yr.FetchError) as e:
                yr.BrowserFetcher(storage_state="/nonexistent")
            self.assertEqual(e.exception.code, "AUTH_REQUIRED")
            self.assertIn("no browser-state file", e.exception.detail)
            valid = self.write({"cookies": [self.cookie()]})
            with self.assertRaises(yr.FetchError) as e:                              # a usable session but no Playwright
                yr.BrowserFetcher(storage_state=valid)
            self.assertEqual(e.exception.code, "NO_PLAYWRIGHT")
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_missing_state_fails_before_any_request(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(up.main(["--engine", "browser", "--storage-state", "/nonexistent", "--out", out]), 1)
        with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
            self.assertIn("no browser-state file", f.read())

    def test_outputs_file_gets_single_line_values_only(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "out.txt")
        up.write_outputs(p, {"outcome": "READY", "report": "a.md\nINJECTED=1"})
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), "outcome=READY\nreport=a.md\n")


class TestAutoMergeGuard(unittest.TestCase):
    D = {"changedTeam": [], "added": [1] * 12, "dropped": [1] * 4, "ilMoves": [1] * 5}

    def test_small_free_agent_activity_is_safe(self):
        self.assertTrue(up.automerge_ok("READY", self.D))

    def test_conflicts_ownership_changes_and_wild_swings_wait_for_a_human(self):
        self.assertFalse(up.automerge_ok("CONFLICT", self.D))
        self.assertFalse(up.automerge_ok("NO_CHANGE", self.D))
        self.assertFalse(up.automerge_ok("READY", dict(self.D, changedTeam=[{"player": "x"}])))
        self.assertFalse(up.automerge_ok("READY", dict(self.D, added=[1] * (up.AUTOMERGE_MAX_CHANGES + 1))))     # looks like a broken page
        self.assertFalse(up.automerge_ok("READY", dict(self.D, pickups=[1] * up.AUTOMERGE_MAX_CHANGES)))          # pickups count towards the limit
        self.assertTrue(up.automerge_ok("READY", dict(self.D, added=[1] * (up.AUTOMERGE_MAX_CHANGES * 14 - 9)), days=14))  # a two-week catch-up is not a broken page
        self.assertFalse(up.automerge_ok("READY", dict(self.D, added=[1] * (up.AUTOMERGE_MAX_CHANGES * 14 - 8)), days=14))


class TestFreshnessPill(unittest.TestCase):
    def test_the_roster_pill_says_how_old_the_snapshot_is_without_changing_its_text(self):
        with open(_site.INDEX, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('hrs>=48?Math.floor(hrs/24)+"D OLD":hrs>=12?Math.floor(hrs)+"H OLD":""', html)   # silent under 12h, amber to 48h, red after
        self.assertIn('.roster-verified[data-age]::after{content:" · " attr(data-age)', html)          # CSS adds the age: textContent stays "✓ ROSTERS <date>"


class TestWorkflowFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW, encoding="utf-8") as f:
            cls.yml = f.read()

    def test_scheduled_and_manual_only_with_a_serialized_least_privilege_job(self):
        self.assertTrue(self.yml.startswith("name: Update Yahoo Rosters"))
        self.assertRegex(self.yml, r"\non:\n  schedule:\n    - cron: \"17,47 \* \* \* \*\"\n  workflow_dispatch:")
        for trigger in ("pull_request", "push:", "issue_comment", "workflow_run"):
            self.assertNotIn(trigger + "\n", self.yml.split("jobs:")[0].replace("# ", ""), trigger)
        self.assertRegex(self.yml, r"permissions:\n  contents: write\n  pull-requests: write\n  actions: write\n  issues: write\n")
        self.assertIn("ENGINE: ${{ inputs.engine || 'http' }}", self.yml)                          # scheduled runs are anonymous: no Yahoo credentials
        self.assertIn("(github.event_name == 'schedule' || inputs.open_pr) && github.ref == 'refs/heads/main'", self.yml)
        self.assertRegex(self.yml, r"concurrency:\n  group: update-yahoo-rosters\n  cancel-in-progress: false")
        self.assertIn("runs-on: ubuntu-latest", self.yml)
        self.assertIn("timeout-minutes: 25", self.yml)

    def test_never_pushes_to_main_and_only_queues_auto_merge_for_the_safe_class(self):
        for bad in ("--admin", "--squash --admin", "push origin main", "push origin HEAD:main", "--force", "pull_request_target",
                    "gh pr review", "--approve", "/reviews", "pulls/", "/merge", "/approve"):
            self.assertNotIn(bad, self.yml, bad)                                                    # no approving anything, no merge API call
        self.assertIn('gh pr create --base main --head "$branch"', self.yml)
        self.assertNotIn("--draft", self.yml)                                                       # opened ready for review (owner, 2026-10-21)
        self.assertIn('git push origin "$branch"', self.yml)
        self.assertIn("github.ref == 'refs/heads/main'", self.yml)                                # PRs only from main

    def test_stale_roster_prs_are_superseded_and_only_the_safe_class_is_merged_through_the_shared_helper(self):
        step = self.yml.split("- name: Open a pull request")[1].split('- name: Open or refresh the "needs attention" issue')[0]
        self.assertIn('startswith("automation/yahoo-rosters-")', step)                             # only this workflow's own branches
        self.assertIn('gh pr close "$old" --delete-branch --comment "Superseded by #$new_pr', step)
        self.assertEqual(step.count("gh pr merge"), 0)                                              # merging lives in scripts/bot_pr.sh only
        self.assertIn('if [ "$AUTOMERGE" = "true" ]; then\n            bot_pr_merge "$new_pr"', step)    # and only for the safe class
        guard = self.yml.index("Only roster data and the generated site may have changed")
        self.assertLess(guard, self.yml.index("bot_pr_merge"))                                     # merge only after the path guard passed
        helper = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "bot_pr.sh"), encoding="utf-8").read()
        self.assertNotIn('--auto', helper.split('bot_pr_merge() {')[1])                                # --auto merges at once when no check is required
        self.assertIn('gh pr checks "$pr" --watch', helper)                                       # waits for the checks, then merges
        self.assertLess(helper.index('gh pr checks "$pr" --watch'), helper.index('gh pr merge "$pr" --squash'))
        self.assertIn('if [ "$BOT_PR_CHECKS" != "yes" ]', helper)                                   # no token: checks need approval, so nothing is merged
        self.assertNotIn("--admin", helper)

    def test_secret_handling(self):
        self.assertEqual(self.yml.count("secrets."), 2)                                           # the session and the optional PR token
        self.assertIn("YAHOO_STORAGE_STATE: ${{ secrets.YAHOO_STORAGE_STATE }}", self.yml)
        self.assertIn("ROSTER_PR_TOKEN: ${{ secrets.ROSTER_PR_TOKEN }}", self.yml)
        self.assertNotRegex(self.yml, r"echo[^\n]*\$(ROSTER_PR_TOKEN|GH_TOKEN|DEFAULT_TOKEN)")        # tokens are never echoed
        helper = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "bot_pr.sh"), encoding="utf-8").read()
        self.assertIn('GH_TOKEN="$ROSTER_PR_TOKEN" gh api user --silent', helper)                  # validated first; falls back if invalid
        self.assertIn("::warning title=PR opened by the bot", helper)
        self.assertNotRegex(helper, r"echo[^\n]*\$(ROSTER_PR_TOKEN|GH_TOKEN|DEFAULT_TOKEN)")
        self.assertNotIn("git push origin main", self.yml)
        self.assertNotRegex(self.yml, r"echo[^\n]*\$YAHOO_STORAGE_STATE[^_]")                      # never echoed
        self.assertNotIn("set -x", self.yml)
        self.assertIn("umask 077", self.yml)
        self.assertRegex(self.yml, r"Remove the Yahoo session[^\n]*\n\s+if: always\(\)\n\s+run: rm -f")
        up_ = self.yml.split("actions/upload-artifact@v4")[1].split("retention-days")[0]
        self.assertNotIn("state", up_.replace("observation", ""))                                  # the state file is never uploaded
        self.assertIn("report.md", up_)

    def test_only_roster_data_and_site_may_change_and_checks_run_first(self):
        guard = self.yml.index("Only roster data and the generated site may have changed")
        self.assertLess(self.yml.index("./validate.sh"), guard)
        self.assertLess(self.yml.index("python3 -m unittest tests.test_update_yahoo_rosters"), guard)
        self.assertNotIn("unittest discover", self.yml)   # the full suite is not the gate for refreshing data (validate.yml / nightly run it)
        self.assertLess(guard, self.yml.index("Open a pull request"))
        self.assertIn("data/2026-27/rosters/", self.yml)
        self.assertIn("data/2026-27/season_transactions\\.json$", self.yml)   # a processed trade the engine recorded is the one other file it may write

    def test_a_failure_in_any_step_raises_the_needs_attention_issue_and_a_nightly_run_watches_the_full_suite(self):
        step = self.yml.split('name: Open or refresh the "needs attention" issue')[1].split("env:")[0]
        self.assertIn("failure()", step)
        nightly = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "nightly-tests.yml"), encoding="utf-8").read()
        self.assertIn("python3 scripts/run_tests.py", nightly)                                    # every test, a flaky browser class retried once
        self.assertIn("tests-red", nightly)
        self.assertIn("schedule:", nightly)

    def test_a_changed_conflict_list_is_commented_so_github_notifies(self):
        step = self.yml.split('name: Open or refresh the "needs attention" issue')[1].split('- name: Close the')[0]
        self.assertIn('gh issue comment "$n"', step)
        self.assertIn('if [ "$old" != "$new" ]', step)

    def test_installs_only_what_the_scraper_needs(self):
        with open(os.path.join(ROOT, "requirements-yahoo-rosters.txt"), encoding="utf-8") as f:
            reqs = [l.strip() for l in f if l.strip() and not l.startswith("#")]
        self.assertEqual(len(reqs), 1)
        self.assertRegex(reqs[0], r"^playwright==\d+\.\d+\.\d+$")                                  # pinned
        self.assertIn("if: env.ENGINE == 'browser'", self.yml)                                    # nothing installed for the http engine
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as f:
            self.assertIn("/artifacts/", f.read())

    def test_parses_as_yaml_with_the_expected_shape(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        doc = yaml.safe_load(self.yml)
        triggers = doc.get(True, doc.get("on"))                       # YAML 1.1 reads the key `on` as True
        self.assertEqual(sorted(triggers), ["schedule", "workflow_dispatch"])
        self.assertEqual(doc["permissions"], {"contents": "write", "pull-requests": "write", "actions": "write", "issues": "write"})
        self.assertEqual(list(doc["jobs"]), ["update"])
        names = [st.get("name") for st in doc["jobs"]["update"]["steps"]]
        self.assertEqual(names[0], "Checkout")
        self.assertEqual(names[0], "Checkout")
        self.assertEqual(sum(1 for st in doc["jobs"]["update"]["steps"] if st.get("if") == "always()"), 4)  # report, session cleanup, artifact upload, heal open PRs
        self.assertEqual(triggers["workflow_dispatch"]["inputs"]["engine"]["options"], ["browser", "http"])
        self.assertEqual(names[-4:-1], ["Open a pull request", 'Open or refresh the "needs attention" issue',
                                        'Close the "needs attention" issue once the refresh recovers'])
        self.assertEqual(names[-1], "Heal open PRs that the last merge left conflicting")
        self.assertEqual(triggers["workflow_dispatch"]["inputs"]["engine"]["default"], "http")

    def test_stress_tool_is_documented_and_never_touches_the_working_tree(self):
        with open(os.path.join(ROOT, "scripts", "stress_roster_tests.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("shutil.copytree(ROOT, copy", src)                                           # works on a temp copy
        self.assertIn('"--apply"', src)
        with open(os.path.join(ROOT, "docs", "YAHOO_ROSTER_WORKFLOW.md"), encoding="utf-8") as f:
            self.assertIn("scripts/stress_roster_tests.py", f.read())

    def test_documented(self):
        with open(os.path.join(ROOT, "docs", "YAHOO_ROSTER_WORKFLOW.md"), encoding="utf-8") as f:
            doc = f.read()
        for needle in ("gh secret set YAHOO_STORAGE_STATE", "export-state", "gh workflow run \"Update Yahoo Rosters\"",
                       "Allow GitHub", "CONFLICT", "NO_CHANGE", "IL included"):
            self.assertIn(needle, doc)


if __name__ == "__main__":
    unittest.main()
