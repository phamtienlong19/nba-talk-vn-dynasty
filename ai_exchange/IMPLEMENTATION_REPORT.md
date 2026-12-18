# Plan H, PR B: vetoes and pick trades in the roster update

- `scripts/yahoo_transactions.py`: `trades()` now reports `status` (PROCESSED / VETOED / MIXED), `players` and `picks` (text of any non-player asset).
- `scripts/update_yahoo_rosters.py`: while a logged PROPOSED / AGREED trade is open the log is read (back to its `recordedAt`); a veto for exactly
  its players sets it `VOID` (`find_vetoes`, `record_vetoes`), recorded with the next roster PR (a veto alone moves no roster).
  A swap that also names a pick is recorded for its players; the pick text goes into the ledger note and the report, no pick ownership invented.
- Tests: veto voids an AGREED entry; swap with a pick; one-sided row still CONFLICT; `trades()` statuses; "log not read" test now needs no open trade.

Checked: full `scripts/run_tests.py` and `./validate.sh`. Not run against live Yahoo (nothing open or pending now).
