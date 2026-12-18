"""Yahoo transaction log reader (scripts/yahoo_transactions.py). No network: rows are cut from the real public page (2026-11-29), links and classes
kept, decoration removed."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import yahoo_rosters as yr  # noqa: E402
import yahoo_transactions as yt  # noqa: E402

BASE = "https://basketball.fantasysports.yahoo.com/nba/85092"


def player(pid, name="Someone"):
    return f'<a href="https://sports.yahoo.com/nba/players/{pid}" target="sports">{name}</a> <span class="F-position Fz-xxs">LAL - SF</span>'


def who(team, at):
    return (f'<td class="Ta-end"><div class="Grid-h-top Nowrap Fz-xxs"><span class="Grid-u"><a class="Tst-team-name" href="{BASE}/{team}">Team {team}</a> '
            f'<span class="Block F-timestamp Fz-xxs Nowrap">{at}</span> </span> <a class="Grid-u" href="/nba/85092/{team}"><img src="x"></a></div></td>')


def moves(team, at, *blocks):
    """An add / drop row: blocks are (playerId, label)."""
    inner = "".join(f'<div class="Pbot-xs">{player(p)} <h6 class="F-shade Fz-xxs">{label}</h6></div>' for p, label in blocks)
    return f'<tr><td class="Ta-c"><span title="Added Player">+</span></td><td class="Fill-x" colspan="2">{inner}</td>{who(team, at)}</tr>'


def trade(at, sides, word="Traded to"):
    """A trade: sides are (receiving team, [players or free text]); Yahoo writes one row a side."""
    out = ""
    for i, (team, items) in enumerate(sides):
        icon = '<td rowspan=2 class="Pstart-xl"><span class="F-icon">x</span></td>' if i == 0 else ""
        cell = "".join(f"<p>{player(x) if x.isdigit() else x}</p>" for x in items)
        out += f'<tr>{icon}<td class="No-pstart">{cell}</td> <td class="Fz-xxs">{word}</td> {who(team, at)}</tr>'
    return out


def page(*rows):
    return '<html><body><table class="Table Table-mid No-bdr Tst-transaction-table"><tbody>' + "".join(rows) + "</tbody></table></body></html>"


# Jordan Poole, 25-27 November: dropped by Đạt (11), claimed from waivers by DonTrick (6)
POOLE_ADD = moves(6, "Nov 27, 4:21 am", ("6216", "Waiver"), ("10445", " To Waivers"))
POOLE_DROP = moves(11, "Nov 25, 1:01 pm", ("5747", "Free Agent "), ("6216", " To Waivers"))
VETO = trade("Nov 27, 11:26 pm", [(3, ["10278"]), (1, ["6595"])], "Vetoed Trade to")
SINCE = "2026-11-25T14:19:44Z"


def kinds(events):
    return [(e["kind"], e["playerId"], e["teamId"]) for e in events]


class Pages:
    def __init__(self, *bodies, status=200):
        self.bodies, self.status, self.urls = bodies, status, []

    def get(self, url):
        self.urls.append(url)
        n = int(url.rsplit("=", 1)[1]) // yt.PAGE
        return self.status, url, self.bodies[n] if n < len(self.bodies) else page('<tr><td>No recent transactions</td></tr>')


class TestParse(unittest.TestCase):
    def test_adds_drops_and_waiver_claims(self):
        got = yt.parse_page(page(POOLE_ADD, moves(7, "Nov 28, 4:10 pm", ("10121", "Free Agent ")), moves(14, "Nov 28, 12:31 pm", ("6709", " To Waivers")),
                                 moves(15, "Nov 25, 10:38 am", ("10622", "Free Agent"), ("6267", "To Free Agent"))))
        self.assertEqual(kinds(got), [("ADD", "6216", 6), ("DROP", "10445", 6), ("ADD", "10121", 7), ("DROP", "6709", 14), ("ADD", "10622", 15), ("DROP", "6267", 15)])
        self.assertEqual(got[0]["via"], "Waiver")

    def test_times_are_us_pacific_with_the_season_year(self):
        got = yt.parse_page(page(moves(1, "Nov 27, 11:26 pm", ("1", "Free Agent")), moves(1, "Oct 31, 4:23 am", ("2", "Free Agent")),
                                 moves(1, "Jan 2, 12:05 am", ("3", "Free Agent"))))
        self.assertEqual([e["at"] for e in got], ["2026-11-28T07:26:00Z", "2026-10-31T11:23:00Z", "2027-01-02T08:05:00Z"])
        self.assertEqual(yt.pacific("2026-11-28T07:26:00Z"), "27 Nov 23:26 PT")

    def test_vetoed_and_processed_trades_with_several_players_and_picks(self):
        got = yt.parse_page(page(VETO, trade("Oct 31, 4:23 am", [(2, ["10285", "6038"]), (1, ["5836", "2027 Round 1 pick"])])))
        self.assertEqual(kinds(got), [("VETO", "10278", 3), ("VETO", "6595", 1), ("TRADE", "10285", 2), ("TRADE", "6038", 2), ("TRADE", "5836", 1), ("TRADE", None, 1)])
        self.assertEqual(got[-1]["text"], "2027 Round 1 pick")

    def test_an_unknown_row_keeps_its_players_and_anything_unreadable_raises(self):
        odd = f'<tr><td>{player("77")}</td><td>Moved by the commissioner</td>{who(4, "Nov 26, 1:00 pm")}</tr>'
        self.assertEqual(kinds(yt.parse_page(page(odd))), [("OTHER", "77", 4)])
        for bad in ("<html>no table</html>", page("<tr><td>hello</td></tr>"), page(moves(6, "yesterday", ("1", "Free Agent"))),
                    page(f'<tr><td>commissioner note</td>{who(4, "Nov 26, 1:00 pm")}</tr>')):
            with self.assertRaises(yt.TransactionsError):
                yt.parse_page(bad)
        self.assertEqual(yt.parse_page(page("<tr><td>No recent transactions</td></tr>")), [])


class TestFetch(unittest.TestCase):
    cfg = yr.load_config()

    def test_pages_back_to_the_asked_time_oldest_first_without_duplicates(self):
        old = moves(2, "Nov 20, 1:00 pm", ("9", "Free Agent"))
        f = Pages(page(POOLE_ADD), page(POOLE_ADD, POOLE_DROP), page(old), page(moves(2, "Nov 1, 1:00 pm", ("8", "Free Agent"))))
        got = yt.fetch_events(self.cfg, f, SINCE, delay=0)
        self.assertEqual(kinds(got), [("DROP", "6216", 11), ("ADD", "5747", 11), ("DROP", "10445", 6), ("ADD", "6216", 6)])
        self.assertEqual(len(f.urls), 3)                                                    # stops at the first page that reaches back far enough
        self.assertEqual(f.urls[0], "https://basketball.fantasysports.yahoo.com/nba/85092/transactions?transactionsfilter=all&count=0")

    def test_the_end_of_the_log_stops_it_and_failures_raise(self):
        self.assertEqual(len(yt.fetch_events(self.cfg, Pages(page(POOLE_DROP)), SINCE, delay=0)), 2)
        bad = Pages(page(), status=503)
        with self.assertRaises(yt.TransactionsError):
            yt.fetch_events(self.cfg, bad, SINCE, delay=0)
        self.assertEqual(len(bad.urls), yt.ATTEMPTS)

    def test_a_log_that_never_reaches_back_raises(self):
        pages = [page(moves(1, "Nov 28, 1:%02d pm" % i, (str(100 + i), "Free Agent"))) for i in range(yt.MAX_PAGES + 1)]
        with self.assertRaises(yt.TransactionsError):
            yt.fetch_events(self.cfg, Pages(*pages), SINCE, delay=0)


class TestExplain(unittest.TestCase):
    def events(self, *rows):
        return list(reversed(yt.parse_page(page(*rows))))      # the page is newest first

    def test_dropped_then_claimed_is_explained(self):
        got = yt.explain_move(self.events(POOLE_ADD, POOLE_DROP), "6216", 11, 6, SINCE, "2026-11-29T00:00:00Z")
        self.assertEqual(kinds(got), [("DROP", "6216", 11), ("ADD", "6216", 6)])

    def test_passed_through_a_third_team(self):
        rows = [moves(2, "Nov 27, 1:00 pm", ("5", "Free Agent")), moves(3, "Nov 26, 1:00 pm", ("5", "To Waivers")),
                moves(3, "Nov 25, 2:00 pm", ("5", "Free Agent")), moves(1, "Nov 25, 1:00 pm", ("5", "To Waivers"))]
        self.assertEqual(len(yt.explain_move(self.events(*rows), "5", 1, 2, SINCE)), 4)

    def test_not_explained(self):
        ev = self.events(POOLE_ADD, POOLE_DROP)
        self.assertIsNone(yt.explain_move(ev, "6216", 6, 11, SINCE))                                    # wrong direction
        self.assertIsNone(yt.explain_move(ev, "6216", 11, 3, SINCE))                                    # Yahoo shows him on another team than the log
        self.assertIsNone(yt.explain_move(ev[-2:], "6216", 11, 6, SINCE))                               # no drop in the log
        self.assertIsNone(yt.explain_move(ev, "6216", 11, 6, "2026-11-28T00:00:00Z"))                   # the drop is older than our rosters
        self.assertIsNone(yt.explain_move(ev, "6216", 11, 6, SINCE, "2026-11-26T00:00:00Z"))            # the pickup came after the capture
        swapped = trade("Nov 26, 1:00 pm", [(6, ["6216"]), (11, ["1"])])
        self.assertIsNone(yt.explain_move(self.events(swapped, POOLE_DROP), "6216", 11, 6, SINCE))      # a trade is never a pickup
        self.assertIsNone(yt.explain_move(self.events(swapped), "6216", 11, 6, SINCE))

    def test_a_vetoed_trade_moves_nobody(self):
        veto = trade("Nov 26, 1:00 pm", [(3, ["6216"]), (11, ["1"])], "Vetoed Trade to")
        self.assertIsNotNone(yt.explain_move(self.events(POOLE_ADD, veto, POOLE_DROP), "6216", 11, 6, SINCE))


class TestTrades(unittest.TestCase):
    def test_processed_vetoed_and_pick_trades_are_told_apart(self):
        html = page(trade("Dec 4, 4:21 am", [(15, ["6568"]), (1, ["6595", "2027 Round 1 Pick"])]),
                    trade("Nov 27, 11:26 pm", [(15, ["10278"]), (1, ["6595"])], "Vetoed Trade to"))
        ev = yt.parse_page(html)
        got = yt.trades(ev, "2026-11-20T00:00:00Z")
        self.assertEqual([t["status"] for t in got], ["VETOED", "PROCESSED"])                       # oldest first
        self.assertEqual(sorted(got[0]["players"]), ["10278", "6595"])
        self.assertEqual(got[1]["picks"], ["2027 Round 1 Pick"])
        self.assertFalse(got[1]["complete"])                                                         # a pick makes it a human's to reconcile
        self.assertEqual(sorted(m["playerId"] for m in got[1]["moves"]), ["6568", "6595"])
        self.assertEqual(yt.trades(ev, "2026-12-01T00:00:00Z")[0]["status"], "PROCESSED")           # the veto is older than the window


if __name__ == "__main__":
    unittest.main()
