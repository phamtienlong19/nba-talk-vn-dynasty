# Plan H, PR C: pending trades entered through a short form

- `.github/ISSUE_TEMPLATE/pending-trade.yml`: one textarea, lines like `Walter -> Bz`.
- `.github/workflows/log-pending-trade.yml`: runs only for the repository owner's labelled issue; the text reaches the script through an
  env var only. Writes the entry, validates, checks only the ledger changed, opens a PR and merges it through `scripts/bot_pr.sh`, comments the
  rule check on the issue and closes it.
- `scripts/log_trade.py`: parse lines, resolve players (current rosters, accents/case ignored, unique substring) and teams, refuse ambiguity,
  duplicates and wrong direction (nothing written, comment says why), run `trade_checker.check_proposal`, write an `AGREED` entry. A blocked
  trade is still logged: the commissioner decides. Comment is facts only, no "$", no advice.
- The roster update (#328/#329) later completes (COMPLETED) or voids (VOID) the same entry.
- Docs: `docs/YAHOO_ROSTER_WORKFLOW.md`. Tests: `tests/test_log_trade.py`.

Checked: full `scripts/run_tests.py` (1039, 2 skipped), `./validate.sh`. NOT run for real: the workflow itself (needs a live issue and `ROSTER_PR_TOKEN`).
