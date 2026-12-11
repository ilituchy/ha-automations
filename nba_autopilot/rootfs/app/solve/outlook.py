"""Where the matchup is heading, for both sides.

``solve/addrop.py``'s module docstring used to say this could not be done:

    ESPN publishes no projected total for basketball, so we know the score
    *so far* and nothing about where it is heading -- we have our own roster
    to project but not the opponent's. That rules out any "this one is
    already decided" test, which would need exactly the number we do not
    have.

The first clause is true and the second is not. ESPN publishes no projection,
but ``EspnRead.roster`` has always taken a ``team_id``, so the opponent's
roster is as readable as ours and the same projection pipeline prices it. What
was missing was the request, not the capability.

Why it is worth the extra request
---------------------------------
Because a drop is permanent and a matchup is not, and without this the two get
confused. On 2026-12-11 the IR-activation planner offered to drop Walker
Kessler -- 36.0 per game, 95% owned -- to seat Luka Doncic, on the grounds
that Kessler's surplus for the rest of the week was +0.0. It was: Utah had
finished playing. So had Dallas, so the activation was worth +0.0 too. The
move was a permanent loss for no gain at all, and nothing in the solver could
say so, because "no games left" and "worthless" are the same number to a
function that only measures the rest of this week.

With both sides projected, three questions separate that could not before:

* **What is he worth to keep?** Per game, going forward, past this week.
  :func:`release_value`.
* **What does losing him cost us this week?** His surplus over the remaining
  days -- which is exactly the right number for *this* question and exactly
  the wrong one for the previous one.
* **Can we afford that?** The projected margin, which needs the opponent.

Boundaries
----------
Pure. No I/O, no ESPN types, no league settings. The caller reads the two
rosters, prices them through the same value model, and hands this module
plain numbers -- so a test can state a matchup in four floats, and so the
projection used for the opponent is provably the one used for us.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Set, Tuple

__all__ = [
    "Side",
    "MatchupOutlook",
    "project_remaining",
    "release_value",
    "CLOSE_FRACTION",
]

#: How near the post-drop margin has to be to zero, as a share of the points
#: both sides still have to score, before the move is called close rather than
#: safe. Not a threshold anything is refused on -- it only changes what the
#: rationale says. A quarter of what is left is roughly the week-to-week
#: spread the two live leagues actually show.
CLOSE_FRACTION = 0.25


@dataclass(frozen=True)
class Side:
    """One player, priced for the days that remain.

    ``value`` is per game and conditional on playing, matching
    ``solve.value`` and ``addrop.Candidate.per_game``. ``days`` are scoring
    periods on which his NBA team plays, already restricted to the horizon.
    """

    player_id: int
    name: str
    value: float
    p_play: float
    days: Tuple[int, ...]


def project_remaining(
    players: Iterable[Side],
    *,
    horizon: Sequence[int],
    starting_slots: int,
) -> float:
    """Points a roster should still score over ``horizon``.

    Day by day, because the daily starting-slot cap is what makes a roster's
    remaining points less than the sum of its players': on a 13-game NBA night
    a twelve-man roster cannot start everybody, and on a two-game night it
    cannot fill the slots it has. Summing per-player totals gets both wrong in
    opposite directions.

    Each player contributes ``value * p_play`` on a day he plays and is picked,
    which is the expected-points reading of both numbers rather than a
    best-case one.
    """
    slots = max(int(starting_slots), 0)
    if slots <= 0:
        return 0.0
    total = 0.0
    for period in horizon:
        playing = [p for p in players if int(period) in p.days]
        playing.sort(key=lambda p: p.value * p.p_play, reverse=True)
        for p in playing[:slots]:
            total += p.value * p.p_play
    return total


def release_value(
    per_game: float, p_play: float, *, games_left: Optional[int] = None
) -> float:
    """What a player is worth to **keep**, per game, going forward.

    Deliberately not a function of the horizon. The bug this exists to fix is
    that the horizon shrinks to nothing by Friday, and a quantity measured
    over it stops discriminating between a 36-per-game centre and a waiver
    body at exactly the moment the planner uses it to choose which to release
    forever.

    ``p_play`` is in it because a player who will not suit up is genuinely
    worth less to keep, and it is the only signal here that says so. It is a
    probability, so it scales the points rather than ordering ahead of them --
    which is the other half of the old ordering's problem, where a 0.90 and a
    0.91 settled the question before quality was consulted at all.

    ``games_left`` of zero makes ``p_play`` **vacuous rather than zero**, and
    the difference is the whole point. ``p_play`` answers "will he suit up on
    the days that remain"; with no days remaining there is nothing for it to
    be the probability of, and ESPN reports it as 0.00. Multiplying by it
    there would say a player is worthless to keep because his team has
    finished its week, which is the same mistake as ranking on surplus,
    arrived at by a different road -- and it would have given away Luka
    Doncic, 63.6 per game and 100% owned, on 2026-12-11.
    """
    pg = max(float(per_game), 0.0)
    if games_left is not None and int(games_left) <= 0:
        return pg
    return pg * max(float(p_play), 0.0)


@dataclass(frozen=True)
class MatchupOutlook:
    """Both sides' scores so far, and what each still projects to add."""

    my_points: float
    opp_points: float
    my_remaining: float
    opp_remaining: float
    opp_name: str = ""
    my_games_left: int = 0
    opp_games_left: int = 0

    @property
    def my_final(self) -> float:
        return self.my_points + self.my_remaining

    @property
    def opp_final(self) -> float:
        return self.opp_points + self.opp_remaining

    @property
    def margin(self) -> float:
        """Projected final margin. Positive means we are projected to win."""
        return self.my_final - self.opp_final

    @property
    def in_play(self) -> float:
        """Points both sides still have to score. The scale of the unknown."""
        return max(self.my_remaining + self.opp_remaining, 0.0)

    def survives(self, cost: float) -> bool:
        """Would we still be projected to win after giving up ``cost``?"""
        return (self.margin - max(float(cost), 0.0)) > 0.0

    def is_close(self, cost: float) -> bool:
        """Is the post-drop margin small next to what is still unscored?

        Nothing is refused on this. It decides whether the rationale says "and
        that is comfortable" or "and that is close", because a 4-point margin
        with 800 points left to play is not a lead and should not be described
        as one.
        """
        return abs(self.margin - max(float(cost), 0.0)) < CLOSE_FRACTION * self.in_play

    def describe(self, cost: float = 0.0) -> str:
        spent = max(float(cost), 0.0)
        head = (
            "Matchup: %.0f-%.0f%s, and projecting the rest of both rosters "
            "it finishes %.0f-%.0f (%+.0f)."
            % (self.my_points, self.opp_points,
               " vs %s" % self.opp_name if self.opp_name else "",
               self.my_final, self.opp_final, self.margin)
        )
        if spent <= 0.0:
            return head
        after = self.margin - spent
        return "%s Losing him costs %.0f of that, leaving %+.0f%s." % (
            head, spent, after,
            ", which is close with %.0f still to be scored" % self.in_play
            if self.is_close(spent) else "",
        )
