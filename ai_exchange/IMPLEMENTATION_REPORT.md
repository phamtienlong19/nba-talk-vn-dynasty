# Roster refresh failed READY->red: tests pinned to the ledger (2026-12-22)

The roster update recorded a processed Maxfixe / DonTrick trade (20 Dec) as designed, but the run's own gate failed on tests that hard-coded
the list of completed trades (`test_league_state_data`, `test_season_ops`, `test_scenario_rendering`), so no PR opened for 1.5 days (issue #362).

- Those three assertions now read the completed trades from `season_transactions.json`.
- Report heading no longer says the owner merges the PR (it merges itself).

Checked: dry run on live Yahoo in a scratch worktree is READY (the trade recorded, 11 IL moves); `./validate.sh` and the full suite on that caught-up
data pass after this fix (1 failing group before it, now 0). Targeted tests + validate on this branch.
