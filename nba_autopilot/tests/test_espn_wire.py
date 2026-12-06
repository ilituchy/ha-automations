"""Tests for ESPN's actual wire behavior, as observed against live leagues.

Every assertion in this file encodes something that was *wrong* in the code
until a real request proved it, during a write-surface probe against a
throwaway league on 2026-10-20. They are regression tests in the strict sense:
each one fails against the implementation that shipped before that probe.

The four findings:

1. A dropped player lingers in the roster ``entries`` array, still carrying his
   old ``lineupSlotId``, distinguished only by ``status``/``onTeamId``. So
   ``len(entries)`` is not a roster count.
2. ESPN gates permitted ``items`` against the transaction ``type``. A lone DROP
   needs ``ROSTER``; ``FREEAGENT`` refuses it outright.
3. A cancel is a *new* transaction pointing at the old one via
   ``relatedTransactionId``, not a mutation addressed by ``id``.
4. Whether a pickup is an instant add or a waiver claim is a property of the
   player, not of the league.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "rootfs",
        "app",
    ),
)

import main as main_mod  # noqa: E402
from espn import ids, read  # noqa: E402
from espn.read import EspnConfig, EspnError, EspnRead  # noqa: E402
from espn.write import EspnWrite, PreflightError  # noqa: E402
from models import LeagueSettings, RosterEntry  # noqa: E402
from solve.calendar import SeasonCalendar  # noqa: E402

PG, C, UTIL, BE, IR = 0, 4, 11, 12, 13
SG = 1


# ---------------------------------------------------------------------------
# read side: the roster ghost
# ---------------------------------------------------------------------------


def _entry(pid, name, slot, *, status="ONTEAM", on_team=7, omit=()):
    """One ``mRoster`` entry. ``omit`` drops keys entirely, to test absence."""
    ppe = {
        "status": status,
        "onTeamId": on_team,
        "player": {
            "id": pid,
            "fullName": name,
            "proTeamId": 2,
            "eligibleSlots": [slot, UTIL, BE],
            "injuryStatus": "ACTIVE",
        },
    }
    for key in omit:
        ppe.pop(key, None)
    return {"playerId": pid, "lineupSlotId": slot, "playerPoolEntry": ppe}


class _Resp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers = {}

    def json(self):
        return self._payload


class _RosterClient:
    def __init__(self, entries):
        self._entries = entries

    def get(self, url, params=None, headers=None):
        return _Resp({"teams": [{"id": 7, "roster": {"entries": self._entries}}]})

    def post(self, *a, **k):
        raise AssertionError("read path must not POST")


def _reader(entries):
    cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}", season=2027)
    return EspnRead(cfg, _RosterClient(entries))


class TestRosterGhost(unittest.TestCase):
    def test_dropped_player_is_excluded_despite_keeping_his_slot(self):
        """The exact live shape: a dropped player still sitting in slot BE.

        Before the fix this returned 3 players, and the optimizer would then
        assign a lineup slot to someone no longer on the team -- which ESPN
        rejects, losing the whole day's lineup.
        """
        got = _reader([
            _entry(1, "Guard One", PG),
            _entry(2, "Center One", C),
            _entry(3, "Dropped Guy", BE, status="WAIVERS", on_team=0),
        ]).roster()

        self.assertEqual([p.player_id for p in got], [1, 2])
        self.assertNotIn("Dropped Guy", [p.name for p in got])

    def test_full_roster_of_onteam_players_is_untouched(self):
        """Both live leagues are 100% ONTEAM; the filter must be a no-op there."""
        got = _reader([
            _entry(1, "Guard One", PG),
            _entry(2, "Center One", C),
            _entry(3, "Bench Guy", BE),
        ]).roster()
        self.assertEqual([p.player_id for p in got], [1, 2, 3])

    def test_missing_status_and_on_team_keeps_the_player(self):
        """The asymmetry is deliberate: exclude only on positive evidence.

        Wrongly keeping a departed player costs one rejected write, which is
        loud. Wrongly excluding a real player silently shrinks the roster below
        its slot count and leaves him unmanaged, which is quiet and would be
        blamed on the optimizer.
        """
        got = _reader([
            _entry(1, "Guard One", PG, omit=("status", "onTeamId")),
            _entry(2, "Center One", C, omit=("status",)),
            _entry(3, "Bench Guy", BE, omit=("onTeamId",)),
        ]).roster()
        self.assertEqual([p.player_id for p in got], [1, 2, 3])

    def test_player_belonging_to_another_team_is_excluded(self):
        got = _reader([
            _entry(1, "Guard One", PG),
            _entry(2, "Someone Elses", C, status="ONTEAM", on_team=3),
        ]).roster()
        self.assertEqual([p.player_id for p in got], [1])

    def test_acquisition_status_is_carried_off_the_roster_read(self):
        got = _reader([_entry(1, "Guard One", PG)]).roster()
        self.assertEqual(got[0].acquisition_status, "ONTEAM")
        self.assertFalse(got[0].must_claim_on_waivers)


class TestMarketSignals(unittest.TestCase):
    """The ownership block, read off the exact live shape.

    Field spellings copied from a 2026-10-21 probe of both payloads. They are
    nested two different ways -- ``ownership.*`` flat, ``draftRanksByRankType``
    keyed by rank type -- and a wrong guess at either reads as "ESPN told us
    nothing", which is precisely the state the judge is supposed to be able to
    tell apart from a real zero.
    """

    def entry(self, **over):
        e = _entry(1, "Market Guy", PG)
        player = e["playerPoolEntry"]["player"]
        player["ownership"] = {
            "percentOwned": 88.43,
            "averageDraftPosition": 81.0,
            "percentStarted": 70.1,
            "auctionValueAverage": 4.2,
        }
        player["draftRanksByRankType"] = {
            "STANDARD": {"rank": 81, "rankType": "STANDARD", "auctionValue": 4},
            "ROTO": {"rank": 77, "rankType": "ROTO", "auctionValue": 5},
        }
        player["seasonOutlook"] = "A rookie with a first-overall pedigree."
        player.update(over)
        return e

    def test_the_four_readings_come_off_the_wire(self):
        got = _reader([self.entry()]).roster()[0]
        self.assertAlmostEqual(got.percent_owned, 88.43)
        self.assertAlmostEqual(got.draft_adp, 81.0)
        # STANDARD, not ROTO: the two disagree, so which one is read is a
        # decision rather than an implementation detail.
        self.assertEqual(got.draft_rank, 81)
        self.assertEqual(got.outlook, "A rookie with a first-overall pedigree.")

    def test_an_absent_block_reads_as_unknown_not_as_zero(self):
        """``None``, not ``0.0``. A player nobody owns is not a missing field.

        Both end up falsy, which is exactly why this needs a test: a judge told
        "owned in 0% of leagues" about a player ESPN simply said nothing about
        has been handed a fact that is not one.
        """
        bare = _entry(2, "No Data", PG)
        got = _reader([bare]).roster()[0]
        self.assertIsNone(got.percent_owned)
        self.assertIsNone(got.draft_adp)
        self.assertIsNone(got.draft_rank)
        self.assertEqual(got.outlook, "")

    def test_a_genuine_zero_survives(self):
        got = _reader([
            self.entry(ownership={"percentOwned": 0.0, "averageDraftPosition": 0.0})
        ]).roster()[0]
        self.assertEqual(got.percent_owned, 0.0)
        self.assertEqual(got.draft_adp, 0.0)


# ---------------------------------------------------------------------------
# write side: transaction type, cancel shape, acquisition mode
# ---------------------------------------------------------------------------


class _CapturingClient:
    """Records POST bodies and replies with a plausible executed transaction."""

    def __init__(self, status="EXECUTED"):
        self.bodies = []
        #: Items of every POST this client answered with a success, so a
        #: paired ``_FakeRead`` can show the roster the write produced. A read
        #: that cannot do that is a fake the read-back verification in
        #: ``set_lineup`` can never pass.
        self.accepted = []
        self._status = status

    def post(self, url, content=None, headers=None, cookies=None):
        body = json.loads(content.decode("utf-8"))
        self.bodies.append(body)
        self.accepted.append(body.get("items") or [])
        return _Resp({
            "id": "dc39b83f-3bf9-4f0f-9b14-71472ea6f7fa",
            "status": self._status,
            "items": body.get("items") or [],
            "proposedDate": 1792546976430,
        })

    def get(self, *a, **k):
        raise AssertionError("write path must not GET directly")

    @property
    def last(self):
        return self.bodies[-1]


def _settings(**over):
    base = dict(
        league_id=1,
        season_id=2027,
        name="test",
        scoring_type="H2H_POINTS",
        lineup_slot_counts={PG: 1, C: 1, UTIL: 1, BE: 2, IR: 1},
        lineup_slot_stat_limits=None,
        scoring_items={},
        categories=frozenset({0, 6}),
        waiver_mode="WAIVER",
        faab_budget=100,
        roster_lock_mode="INDIVIDUAL_GAME",
        current_scoring_period=5,
        current_matchup_period=2,
        matchup_period_boundaries={},
    )
    base.update(over)
    return LeagueSettings(**base)


def _player(pid, name, slot, eligible=(UTIL, BE), **kw):
    return RosterEntry(
        player_id=pid,
        name=name,
        current_slot=slot,
        eligible_slots=frozenset(eligible),
        pro_team_id=2,
        injury_status=kw.get("injury_status", "ACTIVE"),
        acquisition_status=kw.get("acquisition_status", "ONTEAM"),
        ir_eligible=kw.get("ir_eligible", False),
    )


class _FakeRead:
    def __init__(self, roster, pending=(), pool=None, client=None):
        self._roster = list(roster)
        self._pending = list(pending)
        self._pool = dict(pool or {})
        #: When set, ``roster()`` reflects the LINEUP items ``client`` accepted,
        #: so ``set_lineup``'s read-back sees the lineup its own write made.
        self.client = client

    def roster(self, team_id=None, scoring_period=None):
        if self.client is None:
            return list(self._roster)
        slots = {p.player_id: p.current_slot for p in self._roster}
        for items in getattr(self.client, "accepted", ()):
            for i in items:
                if i.get("type") != "LINEUP":
                    continue
                slots[int(i["playerId"])] = int(i["toLineupSlotId"])
        return [dataclasses.replace(p, current_slot=slots[p.player_id])
                for p in self._roster]

    def league_settings(self):
        return _settings()

    def my_team_ids(self):
        return {7}

    def pending_transactions(self, team_id=None):
        return list(self._pending)

    def player_in_pool(self, player_id):
        return self._pool.get(player_id)


ROSTER = [
    _player(1, "Guard One", PG),
    _player(2, "Center One", C),
    _player(3, "Bench Guy", BE),
]

FREE_AGENT = _player(50, "Free Agent", BE, acquisition_status="FREEAGENT")
ON_WAIVERS = _player(51, "Waiver Guy", BE, acquisition_status="WAIVERS")


def _writer(roster=ROSTER, pending=(), pool=None, status="EXECUTED"):
    cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}", season=2027)
    http = _CapturingClient(status)
    pool = pool if pool is not None else {50: FREE_AGENT, 51: ON_WAIVERS}
    w = EspnWrite(cfg, http, _FakeRead(roster, pending, pool, client=http),
                  shadow_mode=False)
    return w, http


class TestTransactionType(unittest.TestCase):
    """ESPN gates ``items`` against ``type``; the branch must be on the items."""

    def test_lone_drop_is_a_roster_transaction(self):
        """FREEAGENT here gets TRAN_INVALID_ITEM_TYPE_COUNT from ESPN.

        This is the bug that would have broken *every* drop the app made.
        """
        w, http = _writer()
        w.add_drop(drop=3, waiver=False)
        self.assertEqual(http.last["type"], ids.TRAN_ROSTER)
        self.assertEqual([i["type"] for i in http.last["items"]], ["DROP"])

    def test_instant_add_is_a_freeagent_transaction(self):
        w, http = _writer()
        w.add_drop(add=50, waiver=False)
        self.assertEqual(http.last["type"], ids.TRAN_FREEAGENT)

    def test_instant_add_with_a_paired_drop_is_still_freeagent(self):
        """FREEAGENT permits at most one ADD item -- a DROP alongside is fine.

        Worth pinning down explicitly: ESPN's rejection message for the lone
        drop reads "may only contain one item for MoveType: ADD", which is
        easy to misread as "only one item total". It is not, and reading it
        that way would have sent add+drop as ROSTER, which ESPN refuses with
        TRAN_INVALID_MOVETYPE because ROSTER cannot carry an ADD.
        """
        w, http = _writer()
        w.add_drop(add=50, drop=3, waiver=False)
        self.assertEqual(http.last["type"], ids.TRAN_FREEAGENT)
        self.assertEqual(
            sorted(i["type"] for i in http.last["items"]), ["ADD", "DROP"]
        )

    def test_waiver_claim_is_a_waiver_transaction_with_or_without_a_drop(self):
        w, http = _writer()
        w.add_drop(add=51, waiver=True)
        self.assertEqual(http.last["type"], ids.TRAN_WAIVER)
        w.add_drop(add=51, drop=3, waiver=True)
        self.assertEqual(http.last["type"], ids.TRAN_WAIVER)
        self.assertEqual(
            sorted(i["type"] for i in http.last["items"]), ["ADD", "DROP"]
        )


PENDING_CLAIM = {
    "id": "407f4271-5fe8-4fd6-8268-babfdf1c3542",
    "type": "WAIVER",
    "status": "PENDING",
    "scoringPeriodId": 1,
    "items": [{"playerId": 1966, "type": "ADD"}],
}


class TestCancelShape(unittest.TestCase):
    def test_cancel_addresses_the_claim_via_related_transaction_id(self):
        """``id`` is discarded and replaced by ESPN; the target goes elsewhere.

        Sending it as ``id`` yields 409 "Transaction with ID null could not be
        found" -- ESPN was reporting a null ``relatedTransactionId`` all along.
        """
        w, http = _writer(pending=[PENDING_CLAIM], status="CANCELED")
        w.cancel(PENDING_CLAIM["id"])
        body = http.last
        self.assertEqual(body["relatedTransactionId"], PENDING_CLAIM["id"])
        self.assertNotIn("id", body)
        self.assertEqual(body["executionType"], ids.EXEC_CANCEL)

    def test_cancel_echoes_type_and_scoring_period_from_the_live_claim(self):
        """Both are mandatory, and neither can be assumed.

        Omitting ``type`` gives TRAN_INVALID_TYPE; omitting
        ``scoringPeriodId`` gives "can only be executed in the current scoring
        period". Note the claim's period (1) differs from the league's current
        one (5) in this fixture, so a test that passed by coincidence would
        fail here.
        """
        w, http = _writer(pending=[PENDING_CLAIM], status="CANCELED")
        w.cancel(PENDING_CLAIM["id"])
        self.assertEqual(http.last["type"], "WAIVER")
        self.assertEqual(http.last["scoringPeriodId"], 1)

    def test_cancelling_something_not_pending_never_reaches_the_wire(self):
        w, http = _writer(pending=[PENDING_CLAIM])
        with self.assertRaises(PreflightError) as caught:
            w.cancel("00000000-0000-0000-0000-000000000000")
        self.assertIn("not pending", str(caught.exception))
        self.assertEqual(http.bodies, [])


class TestUnpairedAddNeedsAnActiveSpot(unittest.TestCase):
    """The last line of defence against the IR-slot miscount.

    ``_settings`` is 5 active slots (PG, C, UTIL, 2x BE) plus 1 IR, so a roster
    of 5 healthy players is full however many IR slots sit empty. Summing all
    six slot counts said otherwise, and the decision layer acted on it: a live
    league was proposed an unpaired add that ESPN refused at the wire. Preflight
    is the half of the fix that holds even if a caller gets the arithmetic wrong
    again, which is why it is checked here and not only in ``solve/addrop``.
    """

    FULL = ROSTER + [
        _player(4, "Bench Two", BE),
        _player(5, "Util One", UTIL),
        _player(6, "Hurt Guy", IR, injury_status="OUT"),
    ]

    def test_an_empty_ir_slot_does_not_license_an_unpaired_add(self):
        w, _http = _writer(roster=self.FULL)
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=50, waiver=False)
        self.assertIn("5/5 active spots", str(caught.exception))

    def test_the_same_add_goes_through_once_a_drop_is_paired_with_it(self):
        """The refusal is of the *unpaired* add, not of the pickup."""
        w, http = _writer(roster=self.FULL)
        w.add_drop(add=50, drop=3, waiver=False)
        self.assertEqual(
            sorted(i["type"] for i in http.last["items"]), ["ADD", "DROP"]
        )

    def test_a_drop_off_ir_does_not_make_room_for_the_add_either(self):
        """Pairing is not a formality -- the drop has to vacate an *active*
        slot. Dropping the man on IR frees an IR slot, so the active count
        does not move and ESPN refuses add+drop exactly as readily."""
        w, _http = _writer(roster=self.FULL)
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=50, drop=6, waiver=False)
        self.assertIn("Hurt Guy", str(caught.exception))
        self.assertIn("frees no active spot", str(caught.exception))

    def test_a_player_on_ir_leaves_his_active_spot_free(self):
        """Five players, one of them on IR, in a league with 5 active slots.

        Four healthy men in five slots: there is a real spot, and preflight
        must not invent a fullness that would force a needless drop. The count
        has to skip IR occupants for the same reason the cap has to skip IR
        slots -- fixing only one side turns this add into a refusal.
        """
        w, http = _writer(roster=ROSTER + [
            _player(4, "Bench Two", BE),
            _player(6, "Hurt Guy", IR, injury_status="OUT"),
        ])
        w.add_drop(add=50, waiver=False)
        self.assertEqual([i["type"] for i in http.last["items"]], ["ADD"])


class TestAHealthyManOnIrBlocksEveryAdd(unittest.TestCase):
    """2026-12-06, Chairman's.

    Immanuel Quickley recovered -- ESPN's own status said ACTIVE -- while
    still parked on IR, and all 13 active spots were taken, so the lineup
    layer could not seat him. ESPN then refused *every* acquisition::

        ADD_DROP (409): No adds allowed until ineligible player in IL/IR
        slot is moved.   type=TRAN_ROSTER_ADD_IR_VIOLATION

    This is a separate, earlier gate than the slot arithmetic above, so it
    needs its own refusal: the roster was not full in the way that check
    measures, and the reader of "roster is full" would have gone looking for
    the wrong thing.
    """

    BLOCKED = ROSTER + [
        _player(4, "Bench Two", BE),
        _player(6, "Recovered", IR, injury_status="ACTIVE"),
    ]

    def test_an_add_is_refused_while_he_sits_there(self):
        w, _http = _writer(roster=self.BLOCKED)
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=50, drop=3, waiver=False)
        self.assertIn("Recovered", str(caught.exception))
        self.assertIn("IR-eligible", str(caught.exception))

    def test_dropping_him_is_not_a_way_to_sneak_the_add_through(self):
        """It frees an IR slot, not an active one, so it is refused twice
        over. Either message is true; what matters is that no add goes."""
        w, _http = _writer(roster=self.BLOCKED)
        with self.assertRaises(PreflightError):
            w.add_drop(add=50, drop=6, waiver=False)

    def test_a_bare_drop_still_goes_through(self):
        """ESPN gates *adds*. Dropping somebody is how the block is cleared,
        so refusing that too would leave no way out."""
        w, http = _writer(roster=self.BLOCKED)
        w.add_drop(drop=3, waiver=False)
        self.assertEqual([i["type"] for i in http.last["items"]], ["DROP"])

    def test_an_out_man_on_ir_blocks_nothing(self):
        """The ordinary parked-on-IR case, which must stay unaffected."""
        w, http = _writer(roster=ROSTER + [
            _player(4, "Bench Two", BE),
            _player(6, "Hurt Guy", IR, injury_status="OUT"),
        ])
        w.add_drop(add=50, waiver=False)
        self.assertEqual([i["type"] for i in http.last["items"]], ["ADD"])

    def test_a_pinned_activation_is_not_a_violation(self):
        """``FUTURE_FROM_IR`` makes ``ir_eligible`` false while ESPN itself
        holds him on IR with his activation queued. Gating on ``ir_eligible``
        would refuse this team's pickups over a block ESPN does not apply --
        which is why the predicate reads the status instead."""
        pinned = _player(6, "Queued", IR, injury_status="OUT")
        pinned = dataclasses.replace(pinned, ir_eligible=False,
                                     lineup_locked=True)
        self.assertFalse(ids.blocks_adds(pinned.current_slot,
                                         pinned.injury_status))
        w, http = _writer(roster=ROSTER + [
            _player(4, "Bench Two", BE), pinned])
        w.add_drop(add=50, waiver=False)
        self.assertEqual([i["type"] for i in http.last["items"]], ["ADD"])


class TestAcquisitionMode(unittest.TestCase):
    def test_instant_add_of_a_waivers_player_is_blocked_locally(self):
        """ESPN would reject this; we say so before spending the request."""
        w, http = _writer()
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=51, waiver=False)
        self.assertIn("on waivers", str(caught.exception))
        self.assertEqual(http.bodies, [])

    def test_claim_for_a_waivers_player_is_allowed(self):
        w, http = _writer()
        w.add_drop(add=51, waiver=True)
        self.assertEqual(len(http.bodies), 1)

    def test_adding_a_player_on_another_roster_is_blocked(self):
        rostered = _player(52, "Taken Guy", BE, acquisition_status="ONTEAM")
        w, http = _writer(pool={52: rostered})
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=52, waiver=False)
        self.assertIn("not available", str(caught.exception))
        self.assertEqual(http.bodies, [])

    def test_unknown_player_id_is_blocked(self):
        w, http = _writer(pool={})
        with self.assertRaises(PreflightError) as caught:
            w.add_drop(add=999, waiver=False)
        self.assertIn("no player row", str(caught.exception))
        self.assertEqual(http.bodies, [])

    def test_a_drop_does_not_consult_the_pool(self):
        """A drop is not an acquisition; requiring a pool row would break it."""
        w, http = _writer(pool={})
        w.add_drop(drop=3, waiver=False)
        self.assertEqual(len(http.bodies), 1)


# ---------------------------------------------------------------------------
# read side: the matchup row, probed live on 2026-10-21
# ---------------------------------------------------------------------------


class _PayloadClient:
    """Serves one fixed payload for every view. Records the views asked for."""

    def __init__(self, payload):
        self._payload = payload
        self.views = []

    def get(self, url, params=None, headers=None):
        # ``params`` is a list of ``(key, value)`` pairs, because ESPN wants
        # repeated ``view=`` keys rather than one comma-joined value.
        self.views.append([v for k, v in (params or []) if k == "view"])
        return _Resp(self._payload)

    def post(self, *a, **k):
        raise AssertionError("read path must not POST")


def _side(team_id, *, points=None, by_period=None, gp=None, gp_field="value"):
    side = {"teamId": team_id}
    if points is not None:
        side["totalPoints"] = points
    if by_period is not None:
        side["pointsByScoringPeriod"] = by_period
    if gp is not None:
        side["cumulativeScore"] = {
            "statBySlot": {
                str(ids.TEAM_TOTAL_LIMIT_SLOT): {
                    "statId": ids.GP_STAT,
                    gp_field: gp,
                    "limitExceeded": False,
                }
            }
        }
    return side


def _score_reader(schedule, *, teams=(), current_matchup=1):
    cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}", season=2027)
    http = _PayloadClient({
        "status": {"currentMatchupPeriod": current_matchup},
        "schedule": schedule,
        "teams": list(teams),
    })
    return EspnRead(cfg, http), http


class TestGamesUsedWire(unittest.TestCase):
    """``statBySlot`` carries ``value``, and ``schedule`` is the whole season.

    Both of these shipped wrong. The field was read as ``score``, so every
    lookup missed and ``games_used`` returned ``{}`` on every call since it was
    written; and the season-long ``schedule`` was summed unfiltered, which was
    invisible only because the first bug kept the loop from ever finding a
    number to add. Caught by a live probe, not by reading the code -- the code
    and its own docstring agreed with each other.
    """

    def test_reads_the_value_field_espn_actually_sends(self):
        read, _ = _score_reader([
            {"matchupPeriodId": 1,
             "home": _side(7, gp=2.0),
             "away": _side(4)},
        ])
        self.assertEqual(read.games_used(), {ids.TEAM_TOTAL_LIMIT_SLOT: 2})

    def test_the_old_score_spelling_still_reads(self):
        """Kept as a fallback rather than assuming one probe saw every shape."""
        read, _ = _score_reader([
            {"matchupPeriodId": 1, "home": _side(7, gp=3.0, gp_field="score")},
        ])
        self.assertEqual(read.games_used(), {ids.TEAM_TOTAL_LIMIT_SLOT: 3})

    def test_other_matchup_periods_do_not_count_against_this_week(self):
        """The failure this would have caused on the first day of week 2: last
        week's games charged to this week's cap, arriving at Sunday unable to
        start anyone."""
        read, _ = _score_reader([
            {"matchupPeriodId": 1, "home": _side(7, gp=38.0)},
            {"matchupPeriodId": 2, "home": _side(7, gp=2.0)},
        ], current_matchup=2)
        self.assertEqual(read.games_used(), {ids.TEAM_TOTAL_LIMIT_SLOT: 2})
        self.assertEqual(
            read.games_used(matchup_period=1),
            {ids.TEAM_TOTAL_LIMIT_SLOT: 38},
        )

    def test_an_unscored_row_contributes_nothing_not_zero(self):
        read, _ = _score_reader([{"matchupPeriodId": 1, "home": _side(7)}])
        self.assertEqual(read.games_used(), {})


class TestMatchupScoreWire(unittest.TestCase):
    def test_reads_both_sides_and_names_the_opponent(self):
        read, _ = _score_reader(
            [{"matchupPeriodId": 1,
              "home": _side(7, points=110.0),
              "away": _side(6, points=92.0)}],
            teams=[{"id": 7, "name": "Us"},
                   {"id": 6, "name": "Ryan's Remarkable Team"}],
        )
        got = read.matchup_score()
        self.assertEqual(got.my_points, 110.0)
        self.assertEqual(got.opp_points, 92.0)
        self.assertEqual(got.opp_team_id, 6)
        self.assertEqual(got.opp_name, "Ryan's Remarkable Team")
        self.assertEqual(got.margin, 18.0)

    def test_falls_back_to_the_per_period_breakdown(self):
        """``totalPoints`` and the sum of ``pointsByScoringPeriod`` agreed on
        every live row; the sum is for a row ESPN has not totalled yet."""
        read, _ = _score_reader([
            {"matchupPeriodId": 1,
             "home": _side(7, by_period={"1": 20.0, "2": 25.0}),
             "away": _side(4, by_period={"1": 30.0})},
        ])
        got = read.matchup_score()
        self.assertEqual(got.my_points, 45.0)
        self.assertEqual(got.opp_points, 30.0)

    def test_a_bye_is_not_a_tie(self):
        """One-sided row: there is no opponent, and valuing it as 0-0 would
        make every marginal pickup look like it decides a matchup."""
        read, _ = _score_reader([
            {"matchupPeriodId": 1, "home": _side(7, points=50.0)},
        ])
        got = read.matchup_score()
        self.assertIsNone(got.opp_team_id)
        self.assertEqual(got.opp_points, 0.0)

    def test_no_row_at_all_is_none(self):
        read, _ = _score_reader([
            {"matchupPeriodId": 1, "home": _side(3), "away": _side(4)},
        ])
        self.assertIsNone(read.matchup_score())


class TestMatchupScoreDisplayFields(unittest.TestCase):
    """The identity and games-used fields the status page renders.

    All of it rides on the request the score already makes -- ``mTeam`` carries
    the names and logos, and the opponent's ``cumulativeScore`` sits on the same
    matchup row as ours. That is why the page costs no extra ESPN read, and it
    is worth a test: if a future edit split these into a second request the
    cost would be invisible from the call site.
    """

    def test_names_logos_and_both_sides_games_come_off_the_one_request(self):
        read, http = _score_reader(
            [{"matchupPeriodId": 1,
              "home": _side(7, points=110.0, gp=12.0),
              "away": _side(6, points=92.0, gp=14.0)}],
            teams=[{"id": 7, "name": "Us", "abbrev": "US",
                    "logo": "https://g.espncdn.com/a.svg"},
                   {"id": 6, "name": "Them", "abbrev": "THM",
                    "logo": "https://imgflip.com/b.png"}],
        )
        got = read.matchup_score()
        self.assertEqual(got.my_name, "Us")
        self.assertEqual(got.my_abbrev, "US")
        self.assertEqual(got.my_logo, "https://g.espncdn.com/a.svg")
        self.assertEqual(got.opp_name, "Them")
        self.assertEqual(got.opp_abbrev, "THM")
        self.assertEqual(got.opp_logo, "https://imgflip.com/b.png")
        self.assertEqual(got.my_games_used, 12)
        self.assertEqual(got.opp_games_used, 14)
        # One request, and ``mTeam`` is on it. ``_get`` does no caching, so a
        # second read here would be a second round trip on every run.
        self.assertEqual(len(http.views), 1)
        self.assertIn("mTeam", http.views[0])

    def test_an_unscored_row_reports_no_games_rather_than_zero(self):
        """"Not reported" and "nobody has played" look alike and are not."""
        read, _ = _score_reader([
            {"matchupPeriodId": 1, "home": _side(7, points=0.0),
             "away": _side(6, points=0.0)},
        ])
        got = read.matchup_score()
        self.assertIsNone(got.my_games_used)
        self.assertIsNone(got.opp_games_used)

    def test_a_team_espn_sends_no_name_for_falls_back_to_its_id(self):
        read, _ = _score_reader(
            [{"matchupPeriodId": 1, "home": _side(7), "away": _side(6)}],
            teams=[{"id": 7, "abbrev": "US"}],
        )
        got = read.matchup_score()
        self.assertEqual(got.my_name, "US")
        self.assertEqual(got.opp_name, "6")
        self.assertEqual(got.opp_logo, "")

    def test_a_bye_names_nobody(self):
        read, _ = _score_reader(
            [{"matchupPeriodId": 1, "home": _side(7, points=50.0, gp=5.0)}],
            teams=[{"id": 7, "name": "Us"}],
        )
        got = read.matchup_score()
        self.assertIsNone(got.opp_team_id)
        self.assertEqual(got.opp_name, "")
        self.assertIsNone(got.opp_games_used)
        self.assertEqual(got.my_games_used, 5)


class TestAcquisitionsUsedWire(unittest.TestCase):
    def test_counts_are_keyed_by_matchup_period(self):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        http = _PayloadClient({"teams": [
            {"id": 7, "transactionCounter": {
                "acquisitions": 9,
                "matchupAcquisitionTotals": {"1": 1, "2": 3},
            }},
        ]})
        self.assertEqual(EspnRead(cfg, http).acquisitions_used(), {1: 1, 2: 3})

    def test_an_empty_counter_means_none_used_not_unknown(self):
        """Unlike the games-played cap: ESPN maintains this counter for every
        team unconditionally, so absence is a real zero."""
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        http = _PayloadClient({"teams": [
            {"id": 7, "transactionCounter": {"matchupAcquisitionTotals": {}}},
        ]})
        self.assertEqual(EspnRead(cfg, http).acquisitions_used(), {})


# ---------------------------------------------------------------------------
# finding 5: `latestScoringPeriod` lags the period writes are accepted for
# ---------------------------------------------------------------------------


def _autopilot(cal):
    """An ``Autopilot`` with nothing on it but the calendar cache.

    ``__init__`` opens an HTTP client and a SQLite file; ``today_period``
    touches neither.
    """
    bot = object.__new__(main_mod.Autopilot)
    bot._calendar = cal
    return bot


def _calendar(first_date, days=100):
    """A linear season of ``days`` periods starting at period 1."""
    return SeasonCalendar.from_period_dates(
        {p: first_date + timedelta(days=p - 1) for p in range(1, days + 1)}
    )


class TestScoringPeriodLag(unittest.TestCase):
    """ESPN's two services disagree about which period it is.

    Observed live 2026-10-23: the 09:00 run read ``latestScoringPeriod: 3``
    and addressed its lineup to period 3; the write service answered ``409
    TRAN_INVALID_SCORINGPERIOD_NOT_CURRENT`` on both leagues, because by the
    date it was already period 4. The read-side number had rolled over around
    midday Eastern the day before -- the 09:00 run read 2 and the 09:54 run
    read 3, with no NBA game having finished in between.
    """

    def setUp(self):
        # 2026-10-20 is period 1 of the live season, so today is period 4.
        self.today = datetime.now(ids.GAME_DATE_TZ).date()
        self.cal = _calendar(self.today - timedelta(days=3))

    def test_the_date_wins_when_espn_lags(self):
        bot = _autopilot(self.cal)
        period, note = bot.today_period(
            _settings(current_scoring_period=3, espn_latest_scoring_period=3)
        )
        self.assertEqual(period, 4)
        self.assertIn("scoring period 3", note)

    def test_agreement_is_silent(self):
        bot = _autopilot(self.cal)
        period, note = bot.today_period(
            _settings(current_scoring_period=4, espn_latest_scoring_period=4)
        )
        self.assertEqual(period, 4)
        self.assertIsNone(note)

    def test_no_calendar_leaves_espns_number_alone(self):
        """Degrading to the lagging number beats inventing one."""
        period, note = _autopilot(None).today_period(
            _settings(current_scoring_period=3, espn_latest_scoring_period=3)
        )
        self.assertEqual(period, 3)
        self.assertIsNone(note)

    def test_an_untrustworthy_calendar_leaves_it_alone_too(self):
        """A non-linear calendar cannot answer "which period is today"."""
        dates = {p: self.today - timedelta(days=3 - p + 1) for p in (1, 2, 3)}
        dates[4] = self.today + timedelta(days=9)  # breaks the linear model
        bot = _autopilot(SeasonCalendar.from_period_dates(dates))
        self.assertFalse(bot._calendar.trustworthy)
        period, _ = bot.today_period(
            _settings(current_scoring_period=3, espn_latest_scoring_period=3)
        )
        self.assertEqual(period, 3)

    def test_the_offseason_is_not_a_disagreement(self):
        """ESPN keeps reporting a period in July. Today is outside the season
        then, so the date has nothing to say and must not overrule it."""
        bot = _autopilot(_calendar(self.today + timedelta(days=60), days=10))
        period, note = bot.today_period(
            _settings(current_scoring_period=7, espn_latest_scoring_period=7)
        )
        self.assertEqual(period, 7)
        self.assertIsNone(note)

    def test_espns_raw_number_survives_the_correction(self):
        """``main`` overwrites ``current_scoring_period``; the cross-check in
        ``SeasonCalendar.verify`` still needs ESPN's own pair."""
        s = dataclasses.replace(
            _settings(current_scoring_period=3, espn_latest_scoring_period=3),
            current_scoring_period=4,
        )
        self.assertEqual(s.current_scoring_period, 4)
        self.assertEqual(s.espn_latest_scoring_period, 3)


class TestWritesCarryTheCallersPeriod(unittest.TestCase):
    """The corrected period has to reach the packet, or none of this matters."""

    def test_add_drop_sends_what_it_was_given(self):
        w, http = _writer()
        w.add_drop(add=50, drop=3, waiver=False, scoring_period=4)
        self.assertEqual(http.last["scoringPeriodId"], 4)

    def test_add_drop_falls_back_to_settings(self):
        w, http = _writer()
        w.add_drop(add=50, drop=3, waiver=False)
        self.assertEqual(http.last["scoringPeriodId"], 5)  # _settings()

    def test_set_lineup_sends_what_it_was_given(self):
        w, http = _writer()
        w.set_lineup({1: UTIL, 2: BE, 3: BE}, scoring_period=4)
        self.assertEqual(http.last["scoringPeriodId"], 4)


# ---------------------------------------------------------------------------
# 2026-11-10: "Too many players in the SG slot (maximum 1)"
#
# Three times in one morning ESPN refused a lineup whose target held exactly
# one player in SG, against a roster whose SG was empty. Live probing ruled
# out item order, in-transaction swaps, off-IR hand-offs, refused IR moves and
# future-period writes as the cause, so the code stops trying to predict
# ESPN's counting and instead never asks it to count: on this error the same
# target is rewritten as a series of moves into slots that are *already*
# empty. These tests pin the ordering guarantee, not a theory about ESPN.
# ---------------------------------------------------------------------------

SG, SF, PF, G, F = 1, 2, 3, 5, 6

NOV10_CAPACITY = {PG: 1, SG: 1, SF: 1, PF: 1, C: 1, G: 1, F: 1,
                  UTIL: 3, BE: 3, IR: 3}

# The real roster and the real target from that morning's 09:00 run.
NOV10_CURRENT = {
    1: PG,    # Keyonte George
    2: SF,    # AJ Dybantsa
    3: PF,    # Franz Wagner
    4: C,     # Alperen Sengun
    5: G,     # Jrue Holiday
    6: F,     # Toumani Camara
    7: UTIL, 8: UTIL, 9: UTIL,
    10: BE,   # Karl-Anthony Towns
    11: BE,   # Keegan Murray
    12: BE,   # Ryan Rollins
    13: IR,   # Trey Murphy III
    14: IR,   # Immanuel Quickley
}
NOV10_TARGET = dict(NOV10_CURRENT)
NOV10_TARGET.update({
    1: IR, 2: BE, 4: BE, 10: C, 11: SF, 12: SG, 13: BE, 14: PG,
})


def _replay(current, target, capacity):
    """Run the planner and assert its one promise, batch by batch.

    The promise: nothing is ever moved into a slot that is full at the moment
    its transaction is sent, counting only players who have not moved yet.
    Members of the same batch get no credit for each other -- that is the
    whole difference between this and the single packet ESPN refused.
    """
    from espn.write import plan_lineup_steps

    state = dict(current)
    batches = plan_lineup_steps(current, target, capacity)
    for batch in batches:
        occupancy = {}
        for slot in state.values():
            occupancy[slot] = occupancy.get(slot, 0) + 1
        if len(batch) > 1 and len({target[p] for p in batch}) == len(batch):
            # A rotation is allowed to be sent whole; everything else is held
            # to the strict rule. Tell them apart by whether the batch is a
            # cycle: each member's destination is held by another member.
            held = {state[p] for p in batch}
            if not {target[p] for p in batch} <= held:
                for pid in batch:
                    room = capacity.get(target[pid])
                    assert room is None or occupancy.get(target[pid], 0) < room, (
                        "batch fills %s, which already holds %d"
                        % (target[pid], occupancy.get(target[pid], 0))
                    )
        for pid in batch:
            state[pid] = target[pid]
    return batches, state


class TestLineupStepsNeverFillAFullSlot(unittest.TestCase):

    def test_the_november_10_lineup_can_be_written_safely(self):
        batches, final = _replay(NOV10_CURRENT, NOV10_TARGET, NOV10_CAPACITY)
        self.assertEqual(final, NOV10_TARGET)
        self.assertTrue(batches)

    def test_every_moving_player_moves_exactly_once(self):
        batches, _ = _replay(NOV10_CURRENT, NOV10_TARGET, NOV10_CAPACITY)
        moved = [pid for b in batches for pid in b]
        self.assertEqual(sorted(moved), sorted(
            p for p, s in NOV10_TARGET.items() if NOV10_CURRENT[p] != s
        ))

    def test_an_unchanged_lineup_needs_no_steps(self):
        from espn.write import plan_lineup_steps
        self.assertEqual(
            plan_lineup_steps(NOV10_CURRENT, dict(NOV10_CURRENT), NOV10_CAPACITY),
            [],
        )

    def test_a_straight_swap_goes_in_one_transaction(self):
        """ESPN accepts a rotation; serializing it is impossible anyway."""
        from espn.write import plan_lineup_steps
        steps = plan_lineup_steps({1: C, 2: UTIL}, {1: UTIL, 2: C},
                                  {C: 1, UTIL: 1})
        self.assertEqual(steps, [[1, 2]])

    def test_a_three_way_rotation_also_goes_in_one(self):
        from espn.write import plan_lineup_steps
        steps = plan_lineup_steps({1: PG, 2: SG, 3: SF},
                                  {1: SG, 2: SF, 3: PG},
                                  {PG: 1, SG: 1, SF: 1})
        self.assertEqual(steps, [[1, 2, 3]])

    def test_a_swap_with_somewhere_to_stage_is_serialized_instead(self):
        """With a free bench slot there is no need to ask ESPN to rotate."""
        from espn.write import plan_lineup_steps
        steps = plan_lineup_steps({1: C, 2: BE}, {1: BE, 2: C},
                                  {C: 1, BE: 3})
        self.assertEqual([len(b) for b in steps], [1, 1])
        self.assertEqual(steps[0], [1])

    def test_a_slot_missing_from_the_counts_is_unbounded(self):
        from espn.write import plan_lineup_steps
        steps = plan_lineup_steps({1: C, 2: C, 3: C}, {1: BE, 2: BE, 3: BE},
                                  {C: 1})
        self.assertEqual(steps, [[1, 2, 3]])


class _SlotLimitClient(_CapturingClient):
    """Refuses the first POST the way ESPN did, then behaves."""

    def __init__(self, refusals=1, message=None, kind=None):
        super().__init__()
        self.refusals = int(refusals)
        self.message = message or (
            "Too many players in the SG slot (maximum 1)"
        )
        self.kind = kind or ("TRAN_ROSTER_SLOT_LIMIT_EXCEEDED" if message is None
                             else "TRAN_ROSTER_LOCKED")

    def post(self, url, content=None, headers=None, cookies=None):
        body = json.loads(content.decode("utf-8"))
        self.bodies.append(body)
        if self.refusals > 0:
            self.refusals -= 1
            return _Resp(
                {"messages": [self.message],
                 "details": [{"message": self.message,
                              "type": self.kind}]},
                status=409,
            )
        self.accepted.append(body.get("items") or [])
        return _Resp({
            "id": "dc39b83f-3bf9-4f0f-9b14-71472ea6f7fa",
            "status": "EXECUTED",
            "items": body.get("items") or [],
        })


class _World:
    """A roster that writes actually change, the way ESPN's does.

    The earlier fakes answered ``roster()`` with a fixed list, so a test could
    not tell a write that landed from one that did not -- which is precisely
    the distinction the 2026-11-10/11 bug lived in. This one applies accepted
    items, enforces the slot caps against its own state, and can be told to
    swallow a player's moves silently, which is what ESPN does to an IR move
    it will not honor: HTTP 200, the item echoed back in the transaction
    record, and no change to the roster.
    """

    def __init__(self, roster, capacity, swallow=()):
        self.players = {p.player_id: p for p in roster}
        self.capacity = dict(capacity)
        #: ``(player_id, destination_slot)`` pairs ESPN takes and ignores.
        #: Live on 2026-11-11 it swallowed Murphy's moves *to IR* -- both
        #: ``SG->IR`` and ``BE->IR`` -- while ``SG->BE`` went through first
        #: try, so the refusal is per destination, not per player.
        self.swallow = {(int(a), int(b)) for a, b in swallow}

    def entries(self):
        return list(self.players.values())

    def would_overfill(self, items):
        slots = {pid: p.current_slot for pid, p in self.players.items()}
        for i in items:
            pid, dest = int(i["playerId"]), int(i["toLineupSlotId"])
            if (pid, dest) in self.swallow:
                continue
            slots[pid] = dest
        occupancy = {}
        for slot in slots.values():
            occupancy[slot] = occupancy.get(slot, 0) + 1
        for slot, n in sorted(occupancy.items()):
            cap = self.capacity.get(slot)
            if cap is not None and n > int(cap):
                return slot
        return None

    def apply(self, items):
        for i in items:
            pid, dest = int(i["playerId"]), int(i["toLineupSlotId"])
            if (pid, dest) in self.swallow:
                continue
            self.players[pid] = dataclasses.replace(
                self.players[pid], current_slot=dest)


class _WorldRead(_FakeRead):
    """Reads straight out of a :class:`_World`, so read-backs are honest."""

    def __init__(self, world, settings):
        super().__init__(world.entries())
        self.world = world
        self._settings = settings

    def roster(self, team_id=None, scoring_period=None):
        return self.world.entries()

    def league_settings(self):
        return self._settings


class _WorldClient(_CapturingClient):
    """Enforces the slot caps the way ESPN does, including silently."""

    def __init__(self, world):
        super().__init__()
        self.world = world

    def post(self, url, content=None, headers=None, cookies=None):
        body = json.loads(content.decode("utf-8"))
        self.bodies.append(body)
        items = body.get("items") or []
        over = self.world.would_overfill(items)
        if over is not None:
            msg = "Too many players in the %s slot (maximum %d)" % (
                ids.slot_name(over), self.world.capacity[over])
            return _Resp(
                {"messages": [msg],
                 "details": [{"message": msg,
                              "type": "TRAN_ROSTER_SLOT_LIMIT_EXCEEDED"}]},
                status=409,
            )
        self.world.apply(items)
        # ESPN echoes every item back, honored or not. See _unhonored.
        return _Resp({"id": "tx", "status": "EXECUTED", "items": items})


class _FakeReadWithSettings(_FakeRead):
    """Replays whatever ``client`` accepted, so a read-back tells the truth."""

    def __init__(self, roster, settings, client=None):
        super().__init__(roster, client=client)
        self._settings = settings

    def league_settings(self):
        return self._settings


class TestEffectiveSlotCapacity(unittest.TestCase):
    """ESPN's BE count is roster-size bookkeeping, not a cap on the bench."""

    COUNTS = {0: 1, 1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1, 11: 3, 12: 3, 13: 3}

    def test_bench_opens_up_to_the_active_roster(self):
        eff = ids.effective_slot_capacity(self.COUNTS)
        self.assertEqual(eff[ids.BENCH_SLOT], 13)
        self.assertEqual(
            eff[ids.BENCH_SLOT], ids.active_roster_cap(self.COUNTS)
        )

    def test_ir_is_a_real_cap_and_is_left_alone(self):
        """ESPN enforces IR size *and* eligibility; it is not bookkeeping."""
        self.assertEqual(
            ids.effective_slot_capacity(self.COUNTS)[ids.IR_SLOT], 3
        )

    def test_starting_slots_are_untouched(self):
        eff = ids.effective_slot_capacity(self.COUNTS)
        for slot in (0, 1, 2, 3, 4, 5, 6, 11):
            self.assertEqual(eff[slot], self.COUNTS[slot], slot)

    def test_a_bench_absent_from_the_counts_still_exists(self):
        """A league that sends no BE row can still bench; it is not zero."""
        eff = ids.effective_slot_capacity({11: 10, 13: 3})
        self.assertEqual(eff[ids.BENCH_SLOT], 10)


class TestSlotLimitFallback(unittest.TestCase):
    """A refused packet must not cost the whole day's lineup."""

    def _writer(self, refusals=1, message=None):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        http = _SlotLimitClient(refusals, message)
        settings = _settings(lineup_slot_counts={PG: 1, C: 1, UTIL: 1,
                                                 BE: 2, IR: 1})
        roster = [
            _player(1, "Guard One", PG, eligible=(PG, UTIL, BE)),
            _player(2, "Center One", C, eligible=(C, UTIL, BE)),
            _player(3, "Bench Guy", BE, eligible=(PG, C, UTIL, BE)),
            _player(4, "Bench Two", BE, eligible=(PG, C, UTIL, BE)),
        ]
        w = EspnWrite(cfg, http,
                      _FakeReadWithSettings(roster, settings, client=http),
                      shadow_mode=False)
        return w, http, roster

    def test_the_target_is_still_written_after_a_slot_limit_refusal(self):
        w, http, _ = self._writer()
        # Guard One to the bench, Bench Guy into the PG slot he vacates.
        result = w.set_lineup({1: BE, 2: C, 3: PG, 4: UTIL}, scoring_period=5)
        self.assertTrue(result.ok)
        self.assertGreater(len(http.bodies), 1)
        # Every step after the refusal moves somebody somewhere.
        for body in http.bodies[1:]:
            self.assertTrue(body["items"])

    def test_no_step_fills_a_slot_that_was_occupied_when_it_was_sent(self):
        w, http, roster = self._writer()
        w.set_lineup({1: BE, 2: C, 3: PG, 4: UTIL}, scoring_period=5)
        state = {p.player_id: p.current_slot for p in roster}
        # BE is the roster-size figure, not a limit on how many may sit, so
        # the bench is only bounded by the active roster (PG+C+UTIL+BE = 5).
        # Starting slots are the ones a step must never overfill.
        caps = {PG: 1, C: 1, UTIL: 1, BE: 5, IR: 1}
        for body in http.bodies[1:]:
            occupancy = {}
            for slot in state.values():
                occupancy[slot] = occupancy.get(slot, 0) + 1
            for item in body["items"]:
                dest = item["toLineupSlotId"]
                self.assertLess(
                    occupancy.get(dest, 0), caps[dest],
                    "step fills %s, already holding %d"
                    % (dest, occupancy.get(dest, 0)),
                )
                # And the from-slot is the live one, not the original.
                self.assertEqual(item["fromLineupSlotId"],
                                 state[item["playerId"]])
            for item in body["items"]:
                state[item["playerId"]] = item["toLineupSlotId"]

    def test_the_steps_add_up_to_the_target(self):
        w, http, roster = self._writer()
        target = {1: BE, 2: C, 3: PG, 4: UTIL}
        w.set_lineup(target, scoring_period=5)
        state = {p.player_id: p.current_slot for p in roster}
        for body in http.bodies[1:]:
            for item in body["items"]:
                state[item["playerId"]] = item["toLineupSlotId"]
        self.assertEqual(state, target)

    def test_a_refusal_that_is_not_a_slot_limit_is_not_retried(self):
        w, http, _ = self._writer(
            message="Guard One is lineup-locked for this scoring period")
        with self.assertRaises(read.EspnError):
            w.set_lineup({1: BE, 2: C, 3: PG, 4: UTIL}, scoring_period=5)
        self.assertEqual(len(http.bodies), 1)

    def test_a_step_that_also_fails_says_what_landed_and_what_did_not(self):
        w, http, _ = self._writer(refusals=99)
        with self.assertRaises(read.EspnError) as caught:
            w.set_lineup({1: BE, 2: C, 3: PG, 4: UTIL}, scoring_period=5)
        msg = str(caught.exception)
        self.assertIn("part-applied", msg)
        self.assertIn("Guard One", msg)

    def test_shadow_mode_never_reaches_the_fallback(self):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        http = _SlotLimitClient(refusals=99)
        w = EspnWrite(cfg, http, _FakeRead(ROSTER), shadow_mode=True)
        result = w.set_lineup({1: UTIL, 2: BE, 3: BE}, scoring_period=5)
        self.assertTrue(result.shadow)
        self.assertEqual(http.bodies, [])


class TestSlotLimitRecognition(unittest.TestCase):

    def test_the_machine_readable_type_is_enough(self):
        from espn.write import _is_slot_limit_rejection
        self.assertTrue(_is_slot_limit_rejection(
            Exception("ESPN rejected LINEUP (409): ... "
                      "'type': 'TRAN_ROSTER_SLOT_LIMIT_EXCEEDED'")))

    def test_the_english_is_enough_on_its_own(self):
        from espn.write import _is_slot_limit_rejection
        self.assertTrue(_is_slot_limit_rejection(
            Exception("ESPN rejected LINEUP (409): "
                      "Too many players in the UTIL slot (maximum 4)")))

    def test_an_unrelated_refusal_is_not_matched(self):
        from espn.write import _is_slot_limit_rejection
        self.assertFalse(_is_slot_limit_rejection(
            Exception("ESPN rejected LINEUP (409): Keyonte George is already "
                      "in the IR slot")))




# ---------------------------------------------------------------------------
# The two reads the status page added, both probed against a live league on
# 2026-10-24. Each test below is a thing the obvious implementation gets wrong.
# ---------------------------------------------------------------------------


def _day_entry(pid, name, slot, *, stats=(), locked=False, pro_team=2,
               on_team=7):
    return {
        "playerId": pid,
        "lineupSlotId": slot,
        "playerPoolEntry": {
            "status": "ONTEAM",
            "onTeamId": on_team,
            "lineupLocked": locked,
            # The field a page must *not* read for a day's score. See below.
            "appliedStatTotal": 29.5,
            "player": {
                "id": pid,
                "fullName": name,
                "proTeamId": pro_team,
                "eligibleSlots": [slot, UTIL, BE],
                "injuryStatus": "ACTIVE",
                "stats": list(stats),
            },
        },
    }


def _stat(period, applied, *, source=0, split=5):
    return {
        "scoringPeriodId": period,
        "statSourceId": source,
        "statSplitTypeId": split,
        "appliedTotal": applied,
    }


class _DayClient:
    """Answers ``mRoster`` for several teams, and records the query it got."""

    def __init__(self, teams):
        self.teams = teams
        self.params = None

    def get(self, url, params=None, headers=None):
        self.params = list(params or [])
        return _Resp({"teams": self.teams})

    def post(self, *a, **k):
        raise AssertionError("read path must not POST")


def _day_reader(teams):
    cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}", season=2027)
    return EspnRead(cfg, _DayClient(teams))


class TestDayRosterWire(unittest.TestCase):
    """``day_rosters`` -- the lineup *as it stood*, and that day's points.

    Probed on 2026-10-24: the same request for period 4 and period 5 returned
    different ``lineupSlotId`` values for the same players, and period 4 came
    back with every player locked. So rewinding is real, and the page can show
    a day already played.
    """

    def test_the_requested_period_is_sent(self):
        r = _day_reader([{"id": 7, "roster": {"entries": []}}])
        r.day_rosters(5)
        self.assertIn(("scoringPeriodId", "5"), r.http.params)

    def test_the_days_points_come_from_the_split_row_not_the_running_total(self):
        """``appliedStatTotal`` is a trap and this is the whole test.

        ESPN populates it even for a period with no games played, carrying the
        *previous* day's number -- 29.5 on the live probe, for a player who had
        not tipped off. A page built on it reports last night's scores as
        today's, every morning, and looks right while doing it.
        """
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Played", 0, stats=[_stat(5, 31.5)]),
            _day_entry(2, "Not yet", 1, stats=[_stat(4, 42.0)]),
        ]}}]
        rows = {d.player.name: d.points for d in _day_reader(teams).day_rosters(5)[7]}
        self.assertEqual(rows["Played"], 31.5)
        self.assertIsNone(rows["Not yet"])

    def test_a_zero_is_a_score_and_not_an_absence(self):
        """He played and scored nothing. That is not the same as a dash."""
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Blanked", 0, stats=[_stat(5, 0.0)]),
        ]}}]
        rows = _day_reader(teams).day_rosters(5)[7]
        self.assertEqual(rows[0].points, 0.0)
        self.assertIsNotNone(rows[0].points)

    def test_a_projection_row_for_the_same_day_is_not_the_score(self):
        """``statSourceId`` 1 is ESPN's projection and would read as fact."""
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Projected only", 0,
                       stats=[_stat(5, 38.0, source=1)]),
        ]}}]
        self.assertIsNone(_day_reader(teams).day_rosters(5)[7][0].points)

    def test_a_season_split_for_the_same_day_is_not_the_score(self):
        """Split 0 is the season total and is 2900 points, not tonight's 31."""
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Season total", 0, stats=[_stat(5, 2917.5, split=0)]),
        ]}}]
        self.assertIsNone(_day_reader(teams).day_rosters(5)[7][0].points)

    def test_every_team_comes_back_from_one_request(self):
        """A head-to-head costs one request, which is why the page can afford it."""
        teams = [
            {"id": 7, "roster": {"entries": [_day_entry(1, "Mine", 0)]}},
            {"id": 6, "roster": {"entries": [
                _day_entry(2, "Theirs", 0, on_team=6)]}},
        ]
        got = _day_reader(teams).day_rosters(5)
        self.assertEqual(sorted(got), [6, 7])

    def test_team_ids_filters_without_a_second_request(self):
        teams = [
            {"id": 7, "roster": {"entries": [_day_entry(1, "Mine", 0)]}},
            {"id": 6, "roster": {"entries": [
                _day_entry(2, "Theirs", 0, on_team=6)]}},
        ]
        r = _day_reader(teams)
        self.assertEqual(list(r.day_rosters(5, team_ids=[7])), [7])

    def test_a_departed_player_is_excluded_here_too(self):
        """Same ghost as ``roster``: he lingers in ``entries`` with his slot."""
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Still here", 0),
            _day_entry(2, "Dropped", 1, on_team=0),
        ]}}]
        rows = _day_reader(teams).day_rosters(5)[7]
        self.assertEqual([d.player.name for d in rows], ["Still here"])

    def test_the_lock_flag_survives(self):
        """What stops the Team page offering to move a man whose game started."""
        teams = [{"id": 7, "roster": {"entries": [
            _day_entry(1, "Tipped off", 0, locked=True),
        ]}}]
        self.assertTrue(_day_reader(teams).day_rosters(5)[7][0].player.lineup_locked)


class _ScheduleClient:
    def __init__(self, pro_teams):
        self.pro_teams = pro_teams

    def get(self, url, params=None, headers=None):
        return _Resp({"settings": {"proTeams": self.pro_teams}})

    def post(self, *a, **k):
        raise AssertionError("read path must not POST")


class TestProGamesWire(unittest.TestCase):
    """``pro_games_by_period`` -- who, when, and which side.

    The payload shape is from the live probe: ``awayProTeamId``,
    ``homeProTeamId``, ``date`` in epoch milliseconds, ``startTimeTBD``.
    """

    GAME = {"awayProTeamId": 11, "homeProTeamId": 3,
            "date": 1792627200000, "scoringPeriodId": 2}

    def _read(self):
        teams = [
            {"id": 3, "proGamesByScoringPeriod": {"2": [dict(self.GAME)]}},
            {"id": 11, "proGamesByScoringPeriod": {"2": [dict(self.GAME)]}},
        ]
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        return EspnRead(cfg, _ScheduleClient(teams)).pro_games_by_period()

    def test_both_sides_are_indexed_so_no_pairing_is_needed(self):
        games = self._read()[2]
        self.assertEqual(sorted(games), [3, 11])

    def test_the_side_is_read_from_which_team_the_entry_is_under(self):
        games = self._read()[2]
        self.assertTrue(games[3].home)
        self.assertFalse(games[11].home)

    def test_each_side_names_the_other_as_the_opponent(self):
        games = self._read()[2]
        self.assertEqual(games[3].opponent_id, 11)
        self.assertEqual(games[11].opponent_id, 3)

    def test_the_tipoff_is_a_utc_instant_from_epoch_milliseconds(self):
        when = self._read()[2][3].tipoff_utc
        self.assertEqual(when.tzinfo, timezone.utc)
        self.assertEqual(int(when.timestamp() * 1000), self.GAME["date"])

    def test_a_game_with_no_time_yet_is_dated_none_and_flagged(self):
        teams = [{"id": 3, "proGamesByScoringPeriod": {"2": [
            {"awayProTeamId": 11, "homeProTeamId": 3, "startTimeTBD": True},
        ]}}]
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        game = EspnRead(cfg, _ScheduleClient(teams)).pro_games_by_period()[2][3]
        self.assertIsNone(game.tipoff_utc)
        self.assertTrue(game.time_tbd)


class _CountingScheduleClient(_ScheduleClient):
    def __init__(self, pro_teams):
        super().__init__(pro_teams)
        self.gets = 0

    def get(self, url, params=None, headers=None):
        self.gets += 1
        return super().get(url, params, headers)


class TestProSchedulePayloadIsFetchedOnce(unittest.TestCase):
    """Three parses of one response, not three responses.

    It is several megabytes and season-static, and three methods want
    different things out of it: a date per period, a game count per team, and
    the games themselves. Fetching it per caller showed up as three identical
    lines in the log the first time the status page was opened.
    """

    def _reader(self):
        teams = [{"id": 3, "abbrev": "X", "proGamesByScoringPeriod": {"2": [
            {"awayProTeamId": 11, "homeProTeamId": 3, "date": 1792627200000},
        ]}}]
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        return EspnRead(cfg, _CountingScheduleClient(teams))

    def test_all_three_parsers_share_one_request(self):
        r = self._reader()
        r.scoring_period_dates()
        r.pro_team_scoring_periods()
        r.pro_games_by_period()
        self.assertEqual(r.http.gets, 1)

    def test_each_parser_still_answers_its_own_question(self):
        r = self._reader()
        self.assertEqual(r.pro_team_scoring_periods()[3], {2: 1})
        self.assertEqual(r.pro_games_by_period()[2][3].opponent_id, 11)
        self.assertIn(2, r.scoring_period_dates())


class TestMatchupOutcomeWire(unittest.TestCase):
    """``winner`` is HOME/AWAY, which means nothing without knowing our side.

    This is the only place that knows it, so this is the only place that can
    normalize it. Probed on 2026-10-26: one live league won week 1 from the
    away side (``winner: AWAY``) and the other lost it from the away side
    (``winner: HOME``), which is exactly the pair that a naive reading gets
    backwards for one of them.
    """

    def _read(self, *, winner, my_side):
        them = "away" if my_side == "home" else "home"
        match = {"matchupPeriodId": 1, "winner": winner,
                 my_side: _side(7, points=1190.0),
                 them: _side(6, points=1221.5)}
        reader, _ = _score_reader([match])
        return reader.matchup_score(matchup_period=1)

    def test_winning_from_the_home_side(self):
        self.assertEqual(self._read(winner="HOME", my_side="home").outcome, "WIN")

    def test_winning_from_the_away_side(self):
        self.assertEqual(self._read(winner="AWAY", my_side="away").outcome, "WIN")

    def test_losing_from_the_away_side(self):
        self.assertEqual(self._read(winner="HOME", my_side="away").outcome, "LOSS")

    def test_losing_from_the_home_side(self):
        self.assertEqual(self._read(winner="AWAY", my_side="home").outcome, "LOSS")

    def test_a_week_still_running_has_no_outcome_and_is_not_final(self):
        score = self._read(winner="UNDECIDED", my_side="home")
        self.assertEqual(score.outcome, "")
        self.assertFalse(score.final)

    def test_a_decided_week_is_final(self):
        self.assertTrue(self._read(winner="HOME", my_side="home").final)

    def test_a_missing_winner_field_is_undecided_rather_than_a_loss(self):
        match = {"matchupPeriodId": 1,
                 "home": _side(7, points=10.0), "away": _side(6, points=5.0)}
        reader, _ = _score_reader([match])
        self.assertEqual(reader.matchup_score(matchup_period=1).outcome, "")


class TestMatchupByPeriodWire(unittest.TestCase):
    """``pointsByScoringPeriod`` -- the week day by day, free with the totals.

    Keyed by ``scoringPeriodId`` as strings, ``null`` for a week that has not
    started, partial for one in progress. A missing key is "not played yet"
    and must not read as zero, the same distinction the per-player scores
    make.
    """

    def _read(self, mine, theirs=None):
        match = {"matchupPeriodId": 1,
                 "home": _side(7, points=1190.0, by_period=mine),
                 "away": _side(6, points=1221.5, by_period=theirs)}
        reader, _ = _score_reader([match])
        return reader.matchup_score(matchup_period=1)

    def test_the_keys_become_integers(self):
        score = self._read({"1": 45.0, "2": 317.5})
        self.assertEqual(score.my_by_period, {1: 45.0, 2: 317.5})

    def test_both_sides_are_read(self):
        score = self._read({"1": 45.0}, {"1": 52.0})
        self.assertEqual(score.opp_by_period, {1: 52.0})

    def test_a_week_that_has_not_started_is_empty_not_missing(self):
        score = self._read(None)
        self.assertEqual(score.my_by_period, {})

    def test_a_null_day_is_dropped_rather_than_read_as_zero(self):
        """Nothing played and nothing scored are different answers."""
        score = self._read({"1": 45.0, "2": None})
        self.assertEqual(score.my_by_period, {1: 45.0})
        self.assertNotIn(2, score.my_by_period)

    def test_a_genuine_zero_is_kept(self):
        self.assertEqual(self._read({"7": 0.0}).my_by_period, {7: 0.0})

    def test_an_unparseable_day_is_skipped_and_the_rest_survive(self):
        score = self._read({"1": 45.0, "oops": "nope"})
        self.assertEqual(score.my_by_period, {1: 45.0})


class TestEntryInjuryStatusGatesIR(unittest.TestCase):
    """The roster entry's ``injuryStatus`` is not the player's.

    Regression for 2026-11-09. ``player.injuryStatus`` said OUT and slot 13 was
    offered, so the optimizer planned ``UTIL -> IR`` to free a seat. The
    *entry* said ``FUTURE_TO_IR``: ESPN had queued him for IR in a later period
    and discarded the move with an HTTP 200, so the seat never opened and the
    paired fill overflowed UTIL. ESPN rejected the whole transaction.
    """

    @staticmethod
    def _entry(entry_status, *, slot=11, player_status="OUT"):
        return {
            "playerId": 4433627,
            "lineupSlotId": slot,
            "injuryStatus": entry_status,
            "playerPoolEntry": {
                "id": 4433627,
                "player": {
                    "id": 4433627,
                    "fullName": "Test Player",
                    "injuryStatus": player_status,
                    "injured": True,
                    "proTeamId": 26,
                    "eligibleSlots": [0, 1, 5, 7, 8, 11, 12, 13],
                },
            },
        }

    def test_future_to_ir_is_not_ir_eligible(self):
        e = read._parse_entry(self._entry("FUTURE_TO_IR"))
        self.assertEqual(e.injury_status, "OUT")
        self.assertIn(13, e.eligible_slots)
        self.assertFalse(
            e.ir_eligible,
            "an entry queued FUTURE_TO_IR must not be offered to the IR "
            "planner -- ESPN discards the move without reporting an error",
        )

    def test_normal_entry_that_is_out_stays_ir_eligible(self):
        """The leave-him-parked path must not regress.

        Players already on IR read NORMAL here -- verified live against Trey
        Murphy III and Jaren Jackson Jr., both OUT and both on IR.
        """
        e = read._parse_entry(self._entry("NORMAL", slot=13))
        self.assertTrue(e.ir_eligible)

    def test_a_missing_entry_status_is_treated_as_normal(self):
        raw = self._entry("NORMAL")
        del raw["injuryStatus"]
        self.assertTrue(read._parse_entry(raw).ir_eligible)

    # -- the other direction: FUTURE_FROM_IR -------------------------------
    #
    # Regression for 2026-11-11. The 2026-11-09 fix above gates moves *to* IR.
    # The mirror case is a player already on IR whose *activation* ESPN has
    # queued for a later period: it discards ``IR -> <slot>`` just as quietly.
    # Live, the rebalance after an IR activation sent
    # ``George IR->SG; Rollins SG->BE``, ESPN applied only the second, and the
    # SG slot stood empty through a game night while the write reported 200.

    def test_future_from_ir_pins_the_player_to_ir(self):
        e = read._parse_entry(self._entry("FUTURE_FROM_IR", slot=13,
                                          player_status="DAY_TO_DAY"))
        self.assertEqual(13, e.current_slot)
        self.assertTrue(
            e.lineup_locked,
            "a player ESPN will not activate this period must be pinned, or "
            "the optimizer plans a lineup around a vacancy that never appears",
        )

    def test_future_from_ir_off_ir_does_not_pin(self):
        """The flag only means anything while he is sitting on IR."""
        e = read._parse_entry(self._entry("FUTURE_FROM_IR", slot=12))
        self.assertFalse(e.lineup_locked)

    def test_a_normal_player_on_ir_is_not_pinned(self):
        """Activating off IR is the ordinary case and must stay available."""
        e = read._parse_entry(self._entry("NORMAL", slot=13))
        self.assertFalse(e.lineup_locked)

    def test_espns_own_lock_still_pins(self):
        raw = self._entry("NORMAL", slot=11)
        raw["playerPoolEntry"]["lineupLocked"] = True
        self.assertTrue(read._parse_entry(raw).lineup_locked)

    def test_any_other_pending_ir_state_is_also_refused(self):
        for state in ("TO_IR", "FROM_IR", "RETURNING_FROM_IR", "future_to_ir"):
            with self.subTest(state=state):
                self.assertFalse(read._parse_entry(self._entry(state)).ir_eligible)

    def test_a_healthy_player_is_never_ir_eligible_regardless(self):
        e = read._parse_entry(self._entry("NORMAL", player_status="ACTIVE"))
        self.assertFalse(e.ir_eligible)


if __name__ == "__main__":
    unittest.main()


class TestSilentlyRefusedItems(unittest.TestCase):
    """ESPN can take a 200 and quietly not do one of the items.

    Replays the real failure of 2026-11-10 and 2026-11-11. Dynassty's target
    was ``Murphy SG->IR; George UTIL->SG; Smith BE->UTIL``. ESPN would not
    honor the IR move -- it returned 200 and recorded it as ``SG -> SG`` -- so
    Murphy never left SG, and George's move into SG made two players in a
    one-deep slot. ESPN's ``Too many players in the SG slot (maximum 1)`` was
    arithmetically correct the whole time; the fiction was ours.
    """

    MURPHY, GEORGE, SMITH, SHEAD = 1, 2, 3, 4
    CAPS = {PG: 1, SG: 1, UTIL: 1,
            BE: 9, IR: 3}

    def _writer(self, swallow=()):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        roster = [
            _player(self.MURPHY, "Trey Murphy III", SG,
                    eligible=(SG, UTIL, BE, IR),
                    injury_status="OUT", ir_eligible=True),
            _player(self.GEORGE, "Keyonte George", UTIL,
                    eligible=(SG, UTIL, BE)),
            _player(self.SMITH, "Jalen Smith", BE,
                    eligible=(UTIL, BE)),
            _player(self.SHEAD, "Jamal Shead", PG,
                    eligible=(PG, BE)),
        ]
        world = _World(roster, self.CAPS, swallow=swallow)
        http = _WorldClient(world)
        settings = _settings(lineup_slot_counts=self.CAPS)
        w = EspnWrite(cfg, http, _WorldRead(world, settings), shadow_mode=False)
        return w, http, world

    TARGET = {MURPHY: IR, GEORGE: SG,
              SMITH: UTIL, SHEAD: PG}

    def test_the_whole_target_lands_when_espn_honors_everything(self):
        w, _, world = self._writer()
        result = w.set_lineup(dict(self.TARGET), scoring_period=23)
        self.assertTrue(result.ok)
        self.assertEqual((), tuple(result.unhonored))
        self.assertEqual(
            {p.player_id: p.current_slot for p in world.entries()},
            dict(self.TARGET),
        )

    def _refused_ir(self):
        """ESPN swallows Murphy's moves to IR, from anywhere. As it did."""
        return self._writer(swallow=((self.MURPHY, IR),))

    def test_the_rest_of_the_lineup_still_lands(self):
        w, _, world = self._refused_ir()
        result = w.set_lineup(dict(self.TARGET), scoring_period=23)

        # It must not raise. Before the read-back the retry believed its own
        # first step and sent George into an SG that Murphy still held, which
        # died with a part-applied lineup and no lineup change at all.
        self.assertTrue(result.ok)
        slots = {p.player_id: p.current_slot for p in world.entries()}

        # Murphy could not reach IR, so he is benched -- not left starting.
        self.assertEqual(BE, slots[self.MURPHY])
        # And the two moves that were waiting on his slot both land.
        self.assertEqual(SG, slots[self.GEORGE])
        self.assertEqual(UTIL, slots[self.SMITH])
        self.assertEqual(PG, slots[self.SHEAD])

    def test_the_refusal_is_reported_once(self):
        w, _, _ = self._refused_ir()
        result = w.set_lineup(dict(self.TARGET), scoring_period=23)
        self.assertEqual([self.MURPHY],
                         [int(i["playerId"]) for i in result.unhonored])
        self.assertEqual(IR, int(result.unhonored[0]["toLineupSlotId"]))
        self.assertEqual(SG, int(result.unhonored[0]["actualLineupSlotId"]))

    def test_the_lineup_left_behind_is_legal(self):
        w, _, world = self._refused_ir()
        w.set_lineup(dict(self.TARGET), scoring_period=23)
        occupancy = {}
        for p in world.entries():
            occupancy[p.current_slot] = occupancy.get(p.current_slot, 0) + 1
        for slot, n in occupancy.items():
            self.assertLessEqual(
                n, self.CAPS[slot],
                "slot %s left holding %d" % (ids.slot_name(slot), n))

    def test_the_doomed_move_is_not_retried_forever(self):
        w, http, _ = self._refused_ir()
        w.set_lineup(dict(self.TARGET), scoring_period=23)
        to_ir = [
            b for b in http.bodies
            for i in b.get("items") or []
            if int(i["playerId"]) == self.MURPHY and int(i["toLineupSlotId"]) == IR
        ]
        # Once inside the opening packet, once alone in the retry. After the
        # read-back shows it did not take, it is abandoned rather than resent.
        self.assertLessEqual(len(to_ir), 2, "the refused IR move was resent")

    def test_a_refusal_with_nowhere_to_fall_back_to_stops_cleanly(self):
        # ESPN swallows George's move to the bench. There is no second-best
        # slot to aim a bench move at, so the pair is simply unreachable --
        # and because nobody vacated a starting slot, nothing is left empty.
        w, _, world = self._writer(swallow=((self.GEORGE, BE),))
        result = w.set_lineup(
            {self.MURPHY: SG, self.GEORGE: BE, self.SMITH: UTIL,
             self.SHEAD: PG},
            scoring_period=23,
        )
        self.assertTrue(result.ok)
        self.assertEqual([self.GEORGE],
                         [int(i["playerId"]) for i in result.unhonored])
        slots = {p.player_id: p.current_slot for p in world.entries()}
        # George stayed where ESPN insists, and Smith was not sent in behind
        # him to overflow the slot.
        self.assertEqual(UTIL, slots[self.GEORGE])
        self.assertEqual(BE, slots[self.SMITH])

    def test_an_empty_starting_slot_is_never_silent(self):
        """The 2026-11-11 SG hole: a dropped item left a slot scoring zero.

        ``George IR->SG`` was discarded and the ``Rollins SG->BE`` paired with
        it was not, so SG stood empty through a game night and the write
        reported success. Modelled here as a refused fill of SG whose partner
        vacate went through.
        """
        w, _, world = self._writer(swallow=((self.GEORGE, SG),))
        # George was to take SG while Murphy leaves it for the bench.
        target = {self.MURPHY: BE, self.GEORGE: SG,
                  self.SMITH: UTIL, self.SHEAD: PG}
        with self.assertRaises(EspnError) as caught:
            w.set_lineup(target, scoring_period=23)
        self.assertIn("SG", str(caught.exception))
        self.assertIn("empty", str(caught.exception))
        self.assertIn("Keyonte George", str(caught.exception))
        # And it really is empty -- the alarm is not crying wolf.
        occupied = {p.current_slot for p in world.entries()}
        self.assertNotIn(SG, occupied)


class TestAnEmptySlotTheSolverChoseIsNotDamage(unittest.TestCase):
    """2026-12-02, Chairman's Fantasy, and 2026-11-25 in Dynassty before it.

    The empty-starting-slot alarm measured occupancy against the league's slot
    table, so it could not tell a hole ESPN had torn from a seat the solver
    deliberately left empty. On a thin slate the second is ordinary: a slot
    whose only eligible bodies are a man who is Out and a man with no game
    scores zero whoever sits in it, and starting one of them spends a game
    against the weekly cap for nothing.

    Live on 2026-12-02: ``Towns C->IR`` came back 200 and was silently
    discarded, G stood empty because Immanuel Quickley was Out on IR and
    Keyonte George had no game, and a correct lineup was reported as a failed
    write with a traceback and a push.

    The alarm also sits *before* the refused-IR branch, so firing it threw away
    the one recovery that case has: Towns stayed in a scoring slot he was
    holding for nothing, when he should have been benched.
    """

    TOWNS, SHEAD, FILLER = 1, 4, 5
    #: SG is a real starting slot that nobody on this roster occupies and the
    #: target never names -- the 2026-12-02 G.
    CAPS = {PG: 1, SG: 1, UTIL: 1, BE: 3, IR: 1}

    def _writer(self, swallow=()):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        roster = [
            _player(self.TOWNS, "Karl-Anthony Towns", PG,
                    eligible=(PG, UTIL, BE, IR),
                    injury_status="OUT", ir_eligible=True),
            _player(self.SHEAD, "Jamal Shead", UTIL, eligible=(UTIL, BE)),
            _player(self.FILLER, "Brice Sensabaugh", BE, eligible=(BE,)),
        ]
        world = _World(roster, self.CAPS, swallow=swallow)
        http = _WorldClient(world)
        settings = _settings(lineup_slot_counts=self.CAPS)
        w = EspnWrite(cfg, http, _WorldRead(world, settings), shadow_mode=False)
        return w, http, world

    #: Towns to IR; nobody is asked for SG, because nobody could fill it.
    TARGET = {TOWNS: IR, SHEAD: UTIL, FILLER: BE}

    def test_a_slot_the_target_never_asked_for_raises_no_alarm(self):
        w, _, _ = self._writer(swallow=((self.TOWNS, IR),))
        # Before the fix this raised: "ESPN silently dropped 1 lineup item(s)
        # ... and that has left SG empty."
        result = w.set_lineup(dict(self.TARGET), scoring_period=23)
        self.assertTrue(result.ok)

    def test_the_refusal_is_still_reported(self):
        """Not raising is not the same as not saying anything."""
        w, _, _ = self._writer(swallow=((self.TOWNS, IR),))
        result = w.set_lineup(dict(self.TARGET), scoring_period=23)
        self.assertEqual([self.TOWNS],
                         [int(i["playerId"]) for i in result.unhonored])

    def test_the_man_espn_would_not_put_on_ir_is_benched(self):
        """The recovery the false alarm used to pre-empt.

        He is Out, so the solver did not want him on the floor. ESPN will not
        take him on IR, and the bench is the next-best place that it will.
        """
        w, _, world = self._writer(swallow=((self.TOWNS, IR),))
        w.set_lineup(dict(self.TARGET), scoring_period=23)
        slots = {p.player_id: p.current_slot for p in world.entries()}
        self.assertEqual(BE, slots[self.TOWNS],
                         "Towns was left holding a scoring slot for nothing")

    def test_the_slot_nobody_could_fill_is_left_alone(self):
        """No warm body is conjured into it to satisfy the slot table."""
        w, _, world = self._writer(swallow=((self.TOWNS, IR),))
        w.set_lineup(dict(self.TARGET), scoring_period=23)
        self.assertNotIn(SG, {p.current_slot for p in world.entries()})


class TestWhatTheEmptySlotAlarmMeasuresAgainst(unittest.TestCase):
    """The three readings of occupancy, decided directly.

    ``_empty_starting_slots`` is the whole of the judgment, so it is worth
    pinning apart from the write paths that call it.
    """

    SETTINGS = _settings(lineup_slot_counts={PG: 1, SG: 1, UTIL: 1,
                                             BE: 3, IR: 1})

    @staticmethod
    def _empty(after, intent):
        return EspnWrite._empty_starting_slots(
            after, TestWhatTheEmptySlotAlarmMeasuresAgainst.SETTINGS, intent)

    def test_a_seat_the_target_asked_for_and_did_not_get_is_damage(self):
        """The 2026-11-11 hole: somebody was meant to be in SG and is not."""
        after = [_player(1, "A", BE), _player(2, "B", UTIL)]
        self.assertEqual([SG], self._empty(after, {1: SG, 2: UTIL}))

    def test_a_seat_the_target_never_asked_for_is_a_choice(self):
        after = [_player(1, "A", BE), _player(2, "B", UTIL)]
        self.assertEqual([], self._empty(after, {1: BE, 2: UTIL}))

    def test_a_player_the_target_does_not_name_keeps_his_slot(self):
        """A partial target must not read as "wanted nowhere"."""
        after = [_player(1, "A", PG), _player(2, "B", UTIL)]
        self.assertEqual([], self._empty(after, {2: UTIL}))

    def test_the_league_slot_table_is_still_the_ceiling(self):
        """A target over-assigning a slot is a different bug, caught earlier."""
        after = [_player(1, "A", BE), _player(2, "B", BE)]
        self.assertEqual([PG], self._empty(after, {1: PG, 2: PG}))


class _EjectingClient(_CapturingClient):
    """ESPN rejects a packet *and* fixes the roster on its way to rejecting it.

    Models 2026-11-30 in Dynassty. Zach Edey was parked on IR with his
    designation improved to DAY_TO_DAY, which no longer qualifies him for it.
    The lineup packet touched the roster, ESPN ejected him from IR into the
    first open seat -- UTIL -- and *then* rejected the whole transaction with
    ``Too many players in the UTIL slot``, because the seat it had just taken
    was the one the packet had freed for somebody else.

    The 409 is therefore not evidence that nothing happened. That is the whole
    point of the fixture: a fake that refuses without mutating cannot
    distinguish a retry planned from a fresh read from one planned from the
    pre-write snapshot, and it was that gap the bug lived in.
    """

    def __init__(self, world, ejected, to_slot):
        super().__init__()
        self.world = world
        self.ejected = int(ejected)
        self.to_slot = int(to_slot)
        self.refused = False

    def post(self, url, content=None, headers=None, cookies=None):
        body = json.loads(content.decode("utf-8"))
        self.bodies.append(body)
        items = body.get("items") or []
        if not self.refused:
            self.refused = True
            # The ejection lands even though the transaction does not.
            self.world.players[self.ejected] = dataclasses.replace(
                self.world.players[self.ejected], current_slot=self.to_slot,
            )
            msg = "Too many players in the UTIL slot (maximum 1)"
            return _Resp(
                {"messages": [msg],
                 "details": [{"message": msg,
                              "type": "TRAN_ROSTER_SLOT_LIMIT_EXCEEDED"}]},
                status=409,
            )
        # ESPN drops an item whose ``from`` slot no longer matches the roster,
        # answering 200 and echoing it back. This is what punished the stale
        # snapshot: every item the retry sent for Edey said ``from: IR``.
        honored = [
            i for i in items
            if int(self.world.players[int(i["playerId"])].current_slot)
            == int(i["fromLineupSlotId"])
        ]
        self.world.apply(honored)
        return _Resp({"id": "tx", "status": "EXECUTED", "items": items})


class _SerialEjectingClient(_CapturingClient):
    """ESPN ejects players from IR one transaction at a time, refusing each.

    The generalisation of :class:`_EjectingClient`, and the shape of
    2026-12-03. Two men sat on IR with designations that no longer qualified
    them. ESPN moves such a player the next time anything touches the roster,
    into the first seat he is eligible for, and it does so *while* processing
    the transaction it then refuses -- so clearing two of them takes two
    refusals, not one. A fake that ejects only once cannot tell a retry that
    re-reads from one that gives up at the first step.

    ``ejections`` is ``[(player, slot, slot_name), ...]``, consumed in order.
    """

    def __init__(self, world, ejections):
        super().__init__()
        self.world = world
        self.ejections = list(ejections)

    def post(self, url, content=None, headers=None, cookies=None):
        body = json.loads(content.decode("utf-8"))
        self.bodies.append(body)
        items = body.get("items") or []
        if self.ejections:
            pid, slot, name = self.ejections.pop(0)
            self.world.players[int(pid)] = dataclasses.replace(
                self.world.players[int(pid)], current_slot=int(slot),
            )
            msg = "Too many players in the %s slot (maximum 1)" % name
            return _Resp(
                {"messages": [msg],
                 "details": [{"message": msg,
                              "type": "TRAN_ROSTER_SLOT_LIMIT_EXCEEDED"}]},
                status=409,
            )
        honored = [
            i for i in items
            if int(self.world.players[int(i["playerId"])].current_slot)
            == int(i["fromLineupSlotId"])
        ]
        self.world.apply(honored)
        return _Resp({"id": "tx", "status": "EXECUTED", "items": items})


class TestASlotLimitMidSequenceIsNotTheEndOfTheSequence(unittest.TestCase):
    """2026-12-03, Chairman's Fantasy. The whole write landed nothing.

    Karl-Anthony Towns and Immanuel Quickley were both parked on IR and both
    had improved to DAY_TO_DAY, so neither still qualified for it. The plan
    asked for ``Towns IR->C; Quickley IR->BE; Bey SF->BE; George BE->G``. ESPN
    put an ejected man into G -- empty, and the seat the step was filling with
    Keyonte George -- and refused with ``Too many players in the G slot``.

    The stepwise loop treated any refusal as fatal, so step one raised with
    *nothing written*: on a three-game slate, two players who had a game that
    night stayed on the bench while five slots held players who did not.

    A slot limit at a step cannot mean the plan is wrong. ``plan_lineup_steps``
    only ever fills a slot the roster ESPN just reported shows as empty, so
    overflowing one means the roster moved under us -- which is a reason to
    re-read, exactly as the 409 on the way *into* the stepwise path already
    does.
    """

    TOWNS, QUICKLEY, BEY, GEORGE, ROLLINS = 1, 2, 3, 4, 5
    CAP = {PG: 1, G: 1, C: 1, BE: 4, IR: 2}

    def _world(self):
        return _World([
            _player(self.TOWNS, "Karl-Anthony Towns", IR,
                    eligible=(C, BE, IR)),
            _player(self.QUICKLEY, "Immanuel Quickley", IR,
                    eligible=(PG, G, BE, IR)),
            _player(self.BEY, "Saddiq Bey", C, eligible=(C, BE)),
            _player(self.GEORGE, "Keyonte George", BE, eligible=(G, BE)),
            _player(self.ROLLINS, "Ryan Rollins", PG, eligible=(PG, BE)),
        ], self.CAP)

    def _writer(self, world, ejections):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        settings = _settings(lineup_slot_counts=dict(self.CAP))
        http = _SerialEjectingClient(world, ejections)
        return EspnWrite(cfg, http, _WorldRead(world, settings),
                         shadow_mode=False), http

    #: Clear both men off IR and get George into the G slot.
    TARGET = {TOWNS: C, QUICKLEY: BE, BEY: BE, GEORGE: G, ROLLINS: PG}

    #: Two refusals: ESPN takes G on the opening packet and, having been asked
    #: again, takes a bench seat on the first step.
    ELECTIONS = ((QUICKLEY, G, "G"), (TOWNS, BE, "BE"))

    def test_the_write_is_not_abandoned_at_step_one(self):
        world = self._world()
        w, _ = self._writer(world, self.ELECTIONS)
        result = w.set_lineup(dict(self.TARGET), scoring_period=5)
        self.assertTrue(result.ok)

    def test_the_man_with_a_game_reaches_the_starting_slot(self):
        """The consequence the owner felt: George sat on the bench."""
        world = self._world()
        w, _ = self._writer(world, self.ELECTIONS)
        w.set_lineup(dict(self.TARGET), scoring_period=5)
        slots = {p.player_id: int(p.current_slot) for p in world.entries()}
        self.assertEqual(G, slots[self.GEORGE],
                         "George never reached G; the slot scores zero")

    def test_nobody_is_left_on_an_ir_slot_he_no_longer_qualifies_for(self):
        world = self._world()
        w, _ = self._writer(world, self.ELECTIONS)
        w.set_lineup(dict(self.TARGET), scoring_period=5)
        slots = {p.player_id: int(p.current_slot) for p in world.entries()}
        self.assertNotEqual(IR, slots[self.TOWNS])
        self.assertNotEqual(IR, slots[self.QUICKLEY])

    def test_the_lineup_left_behind_is_legal(self):
        world = self._world()
        w, _ = self._writer(world, self.ELECTIONS)
        w.set_lineup(dict(self.TARGET), scoring_period=5)
        occupancy = {}
        for p in world.entries():
            occupancy[int(p.current_slot)] = occupancy.get(
                int(p.current_slot), 0) + 1
        for slot, n in occupancy.items():
            self.assertLessEqual(n, self.CAP[slot],
                                 "slot %s holds %d" % (ids.slot_name(slot), n))

    def test_a_refusal_with_an_unchanged_roster_still_stops(self):
        """Re-planning from a roster that did not move sends the same step.

        The budget is not the only guard: a slot limit ESPN raises without
        touching anything is a disagreement re-reading cannot settle, so it
        must still be reported rather than retried in a circle.
        """
        world = self._world()

        class _Stubborn(_CapturingClient):
            def post(self, url, content=None, headers=None, cookies=None):
                self.bodies.append(json.loads(content.decode("utf-8")))
                msg = "Too many players in the G slot (maximum 1)"
                return _Resp(
                    {"messages": [msg],
                     "details": [{"message": msg,
                                  "type": "TRAN_ROSTER_SLOT_LIMIT_EXCEEDED"}]},
                    status=409,
                )

        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        settings = _settings(lineup_slot_counts=dict(self.CAP))
        http = _Stubborn()
        w = EspnWrite(cfg, http, _WorldRead(world, settings),
                      shadow_mode=False)
        with self.assertRaises(EspnError):
            w.set_lineup(dict(self.TARGET), scoring_period=5)
        self.assertLessEqual(
            len(http.bodies), 6,
            "a refusal that changes nothing was retried in a circle")


class TestARejectedPacketMayHaveMovedSomebody(unittest.TestCase):
    """A 409 is not proof the roster is as we last read it.

    The retry used to run from the pre-write snapshot. On 2026-11-30 that cost
    a game: the plan believed Edey was still on IR, so every item it sent for
    him carried ``from: IR``, ESPN discarded them with a 200, and the step
    planner -- ordering the batch around a UTIL seat it thought was about to
    open -- gave up with "no safe order exists" and left G empty for the day.
    """

    CAP = {G: 1, UTIL: 1, BE: 5, IR: 1}

    def _world(self):
        roster = [
            _player(1, "George", G, eligible=(G, UTIL, BE)),
            _player(2, "Poeltl", UTIL, eligible=(UTIL, BE)),
            _player(3, "Edey", IR, eligible=(UTIL, BE, IR)),
            _player(4, "Burries", BE, eligible=(G, UTIL, BE)),
            _player(5, "Whitmore", BE, eligible=(UTIL, BE)),
        ]
        return _World(roster, self.CAP)

    def _writer(self, world):
        cfg = EspnConfig(league_id=1, team_id=7, espn_s2="s2", swid="{X}",
                         season=2027)
        settings = _settings(lineup_slot_counts=dict(self.CAP))
        http = _EjectingClient(world, ejected=3, to_slot=UTIL)
        return EspnWrite(cfg, http, _WorldRead(world, settings),
                         shadow_mode=False), http

    TARGET = {1: BE, 2: BE, 3: BE, 4: G, 5: UTIL}

    def test_the_retry_plans_from_where_espn_says_the_player_is(self):
        world = self._world()
        w, http = self._writer(world)
        w.set_lineup(dict(self.TARGET), scoring_period=5)
        # Every item sent for the ejected player after the refusal must carry
        # the slot ESPN moved him to, not the one we last read.
        after = [b for b in http.bodies[1:]]
        sent = [int(i["fromLineupSlotId"])
                for b in after for i in (b.get("items") or [])
                if int(i["playerId"]) == 3]
        self.assertTrue(sent, "the retry never addressed the ejected player")
        self.assertNotIn(IR, sent, "retry still thinks he is on IR")
        self.assertEqual(set(sent), {UTIL})

    def test_the_starting_slot_does_not_end_the_day_empty(self):
        """The consequence the owner actually felt."""
        world = self._world()
        w, _ = self._writer(world)
        try:
            w.set_lineup(dict(self.TARGET), scoring_period=5)
        except EspnError:
            pass  # a part-applied write still must not leave G empty
        slots = {p.player_id: int(p.current_slot)
                 for p in world.entries()}
        self.assertEqual(slots[4], G, "G left empty; Burries never arrived")

    def test_the_whole_target_is_reached(self):
        world = self._world()
        w, _ = self._writer(world)
        result = w.set_lineup(dict(self.TARGET), scoring_period=5)
        slots = {p.player_id: int(p.current_slot) for p in world.entries()}
        self.assertEqual(slots, dict(self.TARGET))
        self.assertTrue(result.ok)
