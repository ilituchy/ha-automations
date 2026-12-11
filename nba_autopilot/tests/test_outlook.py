"""``solve.outlook``: where the matchup is heading, and what a drop costs.

The module exists because of one live decision. On 2026-12-11 the
IR-activation planner offered to drop Walker Kessler -- 36.0 a game, 95%
owned -- to seat Luka Doncic. Both players' NBA teams had finished the week,
so both scored +0.0 over the remaining days, and the planner read "+0.0
surplus" as "costs nothing". It was a permanent loss for a gain of exactly
nothing, and the arithmetic could not say so.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "rootfs",
        "app",
    ),
)

from solve.outlook import (  # noqa: E402
    CLOSE_FRACTION,
    MatchupOutlook,
    Side,
    project_remaining,
    release_value,
)


def side(pid, value, p_play=1.0, days=()):
    return Side(player_id=pid, name="P%d" % pid, value=value,
                p_play=p_play, days=tuple(days))


class TestProjectRemaining(unittest.TestCase):
    def test_the_daily_slot_cap_is_what_makes_it_not_a_sum(self):
        """Three men, two of whom play on the same night, one slot."""
        players = [side(1, 40.0, days=(1,)), side(2, 30.0, days=(1,)),
                   side(3, 20.0, days=(2,))]
        # Day 1 seats only the 40; day 2 seats the 20.
        self.assertAlmostEqual(
            60.0, project_remaining(players, horizon=[1, 2], starting_slots=1))
        # With room for both, day 1 is worth 70.
        self.assertAlmostEqual(
            90.0, project_remaining(players, horizon=[1, 2], starting_slots=2))

    def test_p_play_scales_rather_than_gates(self):
        players = [side(1, 40.0, p_play=0.5, days=(1,))]
        self.assertAlmostEqual(
            20.0, project_remaining(players, horizon=[1], starting_slots=5))

    def test_a_day_nobody_plays_contributes_nothing(self):
        players = [side(1, 40.0, days=(1,))]
        self.assertAlmostEqual(
            40.0, project_remaining(players, horizon=[1, 2, 3],
                                    starting_slots=5))

    def test_no_slots_means_no_points(self):
        players = [side(1, 40.0, days=(1,))]
        self.assertEqual(
            0.0, project_remaining(players, horizon=[1], starting_slots=0))

    def test_an_empty_horizon_is_zero_not_an_error(self):
        self.assertEqual(
            0.0, project_remaining([side(1, 40.0, days=(1,))],
                                   horizon=[], starting_slots=5))


class TestReleaseValue(unittest.TestCase):
    """What a player is worth to *keep*, which does not expire on Friday."""

    def test_quality_leads_and_availability_scales_it(self):
        self.assertAlmostEqual(36.0, release_value(40.0, 0.9, games_left=2))
        # Not ordered ahead of quality, which was the old key's other half: a
        # 0.90 settled the question before per-game was consulted.
        self.assertGreater(release_value(40.0, 0.90, games_left=2),
                           release_value(20.0, 0.99, games_left=2))

    def test_with_no_games_left_p_play_is_vacuous_not_zero(self):
        """The Luka case. ESPN reports p_play 0.00 when the week is over for
        his team, and multiplying by it gives away the best player in the
        league for nothing."""
        self.assertAlmostEqual(63.6, release_value(63.6, 0.0, games_left=0))

    def test_the_kessler_case_outranks_a_scrub_with_a_game_left(self):
        kessler = release_value(36.0, 0.94, games_left=0)
        scrub = release_value(26.0, 0.90, games_left=1)
        self.assertGreater(kessler, scrub)

    def test_without_a_games_count_it_still_scales(self):
        self.assertAlmostEqual(18.0, release_value(20.0, 0.9))

    def test_negatives_do_not_invert_the_order(self):
        self.assertEqual(0.0, release_value(-5.0, 0.9, games_left=1))
        self.assertEqual(0.0, release_value(10.0, -1.0, games_left=1))


class TestMatchupOutlook(unittest.TestCase):
    """The live 2026-12-11 numbers, which is what these were read off."""

    def live(self):
        return MatchupOutlook(
            my_points=547.0, opp_points=446.0,
            my_remaining=427.7, opp_remaining=408.1,
            opp_name="I Will Lose One Day",
        )

    def test_the_projected_final_uses_both_rosters(self):
        o = self.live()
        self.assertAlmostEqual(974.7, o.my_final, places=1)
        self.assertAlmostEqual(854.1, o.opp_final, places=1)
        self.assertAlmostEqual(120.6, o.margin, places=1)

    def test_a_drop_the_lead_absorbs_survives(self):
        self.assertTrue(self.live().survives(28.2))

    def test_a_drop_bigger_than_the_lead_does_not(self):
        self.assertFalse(self.live().survives(200.0))

    def test_survives_is_strict_at_exactly_zero(self):
        o = MatchupOutlook(my_points=10.0, opp_points=0.0,
                           my_remaining=0.0, opp_remaining=0.0)
        self.assertFalse(o.survives(10.0))
        self.assertTrue(o.survives(9.0))

    def test_being_ahead_on_the_scoreboard_is_not_being_ahead(self):
        """Up 101 now, but they have the better rest-of-week."""
        o = MatchupOutlook(my_points=547.0, opp_points=446.0,
                           my_remaining=100.0, opp_remaining=400.0)
        self.assertLess(o.margin, 0.0)
        self.assertFalse(o.survives(0.0))

    def test_close_is_measured_against_what_is_still_unscored(self):
        o = self.live()
        # 92 left of margin against 836 still to play is inside a quarter.
        self.assertTrue(o.is_close(28.2))
        tight = MatchupOutlook(my_points=100.0, opp_points=0.0,
                               my_remaining=5.0, opp_remaining=5.0)
        # 100 against 10 unscored is not close by any reading.
        self.assertFalse(tight.is_close(0.0))

    def test_a_negative_cost_cannot_manufacture_a_lead(self):
        o = self.live()
        self.assertAlmostEqual(o.margin, o.margin - max(-50.0, 0.0))
        self.assertTrue(o.survives(-50.0))

    def test_describe_names_both_totals_and_what_the_drop_costs(self):
        text = self.live().describe(28.2)
        self.assertIn("547-446", text)
        self.assertIn("I Will Lose One Day", text)
        self.assertIn("975-854", text)
        self.assertIn("close", text)

    def test_describe_without_a_cost_says_nothing_about_one(self):
        self.assertNotIn("Losing him", self.live().describe())

    def test_in_play_never_goes_negative(self):
        o = MatchupOutlook(my_points=0.0, opp_points=0.0,
                           my_remaining=-5.0, opp_remaining=-5.0)
        self.assertEqual(0.0, o.in_play)
        self.assertFalse(o.is_close(0.0))


if __name__ == "__main__":
    unittest.main()
