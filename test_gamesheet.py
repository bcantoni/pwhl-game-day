import unittest
from datetime import date

import gamesheet as gs


def game(game_id, day, home="13", away="1", final="0", **extra):
    return {"id": game_id, "date_played": day, "home_team": home, "visiting_team": away,
            "final": final, **extra}


def injury_card(player_id, name, status="LTIR", outlook="On LTIR from December 17, 2026. More."):
    return (f'<div class="inj-card" style="x"><img src="{player_id}.jpg"/><div>{status}</div>'
            f'<a href="/pwhl/player/{player_id}/slug"><span>{name}</span></a><span>D</span>'
            '<a href="/pwhl/sanjose"><span>San Jose Sea Lions</span><span>SJ</span></a>'
            f"<span>Upper body</span><div><span>\N{CLOCK FACE ONE OCLOCK}</span>{outlook}</div></div>")


class Streaks(unittest.TestCase):
    def test_counts_back_from_the_newest_game(self):
        streaks = gs.compute_streaks([{"a": (1, 0)}, {"a": (0, 2)}, {"a": (0, 0)}, {"a": (3, 0)}])
        self.assertEqual(streaks["points"], [{"id": "a", "games": 2, "goals": 1, "assists": 2}])
        self.assertEqual(streaks["goals"], [])
        self.assertEqual(streaks["assists"], [])

    def test_missed_game_does_not_break_a_streak(self):
        streaks = gs.compute_streaks([{"a": (1, 0)}, {"b": (0, 0)}, {"a": (1, 0)}])
        self.assertEqual([(s["id"], s["games"]) for s in streaks["goals"]], [("a", 2)])

    def test_one_game_is_not_a_streak(self):
        self.assertEqual(gs.compute_streaks([{"a": (1, 1)}])["points"], [])

    def test_no_games_yet(self):
        self.assertEqual(gs.compute_streaks([]), {"goals": [], "assists": [], "points": []})


class Injuries(unittest.TestCase):
    def test_reads_cards(self):
        page = "<html>" + injury_card(99, "Mariah Keopple") + injury_card(30, "Kristin O&#x27;Neill", "DTD")
        first, second = gs.parse_injuries(page)
        self.assertEqual(first, {"id": "99", "name": "Mariah Keopple", "position": "D",
                                 "team": "San Jose Sea Lions", "status": "LTIR",
                                 "injury": "Upper body", "outlook": "On LTIR from December 17, 2026"})
        self.assertEqual((second["name"], second["status"]), ("Kristin O'Neill", "DTD"))

    def test_changed_layout_gives_nothing(self):
        self.assertEqual(gs.parse_injuries("<div class='new-card'>Mariah Keopple</div>"), [])
        self.assertEqual(gs.parse_injuries('<div class="inj-card">Mariah Keopple</div>'), [])

    def test_injured_players_leave_the_active_list_unless_dressed(self):
        players = [{"id": "1"}, {"id": "2"}, {"id": "3"}]
        injuries = [{"id": "2"}, {"id": "3"}]
        active, injured = gs.split_roster(players, injuries, None)
        self.assertEqual(([p["id"] for p in active], len(injured)), (["1"], 2))
        active, injured = gs.split_roster(players, injuries, {"1", "3"})
        self.assertEqual([p["id"] for p in active], ["1", "3"])
        self.assertEqual([i["id"] for i in injured], ["2"])


class Results(unittest.TestCase):
    def test_finished_games_list_the_named_team_first(self):
        shootout = game("382", "2026-12-15", home="5", away="13", final="1", game_status="Final SO",
                        home_goal_count="3", visiting_goal_count="2")
        self.assertEqual(gs.format_result(shootout, "13"), "L 2-3 SO")
        self.assertEqual(gs.format_result(shootout, "5"), "W 3-2 SO")
        self.assertEqual(gs.format_result({**shootout, "game_status": "Final"}, "5"), "W 3-2")

    def test_upcoming_games_show_the_start_time(self):
        upcoming = game("406", "2027-01-03", GameDateISO8601="2027-01-03T14:00:00-05:00")
        self.assertEqual(gs.format_result(upcoming, "13"), "11:00 AM")


class Lineup(unittest.TestCase):
    def side(self, skaters, goalies):
        return {"skaters": [{"info": {"id": i}} for i in range(skaters)],
                "goalies": [{"info": {"id": 100 + i}} for i in range(goalies)]}

    def test_only_complete_lineups_count(self):
        self.assertIsNone(gs.lineup_ids(self.side(0, 0)))
        self.assertIsNone(gs.lineup_ids(self.side(3, 1)))
        self.assertIsNone(gs.lineup_ids(self.side(18, 0)))
        self.assertEqual(len(gs.lineup_ids(self.side(18, 2))), 20)


class PickGame(unittest.TestCase):
    games = [game("1", "2026-12-27", final="1"), game("2", "2026-12-30", home="5", away="6"),
             game("3", "2026-12-30"), game("4", "2027-01-03", home="2", away="13")]

    def pick(self, **kwargs):
        found = gs.pick_game(self.games, **kwargs)
        return found and found["id"]

    def test_next_game(self):
        self.assertEqual(self.pick(today=date(2026, 12, 28)), "3")
        self.assertEqual(self.pick(today=date(2026, 12, 30)), "3")
        self.assertEqual(self.pick(today=date(2026, 12, 31)), "4")
        self.assertIsNone(self.pick(today=date(2027, 1, 4)))

    def test_by_date_includes_finished_games(self):
        self.assertEqual(self.pick(on_date=date(2026, 12, 27)), "1")
        self.assertIsNone(self.pick(on_date=date(2026, 12, 28)))

    def test_game_numbers(self):
        self.assertEqual(gs.game_numbers(self.games, self.games[2], "13"), (2, 2))
        self.assertEqual(gs.game_numbers(self.games, self.games[3], "13"), (3, 1))


class Formatting(unittest.TestCase):
    def test_start_time_is_pacific(self):
        self.assertEqual(gs.start_time({"GameDateISO8601": "2026-12-30T22:00:00-05:00"}), "7:00 PM")
        self.assertEqual(gs.start_time({"GameDateISO8601": "2027-01-03T14:00:00-05:00"}), "11:00 AM")
        self.assertEqual(gs.start_time({"GameDateISO8601": "2027-04-17T00:00:00-04:00",
                                        "time_tbd": "1"}), "TBD")

    def test_heights(self):
        for text in ("5'6\"", "5\u20196\u201d", "5'6''"):
            self.assertEqual(gs.height_inches(text), 66)
        self.assertIsNone(gs.height_inches(""))
        self.assertEqual(gs.format_height(73), "6' 1\"")

    def test_birthplaces(self):
        for args, expected in [
            (("Menomonie, WI", "Wisconsin", "United States"), "Menomonie, WI, USA"),
            (("Zlin, Czechia", "", "Czechia"), "Zlin, CZE"),
            (("Freising", "", "Germany"), "Freising, GER"),
            (("Toronto", "ON", "Canada"), "Toronto, ON, CAN"),
        ]:
            self.assertEqual(gs.format_birthplace(*args), expected)

    def test_record_order(self):
        row = {"regulation_wins": "2", "non_reg_wins": "0", "non_reg_losses": "2", "reg_losses": "3"}
        self.assertEqual(gs.format_record(row), "2 - 0 - 2 - 3")

    def test_save_percentage(self):
        self.assertEqual(gs.format_save_pct("0.919"), ".919")
        self.assertEqual(gs.format_save_pct("1.000"), "1.000")

    def test_goalie_overtime_losses_include_shootouts(self):
        stats = {"1": {"games_played": "5", "wins": "1", "losses": "2", "ot_losses": "1",
                       "shootout_losses": "2", "goals_against_average": "2.15",
                       "save_percentage": "0.919"}}
        row = gs.goalie_row({"id": "1", "number": "88", "name": "T"}, stats)
        self.assertEqual(row[5], 3)

    def test_player_without_stats_gets_zeros(self):
        player = {"id": "9", "number": "46", "position": "D", "name": "E"}
        self.assertEqual(gs.skater_row(player, {})[3:], ["0"] * 6)

    def test_bar_text_contrast(self):
        self.assertEqual(gs.text_color("#0A233E"), "#FFFFFF")
        self.assertEqual(gs.text_color("#F8C114"), "#000000")


if __name__ == "__main__":
    unittest.main()
