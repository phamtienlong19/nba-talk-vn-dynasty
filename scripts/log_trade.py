#!/usr/bin/env python3
"""Log a pending trade from the short GitHub issue form (.github/ISSUE_TEMPLATE/pending-trade.yml).

    ISSUE_BODY="..." ISSUE_NUMBER=12 python3 scripts/log_trade.py --out artifacts/log-trade [--data-dir DIR]

The body has one line per player, `Walter -> Bz` (player, then the team that receives him; `->`, `→` or `to`). Names match the CURRENT
rosters, ignoring case and accents; a short name works when it is unique. Picks are not handled here (log those in chat).

  OK      every line resolved, nothing ambiguous: an AGREED entry is written to data/2026-27/season_transactions.json and the rule check
          (scripts/trade_checker.py) is attached as FACTS. A blocked trade is still logged: the commissioner decides, not this script.
  ASK     something is ambiguous, unknown or already logged: the comment says what, nothing is written.

When Yahoo processes the trade the roster update marks it COMPLETED, and VOID when it is vetoed (scripts/update_yahoo_rosters.py).
The issue text is DATA: it is read from the environment, never put in a shell command. Writes comment.md and result.json to --out."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import league_state as ls  # noqa: E402
import season_state as ss  # noqa: E402
import trade_checker as tc  # noqa: E402

ARROW = re.compile(r"^\s*(?:[-*]\s*)?(.+?)\s*(?:->|→|=>|\bto\b)\s*(.+?)\s*$", re.I)
ALIASES = {"longcon": "franchise-04", "long con": "franchise-04"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s).replace("đ", "d").replace("Đ", "D"))
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if not unicodedata.combining(c)).lower())


def parse(body: str) -> list:
    """-> [(player text, team text)] from every line that has an arrow; form headings and blanks are ignored."""
    out = []
    for line in (body or "").splitlines():
        if line.lstrip().startswith("#") or not line.strip():
            continue
        m = ARROW.match(line)
        if m:
            out.append((m.group(1).strip(), m.group(2).strip()))
    return out


def resolve_team(si, text):
    n = norm(text)
    if n in {norm(k) for k in ALIASES}:
        return next(v for k, v in ALIASES.items() if norm(k) == n)
    hit = [f for f, short in si["shorts"].items() if norm(short) == n]
    return hit[0] if len(hit) == 1 else None


def resolve_player(si, state, text):
    """-> (key, None) or (None, [candidate descriptions]) when nothing or several players match."""
    n = norm(text)
    if len(n) < 3:
        return None, []
    names = {k: norm(ls.player_name(si, k)) for k in state["playerOwner"]}
    exact = [k for k, v in names.items() if v == n]
    found = exact or [k for k, v in names.items() if n in v]
    if len(found) == 1:
        return found[0], None
    return None, [f"{ls.player_name(si, k)} ({si['shorts'][state['playerOwner'][k]]})" for k in sorted(found, key=lambda k: names[k])][:8]


def next_txn_id(doc) -> str:
    year = doc.get("season", "2026-27")[:4]
    n = 1 + max([int(t["txnId"].rsplit("-", 1)[1]) for t in doc["transactions"] if t["txnId"].startswith(f"PROP-{year}-")] or [0])
    return f"PROP-{year}-{n:03d}"


def build(si, state, body, now, issue=None, rules=None) -> dict:
    """-> {"status": OK|ASK, "comment": markdown, "entry": the ledger entry (OK only)}."""
    lines = parse(body)
    if not lines:
        return {"status": "ASK", "comment": "I found no trade lines. Write one line per player, like `Walter -> Bz` (the player, then the team that receives him)."}
    problems, moves = [], []
    for ptxt, ttxt in lines:
        to = resolve_team(si, ttxt)
        key, cands = resolve_player(si, state, ptxt)
        if to is None:
            problems.append(f"- `{ttxt}` is not a team. Teams: " + ", ".join(sorted(si["shorts"].values())) + ".")
        if key is None:
            problems.append(f"- `{ptxt}`: " + ("no player on a roster matches." if not cands else "matches several: " + ", ".join(cands) + ". Use more of the name."))
        if to and key:
            frm = state["playerOwner"][key]
            if frm == to:
                problems.append(f"- {ls.player_name(si, key)} is already on {si['shorts'][to]}.")
            elif any(m["key"] == key for m in moves):
                problems.append(f"- {ls.player_name(si, key)} appears twice.")
            else:
                moves.append({"key": key, "from": frm, "to": to})
    if problems:
        return {"status": "ASK", "comment": "Nothing was logged. Please fix and open a new issue:\n\n" + "\n".join(problems)}
    want = {(m["key"], m["to"]) for m in moves}
    for t in si["seasonTxns"]:
        if t["status"] in ("PROPOSED", "AGREED") and {(a["playerKey"], a["to"]) for a in t["assets"] if a["type"] == "player"} == want:
            return {"status": "ASK", "comment": f"Nothing was logged: this trade is already logged as {t['txnId']} ({t['status']})."}
    result = tc.check_proposal(si, state, moves, now, rules)
    teams = sorted({m["from"] for m in moves} | {m["to"] for m in moves})
    described = "; ".join(f"{ls.player_name(si, m['key'])} to {si['shorts'][m['to']]}" for m in moves)
    doc = ss._load(os.path.join(si["dataDir"], "season_transactions.json"))
    entry = {
        "txnId": next_txn_id(doc), "type": "TRADE", "status": "AGREED", "label": " ↔ ".join(si["shorts"][f].upper() for f in teams),
        "participants": teams,
        "assets": [{"type": "player", "playerKey": m["key"], "name": ls.player_name(si, m["key"]), "from": m["from"], "to": m["to"]} for m in moves],
        "recordedAt": now,
        "directionCheck": {"status": "VERIFIED", "described": described,
                           "verified": f"Roster snapshot {si['rosterSnapshot']['snapshotId']} (verified {si['rosterSnapshot']['verifiedAt']}): every player is on the team he is traded from, so the described direction is executable."},
        "note": "Pending: logged from the pending-trade form. Cap, roster and cooldown results are computed by the Trade Lab, not decided here. The roster update marks it COMPLETED when Yahoo processes it, VOID if Yahoo vetoes it.",
        "source": f"League owner, GitHub issue #{issue}: {described}." if issue else f"League owner via the pending-trade form: {described}.",
        "statusHistory": [{"status": "AGREED", "at": now, "by": "pending-trade form"}],
    }
    L = [f"Logged as **{entry['txnId']}** (AGREED): {described}.", "", f"Rule check (facts, not a verdict): **{result['status']}**", ""]
    for r in result["rules"]:
        if r["level"] != "info":
            L.append(f"- {r['level'].upper()} · {(r['team'] or 'league')}: {r['reason']}")
    L += ["", "The trade shows under Trades waiting once the PR with this entry merges. When Yahoo processes it the roster update marks it COMPLETED; if Yahoo vetoes it, VOID. The commissioner decides whether it is acceptable."]
    return {"status": "OK", "comment": "\n".join(L), "entry": entry}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--data-dir", default=ss.DATA_DIR)
    a = ap.parse_args(argv)
    body, issue = os.environ.get("ISSUE_BODY", ""), os.environ.get("ISSUE_NUMBER", "")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    si = ss.load_season(ls.load_inputs(a.data_dir), a.data_dir)
    res = build(si, ss.season_state(si), body, now, issue or None)
    if res["status"] == "OK":
        path = os.path.join(a.data_dir, "season_transactions.json")
        doc = ss._load(path)
        doc["transactions"].append(res["entry"])
        ss._write(path, doc)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "comment.md"), "w", encoding="utf-8") as f:
        f.write(res["comment"] + "\n")
    with open(os.path.join(a.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump({"status": res["status"], "txnId": (res.get("entry") or {}).get("txnId", "")}, f)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"status={res['status']}\ntxn={(res.get('entry') or {}).get('txnId', '')}\n")
    print(f"{res['status']}: {(res.get('entry') or {}).get('txnId', 'nothing logged')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
