#!/usr/bin/env python3
"""Execution wrapper for the `Update Yahoo Rosters` workflow: fetch -> validate -> reconcile -> report (-> apply).

    python3 scripts/update_yahoo_rosters.py --engine browser --storage-state FILE --out artifacts/yahoo-roster-update [--apply]

It adds no scraper and no ownership model: it calls the existing read-only fetcher and validator (yahoo_rosters.py), the
existing reconciliation (yahoo_rosters.reconcile, which runs import_rosters.build_snapshot / diff in memory) and, only with
--apply and an unambiguous result, the existing reviewed importer (import_rosters.commit). The pull request the
workflow opens is the review.

Outcomes (written to $GITHUB_OUTPUT as `outcome`):
  FAILED     authentication error, incomplete or empty roster, duplicate Yahoo player id, parse failure, unmapped team.
             Exit 1. Nothing is written except the report.
  NO_CHANGE  nothing material changed: Yahoo matches the verified snapshot, or differs only in lineup-slot moves (bench <->
             active), which do not affect ownership, payroll, IL labels or the checks. Exit 0, no PR.
  CONFLICT   the capture cannot be imported without a human decision: an ownership change that is neither a recorded completed
             transaction nor a drop followed by a pickup in Yahoo's transaction log, a completed transaction Yahoo does not
             reflect, or any import-blocking problem. Exit 0; the report is the deliverable and canonical data is NOT modified.
  READY      only adds / drops / pickups / lineup / IL / status changes remain. With --apply the snapshot is committed, in the
             working tree only (the workflow puts it in a PR).

A player on a different team than ours is read from Yahoo's public transaction log (yahoo_transactions.py): dropped by our
team, then picked up by Yahoo's, with no trade in between, counts as a pickup (owner decision 2026-11-29). If the log cannot be
read, or says anything else, it stays a CONFLICT.

Payroll is the existing top-9 frozen-salary rule over ALL owned players, IL included; IL labels are kept in the output.
Frozen salaries, the keeper freeze, the ledger and historical snapshots are never written (checked by hash on --apply).
Standard library only (plus the existing Playwright dependency when --engine browser).
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import hashlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import import_rosters as ir  # noqa: E402
import league_state as ls  # noqa: E402
import season_state as ss  # noqa: E402
import yahoo_rosters as yr  # noqa: E402
import yahoo_transactions as yt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTOMERGE_MAX_CHANGES = 40  # adds + drops + IL moves per day since the last snapshot; a bigger swing looks like a bad page, not a week of pickups
LONG_TERM = ("O", "OUT", "INJ", "OFS")  # Yahoo statuses that mean out (config/roster_rules.json longTermInjured.outStatuses)
FAILURE_HELP = {
    "AUTH_REQUIRED": "Yahoo returned a sign-in page or the stored session is unusable. Re-run `yahoo_rosters.py login` and "
                     "`export-state` locally, then update the YAHOO_STORAGE_STATE secret (docs/YAHOO_ROSTER_WORKFLOW.md).",
    "CONSENT_REQUIRED": "Yahoo returned a consent page. Sign in once in the login browser, accept it, export the state again.",
    "NO_ROSTER_TABLE": "the page has no roster table (Yahoo layout changed, or not a team page): parse failure.",
    "WRONG_TEAM": "Yahoo returned a different team than requested.",
    "NO_PLAYWRIGHT": "Playwright is not installed on the runner.",
}


class CheckFailed(RuntimeError):
    pass


# ------------------------------------------------------------ small helpers
def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def protected_files(data_dir):
    """Canonical data a roster update must never change (hashes are compared before and after --apply)."""
    out = {}
    for rel in ("salary_freeze.json", "keeper_freeze.json", "trades.json", "draft_state.json", "picks.json",
                "season_transactions.json", "franchises.json", "provisional_players.json", os.path.join("snapshots", "POST_DRAFT.json")):
        p = os.path.join(data_dir, rel)
        if os.path.exists(p):
            out[rel] = _sha(p)
    snaps = os.path.join(data_dir, "rosters", "snapshots")
    for f in sorted(os.listdir(snaps)):
        out[os.path.join("rosters", "snapshots", f)] = _sha(os.path.join(snaps, f))
    return out


def write_outputs(path, values: dict):
    """Append `key=value` lines to $GITHUB_OUTPUT (single-line values only)."""
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        for k, v in values.items():
            f.write(f"{k}={str(v).splitlines()[0] if str(v) else ''}\n")


def _fmt_cap(x):
    return f"{x:g}"


# ------------------------------------------------------------------ checks
def _canonical_key(si, aliases, team_row):
    k, _how, _note = ir.resolve_player(si, aliases, team_row)
    return k


def automerge_ok(outcome, d, days=1) -> bool:
    """May the workflow merge this PR itself once its checks pass? Only a READY capture whose whole change is free-agent
    adds / drops (a pickup of a dropped player included), IL moves and statuses (READY already excludes every other ownership
    change, unreflected trades and import-blocking problems) and is small enough to look like real activity rather than a
    broken page. Everything else waits for a human."""
    changes = len(d["added"]) + len(d["dropped"]) + len(d.get("pickups", ())) + len(d["ilMoves"])
    # the limit is per day since the last verified snapshot: a catch-up after an outage is naturally bigger. A processed trade that Yahoo's log
    # explains in full (find_trades) is recorded in the same PR and merges like the rest (owner decision, 2026-12-18).
    return outcome == "READY" and not d["changedTeam"] and changes <= AUTOMERGE_MAX_CHANGES * max(1, math.ceil(days))


def explain_pickups(cfg, fetcher, si, d, since, until, delay=None) -> str:
    """Move the team changes that Yahoo's log shows as drop-then-pickup from d["changedTeam"] to d["pickups"].
    -> why the log could not be used ("" = it was read, or nothing needed it)."""
    d.setdefault("pickups", [])
    d.setdefault("trades", [])
    d.setdefault("vetoes", [])
    open_txns = [t for t in si["seasonTxns"] if t["status"] in ("PROPOSED", "AGREED") and t["type"] == "TRADE"]
    if not d["changedTeam"] and not open_txns:
        return ""
    fetch_since = min([since] + [t["recordedAt"][:10] + "T00:00:00Z" for t in open_txns])   # a veto can predate the last snapshot
    try:
        events = yt.fetch_events(cfg, fetcher, fetch_since, delay)
    except yt.TransactionsError as e:
        return str(e)
    team_map, _ = ir.load_maps(si["dataDir"])
    yahoo_team = {si["shorts"][yr.franchise_for(cfg, team_map, t)]: t for t in cfg["teamIds"] if yr.franchise_for(cfg, team_map, t)}
    left = []
    for x in d["changedTeam"]:
        key = x["key"] if ".p." in x["key"] else (si["extraPlayers"].get(x["key"]) or {}).get("yahooPlayerKey") or ""
        chain = key and yt.explain_move(events, key.split(".p.")[-1], yahoo_team.get(x["from"]), yahoo_team.get(x["to"]), since, until)
        if chain:
            x["steps"] = chain
            d["pickups"].append(x)
        else:
            left.append(x)
    d["changedTeam"] = left
    d["trades"] = find_trades(events, si, yahoo_team, d, since, until)
    d["vetoes"] = find_vetoes(events, open_txns, fetch_since)
    return ""


def find_vetoes(events, open_txns, since) -> list:
    """Logged (PROPOSED / AGREED) trades that Yahoo's log shows as vetoed for exactly their players: [{"txnId", "at"}]. A veto moves nobody."""
    found = []
    for tr in yt.trades(events, since):
        if tr["status"] != "VETOED":
            continue
        for t in open_txns:
            players = {a["playerKey"].split(".p.")[-1] for a in t["assets"] if a["type"] == "player"}
            if players and players == set(tr["players"]) and tr["at"] >= t["recordedAt"][:10] and not any(v["txnId"] == t["txnId"] for v in found):
                found.append({"txnId": t["txnId"], "at": tr["at"]})
    return found


def find_trades(events, si, yahoo_team, d, since, until) -> list:
    """Processed two-team player-for-player trades that Yahoo's log shows and that explain EVERY team change of their players: removed from
    d["changedTeam"] and returned as ledger entries to record (COMPLETED). Anything else (picks, three teams, a veto, a player that did not
    move as the log says) stays a CONFLICT for a human."""
    rev = {v: k for k, v in si["shorts"].items()}
    by_pid = {}
    for x in d["changedTeam"]:
        key = x["key"] if ".p." in x["key"] else (si["extraPlayers"].get(x["key"]) or {}).get("yahooPlayerKey") or ""
        if key:
            by_pid[key.split(".p.")[-1]] = x
    found, taken = [], set()
    for tr in yt.trades(events, since, until):
        if tr["status"] != "PROCESSED" or len(tr["moves"]) < 2:
            continue
        xs = [by_pid.get(m["playerId"]) for m in tr["moves"]]
        if any(x is None for x in xs) or any(id(x) in taken for x in xs):
            continue
        if any(yahoo_team.get(x["to"]) != m["to"] for x, m in zip(xs, tr["moves"])) or {x["from"] for x in xs} != {x["to"] for x in xs} or len(
                {x["to"] for x in xs}) != 2:
            continue
        if any(len([e for e in events if e["playerId"] == m["playerId"] and e["kind"] != "OTHER" and e["at"] >= tr["at"]]) != 1 for m in tr["moves"]):
            continue  # he was traded, then dropped / moved again: the final owner is not the trade's doing
        taken.update(id(x) for x in xs)
        found.append({"at": tr["at"], "picks": tr["picks"], "assets": [{"type": "player", "playerKey": x["key"], "name": x["player"], "from": rev[x["from"]], "to": rev[x["to"]]}
                                                 for x in xs]})
    d["changedTeam"] = [x for x in d["changedTeam"] if id(x) not in taken]
    return found


def record_vetoes(data_dir, vetoes, now) -> list:
    """Set each logged trade Yahoo vetoed to VOID with the veto time as evidence. Nothing moved, so no roster changes. -> the txnIds."""
    path = os.path.join(data_dir, "season_transactions.json")
    doc = ss._load(path)
    for v in vetoes:
        t = next(t for t in doc["transactions"] if t["txnId"] == v["txnId"])
        t["status"] = "VOID"
        t["statusHistory"].append({"status": "VOID", "at": v["at"], "by": "Yahoo transaction log",
                                   "note": f"Vetoed: Yahoo's public transaction log shows 'Vetoed Trade' for its players, {yt.pacific(v['at'])} (read {now[:10]}). Nothing was applied."})
    ss._write(path, doc)
    return [v["txnId"] for v in vetoes]


def record_trades(data_dir, si, trades, snapshot_id, verified_at, now) -> list:
    """Write each processed trade into the ledger as COMPLETED (completing a logged PROPOSED / AGREED entry for the same players when there is
    one, otherwise a new PROP entry). -> the txnIds touched."""
    path = os.path.join(data_dir, "season_transactions.json")
    doc = ss._load(path)
    ids = []
    for tr in trades:
        want = {(a["playerKey"], a["to"]) for a in tr["assets"]}
        label = " ↔ ".join(si["shorts"][f].upper() for f in sorted({a["from"] for a in tr["assets"]}))
        evidence = {"status": "COMPLETED", "at": tr["at"], "by": "Yahoo transaction log",
                    "note": f"Processed on Yahoo {yt.pacific(tr['at'])}: Yahoo's public transaction log shows 'Traded to' for every player (read {now[:10]}). Recorded by the roster update."}
        hit = next((t for t in doc["transactions"] if t["status"] in ("PROPOSED", "AGREED")
                    and {(a["playerKey"], a["to"]) for a in t["assets"] if a["type"] == "player"} == want), None)
        if tr.get("picks"):   # the log names picks only as text: ownership of them is the commissioner's to reconcile
            evidence["note"] += f" Also in the trade (not mapped to pick ownership here): {'; '.join(tr['picks'])}."
        if hit:
            hit["status"] = "COMPLETED"
            hit["effectiveAt"] = tr["at"]
            hit["statusHistory"].append(evidence)
            ids.append(hit["txnId"])
            continue
        year = doc.get("season", "2026-27")[:4]
        n = 1 + max([int(t["txnId"].rsplit("-", 1)[1]) for t in doc["transactions"] if t["txnId"].startswith(f"PROP-{year}-")] or [0])
        txn = f"PROP-{year}-{n:03d}"
        described = "; ".join(f"{a['name']} to {si['shorts'][a['to']]}" for a in tr["assets"])
        doc["transactions"].append({
            "txnId": txn, "type": "TRADE", "status": "COMPLETED", "label": label,
            "participants": sorted({a["from"] for a in tr["assets"]}), "assets": tr["assets"], "recordedAt": now,
            "directionCheck": {"status": "VERIFIED", "described": described,
                               "verified": f"Yahoo's public transaction log shows each player traded to the team named, and the previous verified roster snapshot had them on the other team, so the direction was executable. Snapshot {snapshot_id} (verified {verified_at}) reflects it."},
            "note": "Processed on Yahoo and recorded automatically by the roster update. Applied once on top of the latest verified snapshot until a Yahoo snapshot reflects it. Cap, roster and cooldown results are computed by the Trade Lab, not decided here."
                    + (f" Picks in the trade, not recorded as assets: {'; '.join(tr['picks'])}." if tr.get("picks") else ""),
            "source": f"Yahoo public transaction log (read-only, read {now[:10]}): trade processed {yt.pacific(tr['at'])}.",
            "statusHistory": [evidence], "effectiveAt": tr["at"]})
        ids.append(txn)
    ss._write(path, doc)
    return ids


def double_checks(si_new, aliases, obs, snap, baseline_checks, new_state) -> dict:
    """Cross-checks on the proposed state. Nothing here changes data; findings go to the report."""
    rules = ss._load(ss.RULES_PATH)
    slot_pos = rules["lineupSlots"]
    out = {"metadataDrift": [], "slotIneligible": [], "healthyOnIL": [], "injuredOffIL": [], "ilLabelsLost": [],
           "payrollMismatch": [], "antiTank": []}
    il_in_obs, il_in_snap = set(), {r["playerKey"] for rows in snap["teams"].values() for r in rows if r.get("slot") in ss.SLOTS_IL}
    for t in obs["teams"]:
        for p in t["players"]:
            row = {"team": t["teamId"], "playerKey": p.get("playerKey"), "playerId": p.get("playerId"), "name": p.get("name"), "slot": p.get("slot")}
            key = _canonical_key(si_new, aliases, row)
            slot = ir.norm_slot(p.get("slot"))
            status = (p.get("injury") or "").upper() or None
            elig = (ls.player_meta(si_new, key).get("eligiblePositions") if key else None) or []
            il_ok = "IL" in elig if elig else None  # Yahoo's own IL eligibility; None = unknown (provisional / unlisted player)
            if slot in ss.SLOTS_IL:
                il_in_obs.add(key)
                if il_ok is False and status not in LONG_TERM and status not in rules["longTermInjured"].get("ilEligibleStatuses", ()):
                    # IL eligibility comes from the player registry, which can lag a day: a player Yahoo now shows as Out is fine
                    out["healthyOnIL"].append(f"{p['name']} (team {t['teamId']}) is on IL but Yahoo lists him as neither IL-eligible nor Out/injured")
                elif status in rules["longTermInjured"]["ineligibleStatuses"]:
                    out["healthyOnIL"].append(f"{p['name']} (team {t['teamId']}) is on IL with Yahoo status {status}, which is not IL-eligible (Yahoo allows Out / Injured / Out for season / Doubtful)")
                elif il_ok is None and status is None:
                    out["healthyOnIL"].append(f"{p['name']} (team {t['teamId']}) is on IL but Yahoo shows no injury status")
            elif il_ok or status in LONG_TERM:
                why = ("IL-eligible per Yahoo" + (f", status {status}" if status else "")) if il_ok else f"status {status}"
                out["injuredOffIL"].append(f"{p['name']} (team {t['teamId']}) is injured ({why}) but sits in {slot or 'no slot'}, not IL")
            meta = ls.player_meta(si_new, key) if key else {}
            if meta and (p.get("nbaTeam") or p.get("positions")):  # compare what the team page actually showed
                have = ((meta.get("nbaTeam") or ""), (meta.get("displayPosition") or "").replace(" ", ""))
                seen = ((p.get("nbaTeam") or have[0]), (p.get("positions") or have[1]).replace(" ", ""))
                if have != seen:
                    out["metadataDrift"].append(f"{p['name']}: our data {have[0]} {have[1]}, Yahoo team page {seen[0]} {seen[1]}")
            if slot in slot_pos:
                elig = {x.strip() for x in (p.get("positions") or "").split(",")}
                if elig and not (elig & set(slot_pos[slot])):
                    out["slotIneligible"].append(f"{p['name']} ({p.get('positions')}) is in the {slot} slot")
    out["ilLabelsLost"] = sorted(il_in_obs - il_in_snap)
    for fid in si_new["franchises"]:  # payroll double check: top 9 of ALL owned players, IL included, recomputed independently
        keys = ls.team_players(si_new, new_state, fid)
        caps = sorted((ls.player_cap(si_new, k) for k in keys), reverse=True)
        want = sum(caps[: si_new["capCountTop"]]) if si_new.get("capCountTop") else sum(caps)
        got = ls.team_cap(si_new, new_state, fid)
        if want != got:
            out["payrollMismatch"].append(f"{si_new['shorts'][fid]}: {got:g} != top-9 sum {want:g}")
    for fid in si_new["franchises"]:
        now = ss.roster_checks(si_new, new_state, fid)
        for key, label in (("injured", "injured"), ("singlePosition", "single-position"), ("coverage", "position coverage"), ("lineup", "full lineup")):
            lv = now[key]["level"]
            if lv != "ok":
                was = baseline_checks[fid][key]["level"]
                detail = {"injured": f"{now['injured']['count']}/{now['injured']['max']}",
                          "singlePosition": f"{now['singlePosition']['count']}/{now['singlePosition']['max']}",
                          "coverage": ", ".join([f"short {p}" for p in now["coverage"]["short"]] + [f"short {c}" for c in now["coverage"]["shortCombo"]]),
                          "lineup": f"{now['lineup']['filled']}/{now['lineup']['slots']}" + (f" (cannot fill {', '.join(now['lineup']['empty'])})" if now["lineup"]["empty"] else "")}[key]
                out["antiTank"].append({"team": si_new["shorts"][fid], "check": label, "level": lv, "detail": detail,
                                        "isNew": was != lv})
    return out


# ------------------------------------------------------------------ report
FLAG_KEYS = ("metadataDrift", "slotIneligible", "healthyOnIL", "injuredOffIL")


def flag_count(dc) -> int:
    """Compliance findings worth a human look: anti-tank limits not ok + roster/IL/metadata cross-check hits."""
    return len(dc["antiTank"]) + sum(len(dc[k]) for k in FLAG_KEYS)


def checks_section(dc) -> list:
    """The anti-tank limits and the roster / IL cross-checks, as report lines (identical for every outcome)."""
    L = ["", "## Anti-tank roster checks (evidence only)", ""]
    if dc["antiTank"]:
        L += [f"- {x['team']} — {x['check']}: **{x['level']}** {x['detail']}" + (" (new)" if x["isNew"] else "") for x in dc["antiTank"]]
    else:
        L.append("- every team is within every limit")
    L += ["", "## Double checks", ""]
    for key, title in (("metadataDrift", "Team / position eligibility differs from our data (the Update Player Metadata workflow refreshes it daily; or run `refresh_player_metadata.py`)"),
                       ("slotIneligible", "Player in a lineup slot he is not eligible for"),
                       ("healthyOnIL", "Parked on IL but not IL-eligible"), ("injuredOffIL", "Injured (IL-eligible or Out) but not on IL"),
                       ("ilLabelsLost", "IL labels lost in the snapshot"), ("payrollMismatch", "Payroll mismatch")):
        items = dc[key]
        L.append(f"- {title}: " + ("none" if not items else f"**{len(items)}**"))
        L += [f"  - {x}" for x in items[:25]]
    return L


def no_change_report(obs, si, dc, why, run_info="") -> str:
    """NO_CHANGE is still a compliance check: the rosters are re-examined against the rules on every run."""
    L = ["# Update Yahoo Rosters — NO_CHANGE", "", f"Captured {obs['capturedAt']} · {obs['method']} · {len(obs['teams'])} teams · "
         f"{sum(len(t['players']) for t in obs['teams'])} players" + (f" · {run_info}" if run_info else ""), "", why,
         "", f"**Compliance flags on the current rosters: {flag_count(dc)}**" + (" — see below; they are for the commissioner, nothing was changed." if flag_count(dc) else " — none.")]
    return "\n".join(L + checks_section(dc)) + "\n"


def build_report(outcome, obs, check, rec, dc, si, baseline, new_state, conflicts, run_info="") -> str:
    L = [f"# Update Yahoo Rosters — {outcome}", ""]
    L.append(f"Captured {obs['capturedAt']} · {obs['method']} · league {obs['leagueId']} · {len(obs['teams'])} teams · "
             f"{sum(len(t['players']) for t in obs['teams'])} players" + (f" · {run_info}" if run_info else ""))
    if outcome == "FAILED":
        L += ["", "## Why the run failed", ""]
        for b in check["blocking"]:
            help_ = FAILURE_HELP.get(b["code"].replace("FETCH_", ""), "")
            L.append(f"- **{b['code']}** — {b['detail']}" + (f"\n  - {help_}" if help_ else ""))
        L += ["", "Nothing was written. Canonical data is unchanged."]
        return "\n".join(L) + "\n"
    d = rec["diff"]
    L += ["", "## Summary", "",
          f"- ownership adds (on Yahoo only): **{len(d['added'])}** · drops (ours only): **{len(d['dropped'])}** · "
          f"pickups of dropped players: **{len(d.get('pickups', ()))}** · team changes: **{len(d['changedTeam'])}** · IL moves: {len(d['ilMoves'])} · "
          f"lineup-only: {len(d['lineupOnly'])} · unchanged: {d['unchanged']}",
          "- salaries: frozen (`salary_freeze.json` is never written); payroll = top 9 of ALL owned players, **IL included**; "
          f"unlisted players are $0 by league rule ({len(rec['report'].get('unlisted', []))} new)"]
    if conflicts:
        L += ["", "## Unresolved discrepancies — needs a human decision (canonical data NOT modified)", ""]
        L += [f"- {c}" for c in conflicts]
    snap_status = {r["playerKey"]: r.get("status") for rows in rec["snapshot"]["teams"].values() for r in rows}
    snap_slot = {r["playerKey"]: r.get("slot") for rows in rec["snapshot"]["teams"].values() for r in rows}

    def tag(k):  # lineup slot (IL emphasised) and Yahoo status, as observed
        slot = snap_slot.get(k)
        out = f" **[{slot}]**" if slot in ss.SLOTS_IL else (f" [{slot}]" if slot else "")
        return out + (f" `{snap_status[k]}`" if snap_status.get(k) else "")

    for key, title in (("added", "Adds — on Yahoo, not on our roster"), ("dropped", "Removals — on our roster, not on Yahoo"),
                       ("changedTeam", "Ownership changes — a player is on a different team than ours")):
        if d[key]:
            L += ["", f"## {title}", ""]
            for x in d[key]:
                if key == "changedTeam":
                    L.append(f"- {x['player']}: ours **{x['from']}** → Yahoo **{x['to']}** — {x['note']}")
                elif key == "added":
                    L.append(f"- {x['player']} → {x['team']}{tag(x['key'])}")
                else:
                    L.append(f"- {x['player']} ({x['team']}) — {x['note']}")
    if d.get("pickups"):
        L += ["", "## Moves explained by Yahoo's transaction log (dropped, then picked up)", ""]
        for x in d["pickups"]:
            drop, add = x["steps"][0], x["steps"][-1]
            L.append(f"- {x['player']}: dropped by **{x['from']}** {yt.pacific(drop['at'])} → added by **{x['to']}** {yt.pacific(add['at'])}")
    if d.get("trades"):
        L += ["", "## Trades Yahoo processed, recorded in the ledger as COMPLETED (the owner merges this PR)", ""]
        for t in d["trades"]:
            L.append(f"- {yt.pacific(t['at'])}: " + "; ".join(f"{a['name']} {si['shorts'][a['from']]} → {si['shorts'][a['to']]}" for a in t["assets"])
                     + (f" — also in the trade, picks for the commissioner to reconcile: {'; '.join(t['picks'])}" if t.get("picks") else ""))
    if d.get("vetoes"):
        L += ["", "## Logged trades Yahoo vetoed, set to VOID in the ledger", ""]
        L += [f"- {v['txnId']}: vetoed {yt.pacific(v['at'])}" for v in d["vetoes"]]
    if d.get("logProblem"):
        L += ["", f"Yahoo's transaction log could not be used to explain team changes: {d['logProblem']}"]
    if d["ilMoves"]:
        L += ["", "## IL moves (payroll unchanged: IL players count like anyone else)", ""]
        L += [f"- {x['player']} ({x['team']}): {x['from']} → {x['to']}" for x in d["ilMoves"]]
    if d["lineupOnly"]:
        L += ["", f"{len(d['lineupOnly'])} players also moved between bench and lineup slots (not listed: no effect on ownership, payroll or the checks)."]
    old = baseline["status"]
    changes = [(k, old.get(k), s) for k, s in sorted(snap_status.items(), key=lambda kv: ls.player_name(si, kv[0])) if old.get(k) != s]
    changes += [(k, o, None) for k, o in sorted(old.items(), key=lambda kv: ls.player_name(si, kv[0])) if k not in snap_status and k in snap_slot]
    if changes:
        L += ["", "## Status changes", ""] + [f"- {ls.player_name(si, k) if ls.player_meta(si, k) else k}: {o or '—'} → {n or '—'}" for k, o, n in changes[:80]]
    L += ["", "## Salary-cap effects (top 9 frozen salaries, IL included)", "", "| Team | Players | IL | Counted before → after | Healthy | Band |", "|---|---|---|---|---|---|"]
    for p in rec["payroll"]:
        fid = next(f for f, s in si["shorts"].items() if s == p["team"])
        il_cap = sum(r["c"] for r in ss.ranked_roster(si, new_state, fid) if r["k"] in ss.injured_keys(new_state, [r["k"]]) and not r["x"])  # IL slot or Out status
        move = f"{_fmt_cap(p['capNow'])} → {_fmt_cap(p['capIfImported'])}" + (f" ({p['capIfImported'] - p['capNow']:+g})" if p["capIfImported"] != p["capNow"] else "")
        L.append(f"| {p['team']} | {p['count']} | {p['il']} | {move} | {_fmt_cap(p['capIfImported'] - il_cap)} | {ls.cap_status(si, p['capIfImported'])} |")
    if rec["salaryEvidence"]:
        L += [""] + [f"- Yahoo keeper-salary label for {x['player']} is {x['yahooKeeperSalary']:g}; frozen salary {x['frozen']:g} (frozen wins)" for x in rec["salaryEvidence"]]
    L += checks_section(dc)
    if rec["report"]["warnings"]:
        prov = [w for w in rec["report"]["warnings"] if w["code"] == "PROVISIONAL_LINK_CANDIDATE"]
        unl = [w for w in rec["report"]["warnings"] if w["code"] == "UNLISTED_PLAYER_ZERO_SALARY"]
        L += ["", f"- provisional rookies listed under Yahoo ids (link candidates, not linked): {len(prov)}",
              f"- unlisted players priced at $0 by league rule: {len(unl)}"]
    L += ["", "## Recorded transactions", ""] + ([f"- {t['txnId']} {t.get('label') or ''}: {'reflected on Yahoo' if t['reflected'] else '**NOT reflected**'}"
                                                  for t in d["transactions"]] or ["- none pending"])
    L += ["", "Differences are observations. No transaction was created and no historical ownership was overridden."]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------- run
def run(cfg, fetcher, out_dir, data_dir=ss.DATA_DIR, apply=False, regenerate=False, delay=None, run_info="", now=None):
    """-> {outcome, report, observation, exit}. Writes report.md / observation.json (+ the data change with apply)."""
    os.makedirs(out_dir, exist_ok=True)
    started = now or yr.now_utc()
    teams, errors = yr.fetch_teams(cfg, cfg["teamIds"], fetcher, delay=delay)
    obs = yr.make_observation(cfg, teams, started, fetcher.method, errors, requested=cfg["teamIds"])
    check = yr.validate_observation(obs, cfg, True)
    result = {"outcome": "FAILED", "exit": 1, "observation": None}

    def finish(outcome, report, exit_code, obs_saved=True):
        with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as f:
            f.write(report)
        if obs_saved and obs["teams"]:
            ss._write(os.path.join(out_dir, "observation.json"), obs)
            result["observation"] = os.path.join(out_dir, "observation.json")
        result.update(outcome=outcome, report=report, exit=exit_code)
        return result

    if check["blocking"]:
        return finish("FAILED", build_report("FAILED", obs, check, None, None, None, None, None, [], run_info), 1, obs_saved=False)
    si = ss.load_season(ls.load_inputs(data_dir=data_dir), data_dir=data_dir)
    yr.check_game_key(si, cfg)
    rec = yr.reconcile(si, obs, data_dir)
    if rec["unmappedTeams"] or rec["diff"] is None:
        bad = {"blocking": [{"code": "UNMAPPED_TEAM", "detail": f"Yahoo teams {rec['unmappedTeams']} have no yahooTeamKey in rosters/team_map.json"}
                            if rec["unmappedTeams"] else {"code": "DUPLICATE_OR_UNMATCHED", "detail": str(rec["report"]["blocking"][:3])}]}
        return finish("FAILED", build_report("FAILED", obs, bad, None, None, None, None, None, [], run_info), 1)
    snap, d = rec["snapshot"], rec["diff"]
    si_new = ir.with_unlisted(si, rec["report"])
    si2 = dict(si_new, rosterSnapshot=snap)
    new_state = ss.season_state(si2)
    base_state = ss.season_state(si)
    baseline = {"status": base_state.get("status", {}), "checks": {f: ss.roster_checks(si, base_state, f) for f in si["franchises"]}}
    _, aliases = ir.load_maps(data_dir)
    dc = double_checks(si2, aliases, obs, snap, baseline["checks"], new_state)
    result["flags"] = flag_count(dc)
    if dc["payrollMismatch"] or dc["ilLabelsLost"]:
        check = {"blocking": [{"code": "INTERNAL_CHECK", "detail": "; ".join(dc["payrollMismatch"] + [f"IL label lost: {k}" for k in dc["ilLabelsLost"]])}]}
        return finish("FAILED", build_report("FAILED", obs, check, None, None, None, None, None, [], run_info), 1)
    if snap["digest"] == si["rosterSnapshot"]["digest"]:
        return finish("NO_CHANGE", no_change_report(obs, si2, dc, f"Yahoo matches the current verified snapshot "
                                                    f"`{si['rosterSnapshot']['snapshotId']}`. Nothing to do.", run_info), 0)
    d["logProblem"] = explain_pickups(cfg, fetcher, si, d, si["rosterSnapshot"]["verifiedAt"], snap["verifiedAt"], delay)
    conflicts = []
    for b in rec["report"]["blocking"]:
        conflicts.append(f"import-blocking {b['code']}: {b.get('team', '')} {b.get('detail')}".replace("  ", " "))
    conflicts += [f"ownership change not in the ledger: {x['player']} ours {x['from']} → Yahoo {x['to']} ({x['note']})" for x in d["changedTeam"]]
    conflicts += [f"completed transaction {t['txnId']} is not reflected on Yahoo" for t in d["transactions"] if not t["reflected"]]
    if snap["verifiedAt"] <= si["rosterSnapshot"]["verifiedAt"]:
        conflicts.append(f"the capture ({snap['verifiedAt']}) is not newer than the current verified snapshot ({si['rosterSnapshot']['verifiedAt']})")
    if any(h.get("digest") == snap["digest"] for h in si["rosterIndex"]["history"]):
        conflicts.append("Yahoo matches an OLDER verified snapshot exactly (a reverted state): needs a human look")
    new_status = {r["playerKey"]: r["status"] for rows in snap["teams"].values() for r in rows if r.get("status")}
    status_changed = new_status != {k: v for k, v in baseline["status"].items() if k in new_state["playerOwner"]}
    material = bool(d["added"] or d["dropped"] or d["pickups"] or d.get("trades") or d.get("vetoes") or d["changedTeam"] or d["ilMoves"] or status_changed or rec["report"].get("unlisted"))
    if not conflicts and not material:  # lineup-slot churn only: not worth a snapshot or a PR
        return finish("NO_CHANGE", no_change_report(
            obs, si2, dc, f"Ownership, IL labels and statuses match the current verified snapshot `{si['rosterSnapshot']['snapshotId']}`; "
                          f"{len(d['lineupOnly'])} players only moved between bench and lineup slots, which does not affect ownership, "
                          "payroll or the checks. Nothing to do.", run_info), 0)
    outcome = "CONFLICT" if conflicts else "READY"
    age = (dt.datetime.strptime(snap["verifiedAt"], "%Y-%m-%dT%H:%M:%SZ") - dt.datetime.strptime(si["rosterSnapshot"]["verifiedAt"], "%Y-%m-%dT%H:%M:%SZ")).total_seconds() / 86400
    result["automerge"] = automerge_ok(outcome, d, age)
    report = build_report(outcome, obs, check, rec, dc, si2, baseline, new_state, conflicts, run_info)
    if outcome == "READY" and apply:
        before = protected_files(data_dir)
        rel = ir.commit(si, snap, rec["report"], d, data_dir, reviewed=True)  # the PR is the human review
        after = protected_files(data_dir)
        changed = [k for k in before if before[k] != after.get(k)]
        if changed or set(after) - set(before) != {os.path.join("rosters", rel)}:
            raise CheckFailed(f"protected canonical data changed: {changed}")
        if d.get("trades"):
            record_trades(data_dir, si, d["trades"], snap["snapshotId"], snap["verifiedAt"], yr.now_utc())
        if d.get("vetoes"):
            record_vetoes(data_dir, d["vetoes"], yr.now_utc())
        report += f"\nApplied: `data/2026-27/rosters/{rel}` ({snap['snapshotId']}); the page is rebuilt from the data at deploy (scripts/build_site.py).\n"
        result["snapshot"] = snap["snapshotId"]
    return finish(outcome, report, 0)


def main(argv=None, fetcher=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", choices=("http", "browser"), default="browser")
    ap.add_argument("--storage-state", default=os.environ.get(yr.STATE_ENV))
    ap.add_argument("--out", default=os.path.join(ROOT, "artifacts", "yahoo-roster-update"))
    ap.add_argument("--apply", action="store_true", help="commit the snapshot and regenerate the site when the result is READY")
    args = ap.parse_args(argv)
    cfg = yr.load_config()
    info = f"GitHub run {os.environ['GITHUB_RUN_ID']}" if os.environ.get("GITHUB_RUN_ID") else ""
    try:
        if fetcher is None:
            fetcher = yr.HttpFetcher() if args.engine == "http" else yr.BrowserFetcher(storage_state=args.storage_state)
    except yr.FetchError as e:
        os.makedirs(args.out, exist_ok=True)
        rep = build_report("FAILED", {"capturedAt": yr.now_utc(), "method": args.engine, "leagueId": cfg["leagueId"], "teams": []},
                           {"blocking": [{"code": e.code, "detail": e.detail}]}, None, None, None, None, None, [], info)
        with open(os.path.join(args.out, "report.md"), "w", encoding="utf-8") as f:
            f.write(rep)
        write_outputs(os.environ.get("GITHUB_OUTPUT"), {"outcome": "FAILED", "report": os.path.join(args.out, "report.md")})
        print(f"FAILED: {e}")
        return 1
    try:
        res = run(cfg, fetcher, args.out, apply=args.apply, regenerate=args.apply, delay=None, run_info=info)
    finally:
        fetcher.close()
    write_outputs(os.environ.get("GITHUB_OUTPUT"), {"outcome": res["outcome"], "report": os.path.join(args.out, "report.md"),
                                                    "snapshot": res.get("snapshot", ""), "flags": res.get("flags", 0),
                                                    "automerge": "true" if res.get("automerge") else "false"})
    print(f"{res['outcome']}: report at {os.path.relpath(os.path.join(args.out, 'report.md'), ROOT)}")
    if res.get("flags"):
        print(f"::notice title=Compliance flags::{res['flags']} roster / IL / anti-tank finding(s) for the commissioner. See the report (job summary); nothing was changed.")
    if res["outcome"] == "CONFLICT":
        print("::warning::Yahoo differs from the official rosters in a way that needs a human decision. See the report; nothing was changed.")
    return res["exit"]


if __name__ == "__main__":
    sys.exit(main())
