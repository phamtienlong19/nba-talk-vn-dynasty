#!/usr/bin/env python3
"""Yahoo's public league transaction log (`/nba/<league>/transactions`), read-only anonymous GETs, as a list of events.

    python3 scripts/yahoo_transactions.py [--since 2026-11-25T00:00:00Z]     # print the events since then

    parse_page(html, season)                  -> events of one page, newest first
    fetch_events(cfg, fetcher, since, delay)  -> events from `since` on, oldest first
    explain_move(events, player_id, from_team, to_team, since, until) -> the drop / add chain that moved him, or None

An event is {kind, playerId, teamId, via, at}: kind is ADD, DROP, TRADE (a processed trade; teamId receives him), VETO (a vetoed trade; teamId is
who would have received him) or OTHER (a row this reader does not recognise); at is UTC, converted from the page's US Pacific times. A trade row
may also list things that are not players (draft picks): they come back as events with playerId None and `text`. Anything unreadable raises
TransactionsError: a caller then knows nothing, it never guesses. Standard library only."""
from __future__ import annotations

import argparse
import datetime
import html as htmllib
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import yahoo_rosters as yr  # noqa: E402

PACIFIC = ZoneInfo("America/Los_Angeles")  # the times an anonymous visitor sees (checked against roster captures)
PAGE = 25
MAX_PAGES = 20
ATTEMPTS = 3
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
FMT = "%Y-%m-%dT%H:%M:%SZ"
# a pickup may be listed a few minutes before the capture that no longer shows the player on the old team
SLACK = datetime.timedelta(hours=1)


class TransactionsError(RuntimeError):
    pass


def _text(s):
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _when(s, season_start):
    m = re.match(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{1,2}):(\d\d) ([ap])m$", s)
    if not m or m.group(1) not in MONTHS:
        raise TransactionsError("unreadable time %r" % s)
    month, day, hour, minute = MONTHS[m.group(1)], int(m.group(2)), int(m.group(3)) % 12, int(m.group(4))
    year = season_start if month >= 7 else season_start + 1
    local = datetime.datetime(year, month, day, hour + (12 if m.group(5) == "p" else 0), minute, tzinfo=PACIFIC)
    return local.astimezone(datetime.timezone.utc).strftime(FMT)


def parse_page(html, season="2026-27", league_id="85092") -> list:
    """-> events of one page in page order (newest first). A league with no transactions gives []."""
    table = re.search(r'<table[^>]*\bTst-transaction-table\b[^>]*>(.*?)</table>', html, re.S)
    if not table:
        raise TransactionsError("no transaction table on the page")
    season_start = int(season[:4])
    events = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table.group(1), re.S):
        if _text(row) == "No recent transactions":
            continue
        team = re.search(r'href="(?:https://basketball\.fantasysports\.yahoo\.com)?/nba/%s/(\d+)"' % league_id, row)
        stamp = re.search(r">\s*([A-Z][a-z]{2} \d{1,2}, \d{1,2}:\d\d [ap]m)\s*<", row)
        if not team or not stamp:
            raise TransactionsError("a transaction row without a team or a time: %s" % _text(row)[:120])
        base = {"teamId": int(team.group(1)), "at": _when(stamp.group(1), season_start)}
        found = []
        trade = re.search(r"<td[^>]*>\s*(Vetoed Trade to|Traded to)\s*</td>", row)
        if trade:
            kind = "VETO" if trade.group(1).startswith("Vetoed") else "TRADE"
            for item in re.findall(r"<p[^>]*>(.*?)</p>", row, re.S):
                pid = re.search(r"/nba/players/(\d+)", item)
                if pid:
                    found.append({"kind": kind, "playerId": pid.group(1), "via": trade.group(1)})
                elif _text(item):
                    found.append({"kind": kind, "playerId": None, "via": trade.group(1), "text": _text(item)})
        else:
            for block in re.findall(r'<div class="Pbot-xs">(.*?)</div>', row, re.S):
                pid = re.search(r"/nba/players/(\d+)", block)
                label = re.search(r"<h6[^>]*>(.*?)</h6>", block, re.S)
                via = _text(label.group(1)) if label else ""
                if not pid:
                    continue
                kind = "ADD" if via in ("Free Agent", "Waiver", "Waivers") else "DROP" if via.startswith("To ") else "OTHER"
                found.append({"kind": kind, "playerId": pid.group(1), "via": via})
        if not found:  # a layout this reader does not know: keep the players it names so their moves stay unexplained
            ids = re.findall(r"/nba/players/(\d+)", row)
            if not ids:
                raise TransactionsError("an unreadable transaction row: %s" % _text(row)[:120])
            found = [{"kind": "OTHER", "playerId": i, "via": ""} for i in dict.fromkeys(ids)]
        events += [dict(f, **base) for f in found]
    return events


def page_url(cfg, offset) -> str:
    return "%stransactions?transactionsfilter=all&count=%d" % (cfg["leagueUrl"].format(leagueId=cfg["leagueId"]), offset)


def _get(fetcher, url, sleep):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            status, _final, body = fetcher.get(url)
        except yr.FetchError as e:
            status, body = None, str(e)
        if status == 200:
            return body
        if attempt < ATTEMPTS:
            sleep(2 * attempt)
    raise TransactionsError("could not read %s (%s)" % (url, status or body))


def _utc(s):
    return datetime.datetime.strptime(s, FMT)


def fetch_events(cfg, fetcher, since, delay=None, sleep=time.sleep) -> list:
    """-> every event from `since` (less the slack) on, oldest first, paging back through the log."""
    delay = cfg.get("requestDelaySeconds", 1.5) if delay is None else delay
    if not delay:
        sleep = lambda _s: None  # noqa: E731  (tests: no waiting, retries included)
    floor = (_utc(since) - SLACK).strftime(FMT)
    seen, newest_first = set(), []
    for page in range(MAX_PAGES):
        if page:
            sleep(delay)
        got = parse_page(_get(fetcher, page_url(cfg, page * PAGE), sleep), cfg["season"], cfg["leagueId"])
        fresh = []
        for e in got:
            key = (e["kind"], e.get("playerId"), e.get("text"), e["teamId"], e["at"])
            if key not in seen:  # a new transaction between two page reads shifts the offsets
                seen.add(key)
                fresh.append(e)
        newest_first += fresh
        if not fresh or min(e["at"] for e in got) < floor:
            return [e for e in reversed(newest_first) if e["at"] >= floor]
    raise TransactionsError("the log did not reach %s within %d pages" % (since, MAX_PAGES))


def explain_move(events, player_id, from_team, to_team, since, until=None):
    """Did the player leave `from_team` by being dropped and reach `to_team` by being picked up, between `since` and `until` (the capture that
    showed him there)? -> those events, or None. Any trade or unknown row for him in between means no: that is for a human."""
    floor = (_utc(since) - SLACK).strftime(FMT)
    mine = [e for e in events if e.get("playerId") == str(player_id) and e["at"] >= floor and (until is None or e["at"] <= until)
            and e["kind"] != "VETO"]  # oldest first
    start = next((i for i in range(len(mine) - 1, -1, -1) if mine[i]["kind"] == "DROP" and mine[i]["teamId"] == from_team), None)
    if start is None:
        return None
    owner = None
    for e in mine[start + 1:]:
        if e["kind"] == "ADD" and owner is None:
            owner = e["teamId"]
        elif e["kind"] == "DROP" and owner == e["teamId"]:
            owner = None
        else:
            return None
    return mine[start:] if owner == to_team else None


def trades(events, since, until=None) -> list:
    """Trades and vetoes in the log between `since` and `until`: [{"at", "status": PROCESSED|VETOED|MIXED, "players", "picks" (text of any
    non-player asset), "moves": [{"playerId", "to"}], "complete": bool}], oldest first.
    Yahoo writes one row per receiving team, all with the trade's time. complete = every asset is a player (a draft pick or a row this reader
    cannot name makes the trade a human's to record) and no veto was posted for that time."""
    floor = (_utc(since) - SLACK).strftime(FMT)
    by_time = {}
    for e in events:
        if e["kind"] in ("TRADE", "VETO") and e["at"] >= floor and (until is None or e["at"] <= until):
            by_time.setdefault(e["at"], []).append(e)
    out = []
    for at, rows in sorted(by_time.items()):
        kinds = {e["kind"] for e in rows}
        picks = [e["text"] for e in rows if not e["playerId"] and e.get("text")]
        out.append({"at": at, "status": "VETOED" if kinds == {"VETO"} else "PROCESSED" if kinds == {"TRADE"} else "MIXED", "picks": picks,
                    "players": [e["playerId"] for e in rows if e["playerId"]],
                    "moves": [{"playerId": e["playerId"], "to": e["teamId"]} for e in rows if e["kind"] == "TRADE" and e["playerId"]],
                    "complete": all(e["kind"] == "TRADE" and e["playerId"] for e in rows)})
    return out


def pacific(at) -> str:
    """'27 Nov 04:21 PT' for reports."""
    t = _utc(at).replace(tzinfo=datetime.timezone.utc).astimezone(PACIFIC)
    return "%d %s %s PT" % (t.day, t.strftime("%b"), t.strftime("%H:%M"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).strftime(FMT))
    a = ap.parse_args(argv)
    for e in fetch_events(yr.load_config(), yr.HttpFetcher(), a.since):
        print(e["at"], e["kind"], "team", e["teamId"], "player", e.get("playerId") or e.get("text"), e.get("via", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
