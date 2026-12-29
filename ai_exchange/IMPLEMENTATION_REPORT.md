# Trade Tank runs in fixed windows (2026-12-29)

- `config/trade_rules.json`: `yahoo.tankWindows` (Jan 25-31 and Feb 11-18, 2027, inclusive) replaces `tankCutoffDays`. Dropping the extra January week = removing its entry.
- `scripts/trade_checker.py` and the page port: next season's picks are blocked outside a window (the row names the next one) and go to commissioner review inside one.
- Trade Lab dates, My Team and the calendar file show both windows and the deadline.
- `_public` (`scripts/build_league_state.py`) now strips internal notes inside lists too.
