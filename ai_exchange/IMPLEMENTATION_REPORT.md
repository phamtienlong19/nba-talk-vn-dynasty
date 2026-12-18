# A processed trade no longer freezes rosters

An unlogged trade Yahoo had processed froze every roster import for 14 days (issue #284). The engine now reads the trade from Yahoo's log.

- `scripts/yahoo_transactions.py`: `trades()` groups processed "Traded to" rows by time (complete = players only, no veto).
- `scripts/update_yahoo_rosters.py`: `find_trades` accepts a two-team player-for-player swap that explains every team change of its players;
  `record_trades` writes it to `season_transactions.json` as COMPLETED (or completes a matching PROPOSED/AGREED entry) in the same PR.
  Picks, three teams, a veto, a player who moved again, or a one-sided row stay CONFLICT.
- Auto-merge: such PRs merge like other READY roster PRs, and the size limit is 40 changes per day since the last snapshot (owner decision,
  2026-12-18, in CLAUDE.md and docs/YAHOO_ROSTER_WORKFLOW.md). The workflow may now also write `season_transactions.json`.

Checked: full `scripts/run_tests.py` (1028, 2 skipped) and `./validate.sh`. Not checked against live Yahoo: no processed trade is pending now.
