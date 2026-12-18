# Record the 4 Dec Hyland / Bassey trade (rosters stuck since 4 Dec, issue #284)

Yahoo processed Bones Hyland (LC to Bz) and Charles Bassey (Bz to LC) on 4 Dec 04:21 US Pacific. It was never logged here, so every
roster import since saw Hyland on a different team with no recorded explanation: a CONFLICT that froze rosters at `RS-2026-12-04-a7f7afe8`.

- `data/2026-27/season_transactions.json`: `PROP-2026-007`, `COMPLETED`, evidence = Yahoo's public trade log (read-only, 2026-12-18),
  direction checked against the pre-trade snapshot. Applied on top of the snapshot until a Yahoo snapshot reflects it.
- `scripts/yahoo_rosters.reconcile`: a `VOID` trade is no longer reported as "recorded but not completed" (it is over, not pending).
- Tests: data-driven counts updated for the extra completed trade; the cooldown-pill test now opens the team that acquired the newest
  player (the default two teams no longer include him); new test for the VOID note.

Checked: dry run against live Yahoo in a scratch worktree is READY (16 adds, 20 drops, 14 pickups explained by the transaction log,
0 team changes), `./validate.sh` OK there. After merge, dispatch the roster workflow: the catch-up exceeds 40 changes, so its PR waits for
the owner. Nothing from the dry run is committed. Not built here: the pending-trade form and automatic outcome detection (Plan G PR 3).
