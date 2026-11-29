# Review Packet

Generated: 2026-11-29T15:49:59Z

## Task
Active Task

## Status
READY_FOR_REVIEW

## Git
Branch: fix/red-runs
Commit: 311b915
Base: main
Working tree: dirty

## GitHub
Repository: https://github.com/phamtienlong19/nba-talk-vn-dynasty
GitHub CLI: available
PR: none
CI: no runs found for this branch

## Deployment
Public URL: https://phamtienlong19.github.io/nba-talk-vn-dynasty/
HTTP: OK
Fingerprint: FRESH

## Changes
```
 ai_exchange/IMPLEMENTATION_REPORT.md               |  11 +-
 ai_exchange/REVIEW_PACKET.md                       |  10 +-
 data/2026-27/standings/index.json                  |  38 ++-
 .../snapshots/ST-20261125T090200Z-e8ea16ed.json    | 271 +++++++++++++++++++++
 .../snapshots/ST-20261126T090200Z-2ef81fc5.json    | 271 +++++++++++++++++++++
 .../snapshots/ST-20261127T090200Z-4d13e520.json    | 271 +++++++++++++++++++++
 .../snapshots/ST-20261128T090100Z-d3849ff0.json    | 271 +++++++++++++++++++++
 data/yahoo/player_registry.json                    |  63 ++---
 data/yahoo/player_status.json                      |  74 +++---
 index.html                                         |   4 +-
 tests/test_scenario_rendering.py                   |   1 +
 11 files changed, 1215 insertions(+), 70 deletions(-)
```

## Validation
- site validation: PASS
- tests: PASS (full run, 1009 ran, 2 skipped, at 311b915 with uncommitted changes)
- Yahoo refresh: last local snapshot: draft_analysis_2026-10-05T032730Z.json
- live HTTP: OK

## Canonical State
Roster baseline: 16 franchises, 232 assignments
Cap snapshot: 131-178
Yahoo source timestamp: 2026-10-05T03:27:30Z

## Files Changed
- ai_exchange/IMPLEMENTATION_REPORT.md
- ai_exchange/REVIEW_PACKET.md
- data/2026-27/standings/index.json
- data/2026-27/standings/snapshots/ST-20261125T090200Z-e8ea16ed.json
- data/2026-27/standings/snapshots/ST-20261126T090200Z-2ef81fc5.json
- data/2026-27/standings/snapshots/ST-20261127T090200Z-4d13e520.json
- data/2026-27/standings/snapshots/ST-20261128T090100Z-d3849ff0.json
- data/yahoo/player_registry.json
- data/yahoo/player_status.json
- index.html
- tests/test_scenario_rendering.py

## Issues
- New manual workflow `Update Yahoo Rosters` (`.github/workflows/update-yahoo-rosters.yml`), authorised by the owner on 2026-10-20 (this replaces the earlier "no Yahoo credentials in Actions" rule for this one workflow). Setup, run and failure guide: `docs/YAHOO_ROSTER_WORKFLOW.md`.
- It has NOT been run on GitHub yet (it needs the `YAHOO_STORAGE_STATE` secret and two repo settings). Logic is tested locally; see the PR for exactly what was and was not exercised.
- Lineup-slot moves (bench <-> active) are treated as "no material change": 102 players moved on 2026-10-20 alone, they affect nothing, and a PR per lineup change would be noise. IL moves and status changes are material.
- Live cross-check on 2026-10-20: no metadata drift, no ineligible slots, IL labels intact, payroll matches. Flags for the commissioner: Porziņģis (BN), Strus (Util) and Harris (PF) are listed Out but not on IL; DHA is short at PG; HCMC, TT and Thịnh have 6 single-position players.

## Decisions Required

- Set the secret and repo settings (docs/YAHOO_ROSTER_WORKFLOW.md), then run the workflow once from main.

## Suggested Next Step
Open/update the PR from `fix/red-runs` if not already done, then request human/ChatGPT review of this packet.
