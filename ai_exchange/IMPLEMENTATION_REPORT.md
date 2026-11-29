# Stop the recurring red runs

- **Update Player Stats** (red since 2026-11-25): 22 October was refused forever because 5 of 34 lines differed by one rebound or assist
  (Yahoo corrections). The same-day check (`scripts/player_log.py:agreement`) now compares opponent, FG and FT; another day's games still
  fail it. On a scratch copy of the live log, 22 October passes (34 of 34) and no day is left to fetch.
- **Export tests** (metadata run 2026-11-26, nightly 2026-11-27): snapshots download web fonts at test time, and the page's virtual clock
  outran real image work under load. `tests/test_export.py` drops the font link and uses much larger virtual limits. Under 15 parallel runs:
  5 failures before, 0 after (255 test runs).
- Nightly, metadata and standings gates use `scripts/run_tests.py`, which runs a failed browser-test class once more before counting it.

Checked: `./validate.sh`, full suite (1009 run, 2 skipped). The changed workflows have not run on GitHub yet.
Not changed: GitHub's own runner errors on 2026-11-25 and 2026-11-29.
