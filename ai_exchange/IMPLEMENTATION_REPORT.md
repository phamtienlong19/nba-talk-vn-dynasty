# Unblock the roster update (issue #252)

Official rosters stopped at `RS-2026-11-25-4753be37`: any player on a different team than the last snapshot was a CONFLICT, and four such
changes were drops followed by pickups. One open conflict froze the baseline, so later moves piled up.

- `scripts/yahoo_transactions.py` (new): reads Yahoo's public transaction log (adds, drops, waiver claims, processed and vetoed trades).
- `scripts/update_yahoo_rosters.py`: a team change the log shows as drop-then-pickup is a pickup (reported with times, auto-merge eligible,
  counted in the 40-change limit). A trade, a gap or an unreadable log stays a CONFLICT.
- `PROP-2026-006` (Walter / Bassey) is `VOID`: Yahoo shows it vetoed, 27 Nov 23:26 US Pacific.
- The roster issue now gets a comment when the list of things to decide changes.
- Owner decision (2026-11-29) recorded in `CLAUDE.md` and `docs/YAHOO_ROSTER_WORKFLOW.md`.

Checked: dry run against live Yahoo (2026-11-29 15:29Z) is READY with four pickups (Brook Lopez, Gordon, Poole, Hauser), 54 changes, so the
catch-up PR waits for the owner. On that caught-up data: `./validate.sh` and the full suite (1022 run, 2 skipped). Nothing from the dry run
is committed.
