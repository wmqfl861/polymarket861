import unittest

from polymarket861.football11.openfootball import read_txt


class OpenFootballMatchSheetTests(unittest.TestCase):
    def test_matchsheet_score_and_future_fixture_share_the_reported_calendar(self):
        rows = read_txt(
            """= Example league
# Dates    Fri Jul 31 2026 - Sat Apr 10 2027
▪ 1st Phase - 1
Fri Jul 31
  20:00   Home United  1-2 (1-0)  Away City
                   (A Scorer 38'; Another Player 90')
          Other FC  0-0 (0-0)  Fourth Club
▪ 1st Phase - 21
Sat Jan 9
  15:00  Away City  v Home United
""",
            "sco",
            "2026-27",
        )
        self.assertEqual(
            [(r["date"], r["home"], r["away"], r["h90"], r["a90"]) for r in rows],
            [
                ("2026-07-31", "Home United", "Away City", 1, 2),
                ("2026-07-31", "Other FC", "Fourth Club", 0, 0),
                ("2027-01-09", "Away City", "Home United", None, None),
            ],
        )

    def test_headerless_rounds_cannot_borrow_a_playing_date(self):
        rows = read_txt(
            """▪ 1. Round
Fri Aug 7 2026
   20:45  Home United v Club 04 3-0
▪ 2. Round (date TBC)
   Home United v Fourth Club
▪ 3. Round
Sat Jan 9
   15:00  Away v Fourth 04
""",
            "bel1",
            "2026-27",
        )
        self.assertEqual(
            [(r["date"], r["away"], r["h90"], r["a90"]) for r in rows],
            [
                ("2026-08-07", "Club 04", 3, 0),
                (None, "Fourth Club", None, None),
                ("2027-01-09", "Fourth 04", None, None),
            ],
        )

    def test_headerless_year_requires_an_explicit_anchor(self):
        rows = read_txt(
            "Sat Jan 9\nHome United 1-0 (0-0) Away City",
            "sco",
            "2026-27",
        )
        self.assertIsNone(rows[0]["date"])

    def test_special_results_cannot_be_counted_as_regulation(self):
        rows = read_txt(
            """Fri Jul 31 2026
  20:00  Home 2-1 a.e.t. (1-1) Away
  20:00  Home 2-1 pen. Away
  20:00  Home 3-0 awarded Away
  20:00  Home 1-0 abandoned Away
  20:00  Home v Away   3-2 pen. 1-1 a.e.t. (1-1, 0-0)
""",
            "sco",
            "2026-27",
        )
        self.assertEqual([(r["h90"], r["a90"], r["decided_by"]) for r in rows], [(1, 1, "pen")])
