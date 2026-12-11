"""Entrypoint. Scheduler, action listener, ingress status page.

Modes:
    python3 /app/main.py --discover   one-shot league discovery, exits
    python3 /app/main.py --once       one pipeline run, exits
    python3 /app/main.py              daemon: scheduled runs + approval loop

Startup order is deliberate. Config, then ESPN auth, then HA reachability, then
the scheduler. Each of those is a thing that can be wrong in a way the user must
be told about, and finding out at 09:00 is worse than finding out at boot.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import logging
import signal
import sys
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)
from zoneinfo import ZoneInfo

import config as appconfig
import discover as discovery
import judge as judge_mod
import pipeline
import sweep as sweep_mod
import usage as usage_mod
from espn import bio as bio_mod
from espn import ids
from espn.read import EspnAuthError, EspnError, EspnRead, make_client
from espn.write import EspnWrite
import ha.bridge as bridge_mod
from ha.bridge import Action, ActionEvent, HaBridge
from sources.defense import Defense, TeamDefense
from sources.espn_injuries import EspnInjuries
from solve import absence as absence_mod
from solve import addrop as addrop_mod
from solve import budget as budget_mod
from solve import outlook as outlook_mod
from solve import projections as projections_mod
from solve import value as value_mod
from solve.calendar import SeasonCalendar, game_days_for
from state import Store

log = logging.getLogger("autopilot")

#: How long one fetch of ESPN's injuries page is reused. Short because the
#: page is the late-breaking input -- a player ruled out at 6:40pm for a 7pm
#: tip is exactly the case this source exists to catch -- and long enough that
#: every league in a single run cycle shares one request.
INJURY_NOTE_TTL = timedelta(minutes=15)

#: How long a fitted opponent-defence table is good for. Team defence moves
#: over weeks -- the measured year-over-year correlation of the effect is about
#: 0.55, so a week-old fit is indistinguishable from a fresh one -- and fitting
#: costs a 25 MB public fetch. See :mod:`sources.defense`.
DEFENSE_TTL = timedelta(days=7)

#: How late a missed daily run may be and still be worth doing on startup.
#: The run's job is to seat today's lineup before tip-off, and the earliest NBA
#: tip-off is seven hours after the 09:00 fire (the reasoning is written out in
#: ``solve/addrop``). Six hours therefore still leaves an hour of margin, while
#: anything later would be planning into slots ESPN is about to lock -- at which
#: point not running is the better of the two wrong answers.
CATCHUP_GRACE = timedelta(hours=6)

#: Candidates one run will put in front of the add/drop reviewer, per league.
#: Separate from ``addrop_max_moves``, which caps the swaps that reach the user:
#: a blocked swap is not a move, so it must not spend the move budget, or a run
#: whose three best candidates are all vetoed stops with nothing to show while a
#: fourth the reviewer would have approved sits unexamined. This is the bound on
#: the other side -- the reviewer costs a request and several seconds each time,
#: so a league where everything is rightly refused must not loop the pool.
#:
#: Blocking all five is a legitimate outcome and not an error. It is the reason
#: the reviewer exists.
MAX_ADDROP_REVIEWS = 5

#: How many drops to offer the reviewer for one IR activation before giving up.
#: Lower than ``MAX_ADDROP_REVIEWS`` because the candidates are taken
#: cheapest-first: by the fourth the man leaving is worth enough that declining
#: is the right answer anyway, and the gain gate usually ends the loop before
#: this does.
MAX_IR_REVIEWS = 3

#: Distinguishes "not built yet" from "built, and the answer was None". Without
#: it a failed calendar build would be retried on every league of every run,
#: which means re-downloading a multi-megabyte season document to get the same
#: failure.
_UNSET = object()


def _ulid() -> str:
    """Lexicographically sortable run id.

    Sortable matters: run ids are embedded in notification action ids, so
    ordering them tells you which of two stale notifications is newer without
    a database lookup.
    """
    try:
        from ulid import ULID

        return str(ULID())
    except Exception:  # noqa: BLE001 - ulid is optional at dev time
        return datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")


def _redact_host(url: str) -> str:
    """``https://abc123.ui.nabu.casa`` -> ``https://***.ui.nabu.casa``.

    Keeps everything diagnostically useful -- the scheme, and whether this is
    Nabu Casa or a self-hosted domain -- and drops the one label that is
    effectively a secret: the first, which is where the random part lives in
    both ``abc123.ui.nabu.casa`` and ``ha.example.com``.

    Three labels is the threshold. An apex domain has no subdomain to hide, so
    redacting ``example.com`` into ``***.com`` would destroy the useful half of
    a string that was not sensitive to begin with.

    A bare IPv4 address is replaced whole. Dropping only its first octet would
    satisfy the label rule while still publishing most of a network address,
    which is the opposite of the point.
    """
    try:
        if "://" in url:
            scheme, _, rest = url.partition("://")
            prefix = scheme + "://"
        else:
            prefix, rest = "", url
        host, slash, path = rest.partition("/")
        hostname, colon, port = host.partition(":")
        labels = hostname.split(".")
        if len(labels) == 4 and all(l.isdigit() for l in labels):
            labels = ["***"]
        elif len(labels) >= 3:
            labels[0] = "***"
        return "%s%s%s%s%s%s" % (
            prefix, ".".join(labels), colon, port, slash, path,
        )
    except Exception:  # noqa: BLE001 - a log line must never raise
        return "<unparseable>"


def join_injuries(
    players: Sequence[Any], injuries: Optional[Any]
) -> Dict[int, Any]:
    """``player_id -> InjuryNote`` for whoever is on the page.

    Factored out of :meth:`Autopilot._availability_overrides` because there are
    now two consumers wanting different things from the same join: that method
    wants the normalized bucket, and the add/drop review wants the reporter's
    actual words. Doing the id-then-name lookup twice would be two chances to
    drift apart on which players matched, which is the sort of disagreement
    that only shows up as a swap being judged on a report about someone else.

    A module-level function rather than a method because it needs nothing from
    the instance -- and because ``tests/test_espn_injuries.py`` calls
    ``_availability_overrides`` unbound, with ``None`` for ``self``.

    Takes any sequence of players rather than the roster specifically, since
    the review has to ask about a free agent too.
    """
    if injuries is None:
        return {}
    payload = injuries.payload or {}
    by_id = payload.get("by_athlete_id") or {}
    by_name = payload.get("by_name") or {}
    from sources.crosswalk import normalize_name

    out: Dict[int, Any] = {}
    for entry in players:
        note = by_id.get(str(entry.player_id))
        if note is None:
            note = by_name.get(normalize_name(entry.name))
        if note is not None:
            out[int(entry.player_id)] = note
    return out


def _ordinal(n: int) -> str:
    """``2 -> "second"``. For prose on an approval card, nothing else."""
    return {1: "first", 2: "second", 3: "third", 4: "fourth",
            5: "fifth"}.get(n, "%dth" % n)


def _starts_today(
    work: "LineupWork", roster: Sequence[Any], scoring_period: int
) -> Optional[int]:
    """Games today's lineup will spend against the weekly cap.

    A game counts when a player is in a *starting* slot and his NBA team plays
    on this scoring period -- the same two conditions ESPN counts under, which
    is what makes "used + today" the number the owner is actually asking for
    when he wants to know where the week stands after tonight.

    Measured against ``plan.target`` -- the lineup about to be written -- not
    against the one ESPN currently has, because by the time anyone reads the
    page the write has happened. Falls back to the current lineup when there is
    no plan, which is the aborted-run case: wrong to show nothing there, since
    whatever ESPN has set is exactly what will play.

    ``None`` when there is no pro schedule to check against; the page then says
    nothing rather than implying a quiet night.
    """
    if not work.schedule:
        return None
    slots = (dict(work.plan.target) if work.plan is not None
             else {int(e.player_id): int(e.current_slot) for e in roster})
    teams = {int(e.player_id): int(e.pro_team_id or 0) for e in roster}
    return sum(
        1 for pid, slot in slots.items()
        if ids.is_starting_slot(int(slot))
        and (work.schedule.get(teams.get(int(pid), 0)) or {}).get(
            int(scoring_period))
    )


def _after_lineup(roster: Sequence[Any], plan: Any) -> List[Any]:
    """The roster with the slots the lineup write just put on it.

    The add/drop layer runs second, against the roster read at the top of the
    run, and by then those slots are a lie. Most of the lie is harmless --
    which bench a man sits on does not change whether he can be dropped -- but
    one part of it is not: **IR is not an active roster spot**, so a player the
    lineup just activated has consumed one, and ``ids.active_roster_use``
    counting his old IR slot reports room that is gone.

    That is a real failure and not a hypothetical one. On 2026-10-28 the lineup
    brought AJ Dybantsa off IR at 09:36:01; two seconds later add/drop counted
    12 of 13 and offered Toumani Camara into the open spot; forty minutes later
    the approval hit ``_preflight_add_drop`` and ESPN's own count said 13 of
    13. Both leagues, same run, same cause.

    A pure function returning a new list, for the reason given in
    :func:`_apply_swap`: the roster read at the top of the run is what the rest
    of the run believes it is holding.
    """
    target = getattr(plan, "target", None) or {}
    out = []
    for entry in roster:
        slot = target.get(entry.player_id, target.get(int(entry.player_id)))
        out.append(entry if slot is None
                   else dataclasses.replace(entry, current_slot=int(slot)))
    return out


def _either_way_active(roster, plan):
    """The roster read back after a *refused* write, pessimistic about IR.

    A refusal leaves two accounts of where everybody is and no way to tell
    which one will hold: ESPN's, read back just now, and the plan's, which
    the next sweep will try again -- and which the rebalance after an
    approved add applies *immediately*, before the second add of the same
    batch is priced. Neither is the truth, so this takes the worse of the
    two. A player counts against the active roster if **either** account has
    him off IR.

    Only IR matters here. ``ids.active_roster_use`` counts bench occupancy,
    so which active slot a man sits in does not change the count; whether he
    sits on IR does.

    2026-12-03, Chairman's Fantasy. The 09:34 lineup write was refused on a
    slot limit, so add/drop re-read the roster -- correctly, and that part
    worked -- and found 11 of 13 active spots in use, Towns and Quickley both
    parked on IR. It offered two pickups with nothing going out. At 09:58 the
    first approval added Scoot Henderson, and the rebalance that follows an
    add wrote the very lineup that had been refused that morning, bringing
    Towns off IR into C. Three seconds later the second approval reached
    ``_preflight_add_drop`` at 13 of 13 and lost Toumani Camara. Re-reading
    fixed the stale half of this. It could not fix the half where the spot is
    occupied in waiting by a man the plan is about to activate.

    A pure function returning a new list, as :func:`_after_lineup` is and for
    the same reason.
    """
    target = getattr(plan, "target", None) or {}
    out = []
    for entry in roster:
        want = target.get(entry.player_id, target.get(int(entry.player_id)))
        if want is None:
            out.append(entry)
            continue
        want, here = int(want), int(entry.current_slot)
        # ESPN has him active and the plan wants him on IR: believe ESPN.
        # This is the 2026-11-30 Edey ejection seen from the other side -- a
        # plan that puts a man on IR whom ESPN has already taken off it is a
        # plan ESPN has refused once today.
        out.append(entry if want == ids.IR_SLOT and here != ids.IR_SLOT
                   else dataclasses.replace(entry, current_slot=want))
    return out


def _swap_label(decision: Any) -> str:
    """What to call this move in a note, a log line and a notification title.

    One function because it was three, and the three disagreed: an IR
    activation has no ``add``, so two of them read it off the wrong attribute
    and the third called it "the acquisition" -- a title that names neither the
    player coming back nor the player leaving, on the only move in the app that
    gives a player away.
    """
    back = getattr(decision, "activating", None)
    if back is not None:
        return "%s off IR%s" % (
            back.name,
            " for %s" % decision.drop.name if decision.drop is not None else "",
        )
    if decision.add is None:
        return decision.drop.name if decision.drop is not None else "nothing"
    if decision.drop is not None:
        return "%s for %s" % (decision.add.name, decision.drop.name)
    return decision.add.name


def _apply_swap(
    roster: Sequence[Any], pool: Sequence[Any], decision: Any
) -> Tuple[List[Any], List[Any]]:
    """The roster and pool as they would be if ``decision`` went through.

    So that a run offering several swaps prices the second against the first.
    Without it every attempt sees the same weakest player and the same best
    free agent, and the run proposes three different pickups all paired with
    the same man going out -- three cards, one of which can be approved.

    The acquisition lands on the **bench**, which is where ESPN puts one and is
    also what keeps the slot arithmetic honest: ``ids.active_roster_use``
    counts bench occupancy, so a drop-plus-add leaves the count where it was
    and an add into an open spot raises it by one, exactly as on ESPN. The
    lineup that eventually starts him is not this layer's business -- that is
    the rebalance after the write (ADR-020).

    A pure function returning new lists. Mutating the caller's roster would
    make the real one, read from ESPN at the top of the run, diverge from what
    the rest of the run thinks it is holding.
    """
    drop_id = (
        int(decision.drop.player_id) if decision.drop is not None else None
    )
    add_id = (
        int(decision.add.player_id) if decision.add is not None else None
    )
    # An IR activation has no add: nothing comes in off the pool, and what
    # changes besides the drop is that the returnee stops being on IR and
    # starts occupying a bench spot. Modelling only the drop would leave the
    # spot we just paid for looking free, and the next decision in the same
    # run would spend it again on somebody else.
    back_id = (
        int(decision.activating.player_id)
        if getattr(decision, "activating", None) is not None
        else None
    )
    next_roster = [
        dataclasses.replace(e, current_slot=ids.BENCH_SLOT)
        if back_id is not None and int(e.player_id) == back_id
        else e
        for e in roster
        if drop_id is None or int(e.player_id) != drop_id
    ]
    if add_id is None:
        return next_roster, list(pool)
    for entry in pool:
        if int(entry.player_id) == add_id:
            next_roster.append(
                dataclasses.replace(entry, current_slot=ids.BENCH_SLOT)
            )
            break
    return next_roster, [e for e in pool if int(e.player_id) != add_id]


@dataclasses.dataclass(frozen=True)
class LineupWork:
    """Everything between a roster read and a validated lineup plan.

    One object rather than a long tuple because there are now two callers that
    need the whole chain -- the scheduled run, and the rebalance that happens
    the moment an acquisition lands -- and the chain is the part that must not
    drift. ``plan_lineup`` takes eight arguments that each change the answer; two
    call sites assembling them by hand is two sets of eight chances to compute a
    different lineup for the same roster and never notice, because both would
    look like valid lineups.

    ``plan`` is ``None`` when ESPN projected nobody at all. That is not a
    failure to plan, it is a refusal: every value would be zero, so the
    "optimal" lineup would be whatever the tie-breaks happened to emit, and
    writing that is worse than leaving yesterday's lineup alone. The caller
    decides what to say about it, because the scheduled run and the rebalance
    owe the user different sentences.
    """

    plan: Optional["pipeline.LineupPlan"]
    projections: Mapping[int, Any]
    availability: Mapping[int, float]
    #: Rostered players ESPN gave no usable projection for. Excluded from the
    #: lineup rather than valued at zero -- see ``solve/projections.py``.
    skipped: Sequence[Any]
    #: ``player_id -> (bucket, label)`` from the injuries page.
    overrides: Mapping[int, Tuple[str, str]]
    injuries: Optional[Any]
    cal: Optional[SeasonCalendar]
    matchup_period: int
    schedule: Mapping[int, Mapping[int, int]]
    games_used: Optional[Any]
    notes: Tuple[str, ...]
    #: Only the sources *this* chain consulted. The run-level `"espn": "ok"`
    #: belongs to the caller, which is the thing that read the league at all.
    sources_used: Mapping[str, str]
    sources_missing: Mapping[str, str]


class League:
    """One league's read/write pair, plus the label used in notifications.

    Leagues share the HTTP client (same cookie, same hosts, and httpx pools
    connections), the store and the HA bridge. They share nothing else: the
    optimizer, the games-played budget and the roster are all league-local,
    and every proposal names its league because a notification reading only
    "drop Smith" is unactionable when two teams are in play.
    """

    def __init__(self, ref: appconfig.LeagueRef, cfg: appconfig.Config,
                 http: Any, store: Store) -> None:
        self.ref = ref
        self.name = ref.display()
        self.espn = cfg.espn(ref)
        self.read = EspnRead(self.espn, http)
        self.write = EspnWrite(
            self.espn,
            http,
            self.read,
            journal=store,
            shadow_mode=cfg.shadow_mode,
            never_drop=cfg.never_drop,
            max_faab_bid=cfg.max_faab_bid,
        )

    def __repr__(self) -> str:
        return "<League %d team=%d>" % (self.ref.league_id, self.ref.team_id)


class Autopilot:
    def __init__(self, cfg: appconfig.Config) -> None:
        self.cfg = cfg
        self.tz = ZoneInfo(cfg.timezone)
        self.store = Store(cfg.db_path)
        # One client across leagues: identical credentials and hosts, so a
        # second client would buy nothing but a second connection pool.
        self.http = make_client(cfg.espn(cfg.leagues[0]))
        self.leagues = [League(ref, cfg, self.http, self.store)
                        for ref in cfg.leagues]
        self.ha = HaBridge(
            notify_device=cfg.ha_notify_device,
            owner_user_id=cfg.ha_owner_user_id,
            todo_entity=cfg.ha_todo_entity,
        )
        # Season-scoped, league-independent, and expensive to fetch. See
        # :meth:`season_calendar`.
        self._calendar: Any = _UNSET
        self._schedule: Optional[Dict[int, Dict[int, int]]] = None
        #: The running scheduler, so one-shot sweep jobs can be added and
        #: replaced while the daemon runs. ``None`` outside ``serve`` -- a
        #: ``--once`` run has no scheduler and installs no sweeps.
        self._sched: Any = None
        #: The same payload kept whole, for the status page. See
        #: :meth:`pro_games`.
        self._pro_games: Optional[Mapping[int, Mapping[int, Any]]] = None
        # League-independent but *not* season-scoped: injuries move hourly, so
        # this one carries a TTL rather than living for the process. See
        # :meth:`injury_notes`.
        self._injuries: Any = None
        self._injuries_at: Optional[datetime] = None
        # Keyed by scoring-coefficient fingerprint, not by league: the fit is a
        # function of the coefficients alone, so leagues that score alike share
        # one entry. See :meth:`team_defense`.
        self._defense: Dict[str, TeamDefense] = {}
        # ``None`` means no review gate. Built from the presence of a key
        # rather than from a separate on/off switch, so there is one fact to
        # get right instead of two that can contradict each other -- a key
        # with the switch off, or a switch on with no key, would both need a
        # behaviour nobody could predict from the Configuration tab.
        #: Age and draft slot for the two men in a swap, looked up only in a
        #: keeper league. An attribute rather than a direct call so a test can
        #: answer it without a network, the same seam ``judge`` is.
        self.bio_source = bio_mod.fetch_many

        self.judge: Optional[judge_mod.AddDropJudge] = None
        if cfg.anthropic_api_key:
            self.judge = judge_mod.AddDropJudge(
                cfg.anthropic_api_key, model=cfg.ai_judge_model
            )
            log.info(
                "add/drop review is on (%s): every proposed swap is checked "
                "before you see it, and one that cannot be checked is not "
                "shown", cfg.ai_judge_model,
            )
        else:
            log.info(
                "add/drop review is off: no anthropic_api_key is set, so swaps "
                "are proposed on their points case alone"
            )

    def league_for_run(self, run_id: str) -> Optional[League]:
        """Map a stored run back to its league, to execute an approved tap.

        A tap carries only a run id, so this is the step that decides whose
        roster a move lands on. It returns ``None`` rather than defaulting to
        the first league: writing to the wrong league is precisely what the
        ownership check exists to prevent, and a silent fallback would route
        around that check instead of tripping it.
        """
        row = self.store.db.execute(
            "SELECT league_id FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None or row["league_id"] is None:
            log.error("run %s has no league recorded; refusing to execute", run_id)
            return None
        for lg in self.leagues:
            if lg.ref.league_id == int(row["league_id"]):
                return lg
        log.error(
            "run %s belongs to league %s, which is no longer configured; "
            "refusing to execute", run_id, row["league_id"],
        )
        return None

    # -- preflight at boot -------------------------------------------------

    def startup_checks(self) -> bool:
        ok = True
        #: Leagues ESPN would not answer for *right now*. Kept apart from
        #: ``ok`` because the two deserve opposite answers: a league we cannot
        #: reach is a reason to retry, and a league we must not write to is a
        #: reason to stop. Conflating them is what kept the add-on down after
        #: a reboot -- see the summary at the end of this method.
        unreachable: List[int] = []
        log.info("config: %s", json.dumps(self.cfg.redacted(), default=str))
        # Also the deploy canary for the read-back change: it prints on every
        # start, so one glance at the log after a rebuild says which image is
        # running. See docs/DEPLOY.md on why version numbers cannot serve.
        log.info(
            "espn.write: lineup writes are verified by reading the roster back; "
            "a 200 from ESPN is not taken as proof that an item was applied"
        )
        log.info(
            "solve: the bench is sized by the active roster, not by ESPN's BE "
            "count; a player priced below lambda is benched even when BE is "
            "nominally full, so a games-played cap can always be respected"
        )
        log.info(
            "solve: p_play now reads realized availability -- games actually "
            "played in the last fifteen days against a full slate -- and takes "
            "the worse of that and the injury designation, so a player who has "
            "not played is no longer priced on his preseason projection"
        )
        log.info(
            "write: a slot-limit 409 now re-reads the roster before the "
            "stepwise retry; ESPN can move a player (an IR ejection, say) "
            "while refusing the packet, and a retry planned from the "
            "pre-write snapshot addresses him where he no longer is"
        )
        log.info(
            "addrop: a refused lineup write now means the roster is unknown "
            "rather than unchanged -- add/drop re-reads it from ESPN before "
            "pricing anything, and declines the run's swaps outright if that "
            "read fails, so an open roster spot ESPN has already filled can "
            "no longer produce a pickup with nothing going out"
        )
        log.info(
            "ha.bridge: the notification deep link now resolves from either "
            "side of the event loop; it was looked up with asyncio.run, which "
            "refuses to run inside a running loop, so the first notification "
            "sent from the approval loop lost the link for every one after it"
        )
        log.info(
            "write: the empty-starting-slot alarm now measures against the "
            "solver's target rather than the league slot table, so a slot left "
            "empty on purpose -- nobody eligible with a game worth starting -- "
            "is no longer reported as a failed write, and the refused-IR "
            "recovery behind it is no longer pre-empted"
        )
        log.info(
            "write: a slot limit refused mid-retry now re-reads and re-plans "
            "instead of abandoning the write; the step planner only fills "
            "slots ESPN just reported empty, so overflowing one means the "
            "roster moved under us and clearing two men off IR takes two "
            "refusals, not one"
        )
        log.info(
            "addrop: after a refused lineup write an active spot now counts "
            "as taken when either ESPN or the refused plan has the man off "
            "IR, so a seat held in waiting by a player the plan is about to "
            "activate is no longer offered as a free pickup"
        )
        log.info(
            "addrop: a recovered player still sitting on IR blocks every add "
            "at ESPN (TRAN_ROSTER_ADD_IR_VIOLATION), so the run no longer "
            "reads the pool or offers a pickup while one is there, and the "
            "preflight names him instead of letting the tap return a 409"
        )
        log.info(
            "addrop: a frozen roster now reaches you instead of the status "
            "page: the reviewer is told that an ineligible man on IR blocks "
            "every add, and if it still refuses every drop the cheapest one "
            "comes back as an approval card carrying its objection"
        )
        log.info(
            "addrop: who leaves is ranked on what he is worth to keep -- per "
            "game, not points over the days left -- so a man whose NBA team "
            "has finished the week is no longer the cheapest drop on the "
            "roster; and the drop is checked against both sides' projected "
            "final before it is offered"
        )
        log.info(
            "boot: a league ESPN will not answer for is no longer a reason to "
            "refuse to schedule -- a cold start races the network, and exiting "
            "1 left the add-on stopped until somebody pressed Start; a league "
            "we must not write to still stops the boot, and a league that "
            "fails its run now notifies instead of only reaching the log"
        )
        log.info(
            "addrop: a man stuck on IR is now always proposed as a move, "
            "never declined for being worth no more than the drop he costs: "
            "the roster is frozen until he leaves the slot, so the only "
            "question is who goes, and per-game quality breaks the tie once "
            "the week's horizon is spent"
        )

        for lg in self.leagues:
            try:
                settings = lg.read.league_settings()
                log.info(
                    "ESPN OK: [%d] %s, %s, scoring period %d",
                    lg.ref.league_id,
                    settings.name,
                    settings.scoring_type,
                    settings.current_scoring_period,
                )
            except EspnAuthError as exc:
                # One cookie serves every league, so an auth failure is global.
                # Say it once and stop rather than repeating it per league.
                log.error("ESPN auth failed: %s", exc)
                self._notify_problem(
                    "ESPN cookie expired",
                    "Autopilot cannot reach your leagues. Re-copy espn_s2 from "
                    "your browser and update the app configuration.",
                )
                return False
            except EspnError as exc:
                # Deliberately not fatal, and not ``ok = False``. This branch
                # catches "the network is not up yet" as readily as "the
                # league id is wrong", and the cost of treating the first as
                # the second was the add-on staying dead until a human pressed
                # Start. The ownership check below is skipped for this league
                # as a result -- which is safe, because it is defence in
                # depth: ``EspnWrite._require_ownership`` re-reads the owning
                # SWID and raises ``PreflightError`` before *every* write, so
                # a league that slipped past this loop still cannot be written
                # to by mistake.
                log.warning("league %d unreachable: %s", lg.ref.league_id, exc)
                unreachable.append(int(lg.ref.league_id))
                continue

            mine = lg.read.my_team_ids()
            if lg.ref.team_id not in mine:
                log.error(
                    "league %d: team_id %d is not owned by this SWID (owned: "
                    "%s). Refusing to run -- writing to a team you do not own "
                    "is permitted by ESPN and would be publicly attributed to "
                    "you.",
                    lg.ref.league_id,
                    lg.ref.team_id,
                    sorted(mine),
                )
                ok = False

        ext = self.ha.check_external_url()
        if ext is None:
            # Not fatal: lineup/IR autonomy needs no approval, so the app is
            # still useful. But add/drop approval cannot work, so say so.
            log.warning(
                "HA is not externally reachable. Autonomous lineup and IR moves "
                "will still run; add/drop approvals will not be actionable."
            )
        else:
            # Only the fact matters here, not the address. A Nabu Casa hostname
            # is a long random label that fronts this instance's login page,
            # and app logs get pasted into bug reports; printing the whole
            # thing on every start buys nothing the scheme and suffix don't.
            log.info("HA external access: OK (%s)", _redact_host(ext))

        stuck = self.store.stuck_writes()
        if stuck:
            log.error(
                "%d indeterminate write(s) from a previous run need "
                "reconciliation before new writes are safe: %s",
                len(stuck),
                [s["id"] for s in stuck],
            )
            ok = False

        if self.cfg.shadow_mode:
            log.warning(
                "SHADOW MODE: the full pipeline runs and notifies, but no "
                "request reaches ESPN. Turn this off once a few runs look right."
            )

        if unreachable and ok:
            # A cold boot races the network. The supervisor starts us as soon
            # as the host is up, which on a router reboot is well before WAN
            # and DNS are, so the very first ESPN read of the process is the
            # one most likely to fail -- and it is the least informative
            # failure in the app's life. Returning False here exited the
            # process with status 1; the watchdog retried, hit the same
            # not-yet-ready network, and gave up, leaving an add-on whose
            # panel said only "the app needs to be started".
            log.warning(
                "starting anyway: %d of %d league(s) were unreachable at boot "
                "(%s). A cold start races the network, so the first read of "
                "the process is the one most likely to fail. The scheduled "
                "run and the catch-up check both re-read ESPN, and a run "
                "missed while this was true is recovered rather than skipped. "
                "If it is still failing at the next run you will be notified.",
                len(unreachable), len(self.leagues), unreachable,
            )
        return ok

    def _notify_problem(self, title: str, message: str) -> None:
        try:
            self.ha.notify(title=title, message=message, tag="autopilot-problem",
                           actions=())
            self.ha.persistent_notification(title, message)
        except Exception as exc:  # noqa: BLE001
            log.error("could not deliver problem notification: %s", exc)

    # -- the daily run -----------------------------------------------------

    def run_once(self) -> List[str]:
        """Run every configured league. Returns the run ids.

        A league that throws does not stop the others. They are independent
        problems that happen to share a cookie, and skipping today's lineup in
        league B because league A's roster fetch timed out would be a cost with
        no corresponding benefit.
        """
        run_ids: List[str] = []
        failed: List[tuple] = []
        for lg in self.leagues:
            try:
                run_ids.append(self.run_league(lg))
            except EspnError as exc:
                log.error("league %s failed: %s", lg.name, exc)
                failed.append((lg.name, str(exc)))
            except Exception as exc:  # noqa: BLE001 - one league must not kill the rest
                log.exception("league %s raised", lg.name)
                failed.append((lg.name, "%s: %s" % (type(exc).__name__, exc)))

        if failed:
            # The counterpart to the boot check no longer being fatal. That
            # change is only honest if a league that keeps failing still
            # reaches you: the add-on log holds about a hundred lines, so an
            # error only ever written there is an error nobody sees. One
            # notification per run, on the shared problem tag, so a league
            # broken for a week replaces its own notice instead of stacking
            # seven of them.
            self._notify_problem(
                "Autopilot could not finish: %s"
                % ", ".join(name for name, _ in failed),
                "%s. The next sweep retries on its own. If it keeps failing, "
                "an expired espn_s2 cookie and a changed league id are the "
                "two usual causes."
                % "; ".join("%s -- %s" % (name, why) for name, why in failed),
            )
        return run_ids

    def season_calendar(self) -> Optional[SeasonCalendar]:
        """The NBA calendar, built once per process.

        Derived from the pro schedule, not from any league's settings, so it is
        the same object for every configured league -- and the payload it comes
        from is multi-megabyte, which is the practical reason it is cached
        rather than the conceptual one.
        """
        if self._calendar is _UNSET:
            try:
                dates = self.leagues[0].read.scoring_period_dates()
                self._calendar = SeasonCalendar.from_period_dates(dates)
            except EspnError as exc:
                log.error("could not build the season calendar: %s", exc)
                self._calendar = None
        return self._calendar

    def pro_schedule(self) -> Mapping[int, Mapping[int, int]]:
        """``proTeamId -> {scoringPeriod: games}``, built once per process."""
        if self._schedule is None:
            try:
                self._schedule = self.leagues[0].read.pro_team_scoring_periods()
            except EspnError as exc:
                log.error("could not read the pro schedule: %s", exc)
                self._schedule = {}
        return self._schedule

    def pro_games(self) -> Mapping[int, Mapping[int, Any]]:
        """``scoringPeriod -> {proTeamId: ProGame}``, built once per process.

        Same payload and the same reason as :meth:`pro_schedule` -- which
        counts the games this keeps whole -- so the two are deliberately two
        parses of one multi-megabyte response rather than two requests. Only
        the status page reads this one: the optimizer wants counts and nothing
        else, and a game's tipoff time is a thing to *show* a reader rather
        than a thing to decide with.
        """
        if self._pro_games is None:
            try:
                self._pro_games = self.leagues[0].read.pro_games_by_period()
            except EspnError as exc:
                log.error("could not read the pro game schedule: %s", exc)
                self._pro_games = {}
        return self._pro_games

    def injury_notes(self) -> Optional[Any]:
        """ESPN's injuries page, shared across leagues, refreshed on a TTL.

        Unlike the calendar and the pro schedule this is not season-static --
        a note can flip two hours before tip -- so caching it for the life of
        the process would mean a lineup written at 7pm acted on the morning's
        news. The TTL is short enough that every run inside one cycle shares
        one fetch and the next cycle gets fresh data.

        Returns the ``SourceResult`` or ``None``; ``None`` is a degraded run,
        not a failed one, and the caller records it in ``sources_missing``.
        """
        now = datetime.now(timezone.utc)
        if (
            self._injuries is not None
            and self._injuries_at is not None
            and now - self._injuries_at < INJURY_NOTE_TTL
        ):
            return self._injuries
        self._injuries = EspnInjuries().fetch()
        self._injuries_at = now
        return self._injuries

    @staticmethod
    def _defense_scope(settings: Any) -> str:
        """A stable fingerprint of a league's scoring coefficients."""
        items = sorted(
            (int(k), round(float(v), 4))
            for k, v in (getattr(settings, "scoring_items", {}) or {}).items()
        )
        return hashlib.sha256(
            repr(items).encode("utf-8")).hexdigest()[:16]

    def team_defense(self, lg: "League", settings: Any) -> TeamDefense:
        """The fitted opponent-defence table, from cache or freshly fitted.

        Three layers of fallback, all of which return an empty table rather
        than raising: the in-process dict, the ``defense`` row in the state DB
        (which is what makes this work at all when the add-on runs one process
        per wake-up), and finally the fetch. An empty table means every
        multiplier is exactly 1.0, which is the behaviour this app had before
        the table existed -- so a defence fit that cannot be obtained costs
        nothing but the ~0.7 points a week it was worth.
        """
        # ``getattr``, because an instance built without ``__init__`` -- which
        # is how every test in tests/ builds one, to keep a unit test off the
        # network -- has no cache dict, and the correct reading of "no cache
        # was configured" is "do not fetch 25 MB from a test", not "fetch it
        # now". Such an instance gets no opponent adjustment, by design.
        cache = getattr(self, "_defense", None)
        if cache is None:
            return TeamDefense()
        scope = self._defense_scope(settings)
        hit = cache.get(scope)
        if hit is not None:
            return hit
        cached = self.store.load_defense(scope, DEFENSE_TTL)
        if cached is not None:
            table = TeamDefense(
                team=cached["team"], centre=cached["centre"],
                seasons=cached["seasons"], games=cached["games"])
            cache[scope] = table
            return table
        coefficients = {
            int(k): float(v)
            for k, v in (getattr(settings, "scoring_items", {}) or {}).items()
        }
        if not coefficients:
            return TeamDefense()
        result = Defense(int(settings.season_id), coefficients).fetch()
        table = result.payload if result is not None else TeamDefense()
        if not table.empty:
            self.store.save_defense(
                scope, team=table.team, centre=table.centre,
                seasons=table.seasons, games=table.games)
        else:
            log.info("no opponent-defence table this run; "
                     "projections carry no opponent adjustment")
        cache[scope] = table
        return table

    def _matchup_multipliers(
        self,
        lg: "League",
        settings: Any,
        entries: Sequence[Any],
    ) -> Dict[int, float]:
        """``player_id -> opponent multiplier`` for the current scoring period.

        A player whose team has no game today is simply absent, which the
        projection layer reads as 1.0. He will be benched by the eligibility
        pass regardless, and inventing a multiplier for a game that is not
        being played would be a number with nothing behind it.
        """
        table = self.team_defense(lg, settings)
        if table.empty:
            return {}
        period = int(settings.current_scoring_period)
        games = (self.pro_games() or {}).get(period) or {}
        out: Dict[int, float] = {}
        for e in entries:
            game = games.get(int(e.pro_team_id))
            if game is None:
                continue
            m = table.multiplier(
                game.opponent_id,
                ids.CENTER_SLOT in (e.eligible_slots or frozenset()),
            )
            if m != 1.0:
                out[int(e.player_id)] = m
        return out

    def _availability_overrides(
        self, roster: Sequence[Any], injuries: Optional[Any]
    ) -> Tuple[Dict[int, Tuple[str, str]], List[str]]:
        """Build ``player_id -> (status, label)`` from the injuries page.

        The join is a plain id match: ESPN's fantasy ``playerId`` and its site
        ``athlete`` id are the same number (verified 2026-10-21 -- Mouhamed
        Gueye is 4712863 in both the fantasy player list and the injuries
        page), so this source needs no crosswalk. Players the page could not
        give an id for fall back to a normalised-name lookup, which is why
        both indexes are carried in the payload.

        This **reports** disagreement rather than resolving it. ESPN's fantasy
        ``injuryStatus`` stays the floor -- ``p_play_for`` only honours an
        override that is *worse* -- so what comes back from here is a note
        about what the beat reporters said, and the run record keeps both
        readings.
        """
        if injuries is None:
            return {}, []

        overrides: Dict[int, Tuple[str, str]] = {}
        notes: List[str] = []
        joined = join_injuries(roster, injuries)
        by_id = (injuries.payload or {}).get("by_athlete_id") or {}
        for entry in roster:
            note = joined.get(int(entry.player_id))
            if note is None:
                continue
            matched_on = "id" if str(entry.player_id) in by_id else "name"

            label = "espn-injuries" if not note.comment_matched else "espn-beat-report"
            overrides[entry.player_id] = (note.bucket, label)

            espn_status = entry.availability
            if note.bucket != espn_status:
                notes.append(
                    "%s: ESPN fantasy says %s, injuries page says %s%s"
                    % (
                        entry.name,
                        espn_status,
                        note.bucket,
                        " (%r)" % note.comment_phrase if note.comment_phrase else "",
                    )
                )
            if matched_on == "name":
                log.info(
                    "espn_injuries: matched %s by name, not id", entry.name
                )
        return overrides, notes

    def settings_now(self, lg: "League") -> Tuple[Any, Optional[str]]:
        """This league's settings, with the scoring period set to *today's*.

        The one way the rest of the app should read settings. ESPN's own
        ``latestScoringPeriod`` is right for most of the day and wrong for the
        rest of it (see :meth:`today_period`), and the field it lands in is
        read by the optimizer, the budget horizon, the games-used baseline and
        every write -- so correcting it in one place is the only way they can
        be made to agree.
        """
        settings = lg.read.league_settings()
        period, note = self.today_period(settings)
        if note:
            log.warning("league %d: %s", lg.ref.league_id, note)
            settings = dataclasses.replace(
                settings, current_scoring_period=period
            )
        return settings, note

    def today_period(self, settings: Any) -> Tuple[int, Optional[str]]:
        """The scoring period a write sent right now is addressed to.

        ESPN's ``status.latestScoringPeriod`` is the latest period it has
        *results* for, and it lags the period the league is actually in by
        most of a morning. Observed live: on 2026-10-22 the 09:00 run read
        period 2 and the 09:54 run read 3, with no NBA game having finished in
        between; the number simply rolled over around midday Eastern.

        The write service does not lag. It accepts the current period and
        rejects every other one with ``409
        TRAN_INVALID_SCORINGPERIOD_NOT_CURRENT``. So on 2026-10-23 the 09:00
        run addressed its lineup to period 3, ESPN was already in 4, and both
        leagues lost the entire day's lineup to a rejection -- the only reason
        it had not happened sooner is that the mornings before it had nothing
        to move, and a write with no items is never sent.

        The season calendar already knows which period a date is, in the same
        US Eastern the periods are keyed in, and it is checked against ESPN
        every run. So the date is the authority here and
        ``latestScoringPeriod`` is only the fallback -- used when there is no
        trustworthy calendar, or when today falls outside the season, which is
        the offseason and not a disagreement about anything.

        Returns the period and, when it is not the one ESPN reported, a note
        saying so. The note is worth keeping: a persistent disagreement in the
        other direction would mean the calendar had drifted, and this is the
        only place the two numbers are ever compared.
        """
        espn = int(settings.espn_latest_scoring_period
                   or settings.current_scoring_period)
        cal = self.season_calendar()
        if cal is None or not cal.trustworthy:
            return espn, None
        today = datetime.now(ids.GAME_DATE_TZ).date()
        period = cal.period_of(today)
        if not cal.in_season(period) or period == espn:
            return espn, None
        return period, (
            "ESPN reports scoring period %d, but %s is period %d; writing to "
            "%d, which is the one ESPN accepts" % (espn, today, period, period)
        )

    def _calendar_for(
        self, settings: Any
    ) -> Tuple[Optional[SeasonCalendar], int, List[str]]:
        """The calendar, this league's matchup period, and any complaints.

        The cross-check runs here rather than in a test because it is checking
        ESPN's behaviour, not ours. If the week convention ever changes, the
        model keeps returning plausible numbers and only this comparison
        notices; a calendar that fails it is downgraded to ``None``, which
        switches cap pricing off rather than letting it be wrong.
        """
        notes: List[str] = []
        cal = self.season_calendar()
        if cal is None:
            return None, int(settings.current_matchup_period), [
                "no season calendar: the games-played cap cannot be priced"
            ]
        # ESPN's own pair, not the corrected period -- see the note on
        # LeagueSettings.espn_latest_scoring_period.
        problem = cal.verify(
            settings.espn_latest_scoring_period or settings.current_scoring_period,
            settings.current_matchup_period,
        )
        if problem:
            log.error(
                "league %d: season calendar disagrees with ESPN -- %s. "
                "Not pricing the games-played cap this run.",
                settings.league_id, problem,
            )
            return None, int(settings.current_matchup_period), [
                "calendar cross-check failed: %s" % problem
            ]
        matchup = cal.matchup_period_of(settings.current_scoring_period)
        notes.append(cal.describe(matchup))
        return cal, matchup, notes

    def _matchup_outlook(
        self, lg, settings, matchup, *, roster, values, projections,
        horizon, schedule, notes,
    ):
        """Project both sides to the end of the matchup period.

        One extra ESPN request a run, for the number that tells a permanent
        decision whether it can afford itself. Until this existed the solver
        knew the score so far and nothing about where it was heading, so
        "we are 101 points up with two days left" and "we are 101 points down"
        were the same input to it.

        The opponent is priced through the *same* pipeline we are --
        ``build_projections`` then the league's own value model -- rather than
        off ESPN's season averages, because the two disagree by more than the
        margins being judged here. On 2026-12-07 the engine made a week
        876-846 that season averages made 925-975: the same matchup, opposite
        favourites.

        Returns ``None`` on a bye, an empty horizon, or any ESPN error. The
        callers treat that as "no opinion" and fall back to the behaviour they
        had before this existed, because a failed read must not be allowed to
        look like a comfortable lead.
        """
        if matchup is None or matchup.opp_team_id is None or not horizon:
            return None

        starting_slots = sum(
            int(n) for sl, n in settings.lineup_slot_counts.items()
            if int(n) > 0 and int(sl) not in (ids.BENCH_SLOT, ids.IR_SLOT)
        )

        def sides(entries, vals, projs):
            out = []
            for e in entries:
                # IR men cannot score for anybody, on either roster.
                if int(e.current_slot) == ids.IR_SLOT:
                    continue
                pr = projs.get(e.player_id)
                out.append(outlook_mod.Side(
                    player_id=int(e.player_id),
                    name=e.name,
                    value=float(vals.get(e.player_id, 0.0)),
                    p_play=float(pr.p_play) if pr is not None else 0.0,
                    days=tuple(game_days_for(horizon, schedule, e.pro_team_id)),
                ))
            return out

        try:
            opp_roster = lg.read.roster(team_id=int(matchup.opp_team_id))
            opp_splits = lg.read.player_projections(
                [e.player_id for e in opp_roster]
            )
            opp_projections, _, _ = projections_mod.build_projections(
                opp_roster, opp_splits, as_of=datetime.now(timezone.utc),
            )
            model = value_mod.build_value_model(settings)
            opp_values = {
                e.player_id: model.conditional_value(opp_projections[e.player_id])
                for e in opp_roster if e.player_id in opp_projections
            }
        except EspnError as exc:
            notes.append(
                "could not read %s's roster, so this run has no projected "
                "margin to weigh a drop against: %s"
                % (matchup.opp_name or "the opponent", exc)
            )
            return None

        mine = sides(roster, values, projections)
        theirs = sides(opp_roster, opp_values, opp_projections)
        return outlook_mod.MatchupOutlook(
            my_points=float(matchup.my_points),
            opp_points=float(matchup.opp_points),
            my_remaining=outlook_mod.project_remaining(
                mine, horizon=horizon, starting_slots=starting_slots),
            opp_remaining=outlook_mod.project_remaining(
                theirs, horizon=horizon, starting_slots=starting_slots),
            opp_name=matchup.opp_name or "",
            my_games_left=sum(len(p.days) for p in mine),
            opp_games_left=sum(len(p.days) for p in theirs),
        )

    def _consider_addrops(
        self,
        lg: "League",
        settings: Any,
        roster: Any,
        projections: Mapping[Any, Any],
        plan: "pipeline.LineupPlan",
        *,
        cal: Optional[SeasonCalendar],
        matchup_period: int,
        schedule: Mapping[int, Mapping[int, int]],
        injuries: Optional[Any] = None,
        matchup: Optional[Any] = None,
        lineup_written: bool = True,
    ) -> Tuple[List["addrop_mod.AddDropPlan"], List[str],
               List[Tuple["addrop_mod.AddDropPlan", str, bool]]]:
        """Price the pool and decide up to ``addrop_max_moves`` swaps. Reads only.

        ``lineup_written`` says whether ESPN took this run's lineup, and so
        what may be believed about ``roster``'s slots. True means the plan's
        target is on the roster, and it is applied here. False means nobody
        knows -- ESPN can move a player while refusing a write -- so the
        roster is re-read from ESPN, and add/drop is declined outright if that
        read fails rather than falling back to a snapshot already known to be
        suspect. It defaults to True on purpose: a caller who forgets it gets
        the post-write roster, which is right far more often than it is wrong,
        and wrong in the direction of declining a legal add rather than
        offering an illegal one.

        Returns the swaps it settled on, the notes, and the ones it turned
        down with the reason each time. The third list is *returned* rather
        than written here because this method reads and nothing else -- the
        caller holds the ``run_id`` and owns every write in a run, and that
        separation is what makes a pool fetch that fails cost nothing.

        Every read here is wrapped, because none of them is worth a run. The
        lineup has already been computed and written by the time this is called
        -- the valuable, time-critical half of the run is done -- so a pool
        fetch that fails must degrade to "no add/drop this run" and nothing
        else. That ordering is the reason this is a separate method rather than
        part of ``plan_lineup``.

        ``injuries`` is the same page the availability overrides came from, and
        it is passed in rather than re-fetched so that the review reads the
        reporting this run actually acted on. A second fetch could legitimately
        return something newer, and a reviewer shown different news from the
        model it is reviewing would be answering a different question.

        ``matchup`` is passed in for the same reason and one more: the caller
        already read it to cache the scoreboard, and reading it again here
        would be a second request for a number that cannot have changed in the
        intervening second. ``None`` means a bye, the preseason, or a failed
        read -- all of which this method already has to handle.

        Returns the swaps to offer, best first, and the notes for all of them
        including the ones that were declined or blocked. The list is empty when
        there is nothing worth doing, which is the ordinary outcome; the reason
        is always in the notes.
        """
        notes: List[str] = []
        if not settings.is_points:
            # The gain is measured in points, and in a category league there is
            # no such number. Declining is honest; converting category value
            # into a points-looking float would not be.
            notes.append(
                "add/drop not considered: this is a %s league and the swap "
                "arithmetic is in points" % settings.scoring_type
            )
            return [], notes, []

        horizon = (
            cal.remaining_periods(matchup_period, settings.current_scoring_period)
            if cal is not None and cal.trustworthy
            else []
        )
        if not horizon:
            notes.append(
                "add/drop not considered: no trustworthy horizon for matchup "
                "period %d, so a pickup's games cannot be counted"
                % matchup_period
            )
            return [], notes, []

        # The lineup we are about to have in place, not the one ESPN had when
        # the run started. A player the optimizer just started may already be
        # tipping off, and a drop that empties a started slot cannot be undone.
        starters = [
            pid for pid, slot in plan.target.items()
            if ids.is_starting_slot(int(slot))
        ]
        # The same correction, for the same reason, one field over: the slots
        # themselves. Here rather than at the call site because this is where
        # the other half of it already lives, and because a caller who forgets
        # gets the bug back. See ``_after_lineup``.
        if lineup_written:
            roster = _after_lineup(roster, plan)
        else:
            # A refused write does not mean the roster is untouched. ESPN can
            # move a player *while* rejecting the packet -- an IR ejection,
            # say, when a designation stops qualifying -- so a write that
            # failed leaves us not knowing where anybody is. That is a worse
            # position than knowing the plan went on, and also worse than
            # knowing it did not: the one thing we may not do is carry on
            # believing the snapshot we read before the attempt.
            #
            # 2026-11-30, Dynassty. The 09:00 lineup write was refused, and
            # ESPN had already ejected Zach Edey from IR into UTIL while
            # refusing it. Add/drop then planned against the roster read at
            # the top of the run, where he was still on IR, counted 23 of 24
            # active spots, and offered a free pickup with nothing going out
            # -- which an open spot does permit. Five hours and forty-nine
            # minutes later the approval tap reached
            # ``_preflight_add_drop``, which read ESPN's own count of 24 of
            # 24 and refused the add. The pickup was lost for the day, and
            # add/drop is planned once a day.
            #
            # The sibling defect, in the lineup retry one layer down, is in
            # ``espn/write.py``. Same cause, same date, same lesson.
            try:
                fresh = lg.read.roster(
                    scoring_period=settings.current_scoring_period)
            except Exception as exc:  # noqa: BLE001 - see "every read" above
                log.warning(
                    "could not re-read the roster after the refused lineup "
                    "write: %s", exc)
                fresh = None
            # An empty roster is a bad read, never a real team. Treated as a
            # failure rather than as a roster with every spot free, which is
            # the reading that would offer the whole pool a seat.
            if not fresh:
                notes.append(
                    "add/drop not considered: ESPN refused this run's lineup "
                    "write and the roster could not be re-read afterwards, so "
                    "how many active spots are in use is unknown -- and a "
                    "pickup offered into a spot that may not be there is one "
                    "the approval cannot act on"
                )
                return [], notes, []
            # Declining above rather than falling back to the snapshot: the
            # snapshot is what caused the incident, and both conditions needed
            # to get here -- a refused write *and* an unreadable roster -- mean
            # ESPN is not answering for this team. A day without a pickup is a
            # cost. An irreversible drop priced off a roster nobody can read is
            # not a cost that can be given back.
            # The fresh read answers "where is everybody now". It does not
            # answer "where will everybody be once the lineup catches up",
            # and an unpaired add needs the second question answered too --
            # see ``_either_way_active`` for the day that cost a pickup.
            roster = _either_way_active(fresh, plan)
            log.info(
                "lineup write was refused, so add/drop is planned against a "
                "fresh roster read rather than the one from the top of the "
                "run, counting a spot as taken when either ESPN or the "
                "refused plan has the man off IR: %d active spot(s) of %d "
                "in use (%d by ESPN's own count)",
                ids.active_roster_use(e.current_slot for e in roster),
                ids.active_roster_cap(settings.lineup_slot_counts),
                ids.active_roster_use(e.current_slot for e in fresh),
            )

        # -- the healthy man on IR ----------------------------------------
        #
        # Before the pool read, and deliberately: this decision needs no free
        # agents. The player is already ours, so the only inputs are the
        # roster, the lineup plan's own values and the schedule -- all of which
        # we are holding. Below the pool read it would be deferred a day by any
        # network error, and the thing being deferred is a player scoring
        # nothing at all.
        # Read before the IR block, for the same reason the IR block is up
        # here: it needs no pool, and the reviewer sees the activation first.
        # Extended with the pool's teams once the pool is known, so an add
        # candidate about to inherit someone's minutes is judged on that too.
        absences = self._absence_reads(lg, list(roster), notes)
        ir_accepted: List["addrop_mod.AddDropPlan"] = []
        ir_declined: List[Tuple["addrop_mod.AddDropPlan", str, bool]] = []
        # A drop the reviewer refused for the activation is a drop it has
        # refused. The verdict is prose, so there is no telling whether it
        # objected to losing that player or to the activation being worth it --
        # and offering him up again two attempts later as half of an ordinary
        # swap is asking the same question in different words.
        ir_vetoed: List[str] = []
        # Once per run, not once per review attempt: it costs an ESPN request
        # and the roster it prices does not change inside the loop.
        ir_outlook = (
            self._matchup_outlook(
                lg, settings, matchup, roster=roster, values=dict(plan.values),
                projections=projections, horizon=horizon, schedule=schedule,
                notes=notes,
            )
            if plan.ir_stranded else None
        )
        if ir_outlook is not None:
            log.info("matchup outlook: %s", ir_outlook.describe())
        # The *drop* is retried, not the activation: a veto is a judgment about
        # the man leaving, and the run has a queue of cheaper-first candidates
        # behind him. Observed the morning this shipped -- the reviewer blocked
        # dropping Jakob Poeltl, correctly ("a one-game shoulder sit, not a
        # long-term absence"), and with one shot per run that single sound veto
        # would have stranded the returnee for another day. Each attempt reaches
        # for a more valuable man, so the gain shrinks and the loop ends on its
        # own; the budget is only there to bound the reviewer calls.
        for _ in range(MAX_IR_REVIEWS if plan.ir_stranded else 0):
            ir_plan = addrop_mod.plan_ir_activation(
                settings,
                roster,
                dict(plan.values),
                projections,
                stranded=plan.ir_stranded,
                matchup_period=matchup_period,
                horizon=horizon,
                schedule=schedule,
                lam=plan.lam,
                starters=starters,
                matchup=matchup,
                never_drop=self.cfg.never_drop,
                review_blocked=ir_vetoed,
                may_drop_starters=bool(self.cfg.autonomy_lineup),
                outlook=ir_outlook,
            )
            # Only on the attempt that settles it. The declining notes of the
            # attempts in between repeat the whole droppability list each time,
            # which buries the sentence that says what actually happened.
            if not ir_plan.proposed or not ir_vetoed:
                notes.extend(ir_plan.notes)
            if not ir_plan.proposed:
                break
            log.info("IR activation: %s", ir_plan.describe())
            reviewed, review_notes, unreachable = self._review_addrop(
                lg, ir_plan, roster=roster, pool=[], matchup=matchup,
                injuries=injuries, projections=projections, absences=absences,
            )
            notes.extend(review_notes)
            if reviewed is not None:
                ir_accepted.append(reviewed)
                # Applied to ``roster`` itself, not only to the simulated copy
                # below: everything after this -- the pool pricing, the slot
                # arithmetic, the swaps -- has to see the spot this drop opens
                # and the returnee now sitting in it, or the next decision is
                # made against a roster that no longer exists.
                roster = _apply_swap(roster, [], reviewed)[0]
                break
            ir_declined.append((
                ir_plan,
                review_notes[-1] if review_notes
                else "the reviewer did not approve it",
                bool(unreachable),
            ))
            if unreachable or ir_plan.drop is None:
                # Not a judgment about this drop, so the next candidate would
                # be withheld for the same non-reason.
                break
            ir_vetoed.append(ir_plan.drop.name)
        else:
            if plan.ir_stranded and not ir_accepted:
                notes.append(
                    "gave up activating off IR after %d candidate(s): the "
                    "reviewer blocked every man cheap enough to drop for him"
                    % MAX_IR_REVIEWS
                )

        # -- ESPN's add gate ----------------------------------------------
        #
        # While a man ESPN has declared IR-ineligible is still on IR, ESPN
        # refuses *every* acquisition: TRAN_ROSTER_ADD_IR_VIOLATION, "No adds
        # allowed until ineligible player in IL/IR slot is moved". So there is
        # no point reading the pool, projecting it, paying for a review and
        # sending a card: nothing with an add in it can be executed until the
        # IR slot is cleared, and clearing it is the decision above.
        #
        # Measured against the roster add/drop is holding, which the IR
        # decision has already updated -- so an activation that was proposed
        # or written clears the gate here as it does at ESPN. If none was, he
        # is still on IR and the swaps below are all doomed.
        #
        # 2026-12-06, Chairman's. Quickley came back healthy onto a full
        # roster, the reviewer blocked every man cheap enough to drop for him,
        # and the run went on to offer a swap regardless. The approval came
        # back as a 409 the reader could do nothing with. The lineup write and
        # the IR activation are unaffected; only the pickups are.
        ir_blocked = [
            e for e in roster
            if ids.blocks_adds(e.current_slot, e.injury_status)
        ]
        if ir_blocked:
            notes.append(
                "add/drop not considered: ESPN refuses every pickup while %s "
                "%s on IR without being IR-eligible. Dropping somebody to "
                "seat %s -- or dropping %s -- is what unblocks the roster; "
                "until then a pickup card would be one the approval cannot "
                "act on"
                % (
                    ", ".join(e.name for e in ir_blocked),
                    "sits" if len(ir_blocked) == 1 else "sit",
                    "him" if len(ir_blocked) == 1 else "them",
                    "him" if len(ir_blocked) == 1 else "them",
                )
            )
            log.warning(
                "add/drop skipped: %d player(s) on IR without IR eligibility "
                "(%s); ESPN blocks every add until that is cleared",
                len(ir_blocked), ", ".join(e.name for e in ir_blocked),
            )
            # Telling the status page is not telling anybody. A frozen
            # transaction wire is the one condition where doing nothing is not
            # a safe default: it does not clear itself, every pickup for the
            # rest of the week fails, and the run has already decided it will
            # not act on its own. So it goes to the user, with the cheapest
            # way out attached where there is one.
            unblock = self._unblock_proposal(
                ir_blocked, ir_declined,
                cap=ids.active_roster_cap(settings.lineup_slot_counts),
                use=ids.active_roster_use(e.current_slot for e in roster),
                league=lg,
            )
            if unblock is not None:
                ir_accepted.append(unblock)
            return ir_accepted, notes, ir_declined

        try:
            pool = lg.read.free_agents()
        except Exception as exc:  # noqa: BLE001 - the lineup is already applied
            log.error("could not read the free-agent pool: %s", exc)
            notes.append("add/drop not considered: pool read failed (%s)" % exc)
            # The *swaps* are not considered. The IR activation above already
            # was, and needed no pool to reach a decision -- discarding it here
            # would have been the whole point of running it first, undone one
            # ``return`` later.
            return ir_accepted, notes, ir_declined

        model = value_mod.build_value_model(settings)
        values = dict(plan.values)
        pool_projections: Dict[Any, Any] = {}
        if pool:
            try:
                splits = lg.read.player_projections([e.player_id for e in pool])
            except Exception as exc:  # noqa: BLE001
                log.error("could not project the free-agent pool: %s", exc)
                notes.append(
                    "add/drop not considered: pool projections failed (%s)" % exc
                )
                return ir_accepted, notes, ir_declined
            pool_projections, _pool_avail, unprojected = (
                projections_mod.build_projections(
                    pool, splits, as_of=datetime.now(timezone.utc),
                    # The pool is valued for the same day as the roster, so it
                    # has to be priced against the same opponents. Leaving it
                    # out would make every free agent look systematically
                    # better or worse than the player he would replace,
                    # depending only on who the roster happens to be facing.
                    opponent=self._matchup_multipliers(lg, settings, pool),
                )
            )
            for pid, proj in pool_projections.items():
                values[pid] = float(model.conditional_value(proj))
            if unprojected:
                # Left at zero value rather than dropped, so they are
                # unproposable instead of invisible -- the same convention the
                # roster side uses.
                notes.append(
                    "%d of %d pool players have no usable projection and are "
                    "valued at zero" % (len(unprojected), len(pool))
                )

        # Our own players need to be in ``projections`` too: the drop side is
        # priced with exactly the same arithmetic as the add side.
        everyone = dict(pool_projections)
        everyone.update(projections)

        # The pool's NBA teams, for the add side of a swap. A second request,
        # and only for the teams the roster did not already cover.
        if pool:
            fresh = [
                e for e in pool
                if int(e.pro_team_id) not in {
                    int(x.pro_team_id) for x in roster
                }
            ]
            if fresh:
                absences = dict(absences)
                absences.update(self._absence_reads(lg, fresh, notes))

        if matchup is None:
            # A bye, or the preseason. Not an error, and specifically not a
            # 0-0 tie -- see ``read.matchup_score``.
            notes.append("no matchup row this period, so the score cannot "
                         "waive the churn floor")

        used: Optional[Mapping[int, int]] = None
        try:
            used = lg.read.acquisitions_used()
        except Exception as exc:  # noqa: BLE001
            log.error("could not read the acquisition counter: %s", exc)
            notes.append("acquisition counter unavailable (%s)" % exc)

        accepted: List["addrop_mod.AddDropPlan"] = list(ir_accepted)
        # Advanced after each accepted swap, so swap two is priced against the
        # roster swap one leaves behind rather than against today's. Without
        # this the loop would propose the same best pickup repeatedly, or three
        # different pickups all paired with the same single weakest player.
        sim_roster = list(roster)
        sim_pool = list(pool)
        sim_used = dict(used) if used is not None else None
        # Players a blocked swap has retired from consideration for the rest of
        # the run. The verdict is prose, so there is no telling which half of
        # the pair it objected to -- retiring both is the conservative read, and
        # re-offering a pair that shares a half with a rejected one is asking
        # the reviewer the same question twice.
        #
        # Kept apart from ``never_drop`` rather than appended to it: these are
        # the app's own doing and are reported as such. Folding them in told a
        # user whose ``never_drop`` is empty that three of his players were in
        # it, which reads as a misconfiguration he then goes looking for.
        vetoed_names: List[str] = list(ir_vetoed)
        vetoed_adds: set = set()
        # Every swap this run looked at and would not put in front of the
        # owner, with why. Kept so the question the empty approval queue
        # invites -- "so what did it consider?" -- has an answer that names
        # the two players rather than a line of prose in a run log.
        declined: List[Tuple["addrop_mod.AddDropPlan", str, bool]] = list(
            ir_declined
        )
        # Protected for the rest of the run, and reported as such rather than
        # as a ``never_drop`` entry they are not.
        just_added: List[int] = []

        wanted = max(1, int(self.cfg.addrop_max_moves))
        # Measured against the swaps, not against the IR activation that may
        # already be in ``accepted``. ``addrop_max_moves`` is how much churn
        # the user will tolerate per run; an activation is not churn, it is a
        # roster that cannot field a player it owns. Counting it here meant a
        # user with the default of one move got the fix *instead of* the week's
        # upgrade, which is a choice nobody asked to make.
        already = len(accepted)
        # Never below ``wanted``, so raising the option can never be silently
        # undone by this cap: a user who asks for five swaps and whose reviewer
        # approves all five gets five.
        budget = max(MAX_ADDROP_REVIEWS, wanted)
        attempts = 0
        # Set by every ``break`` below, so the note after the loop can tell
        # "the reviewer used up its look" from "the pool ran dry" -- the two
        # read identically from the outside and mean opposite things.
        ended_early = False

        while len(accepted) - already < wanted and attempts < budget:
            attempts += 1
            decision = addrop_mod.plan_addrop(
                settings,
                sim_roster,
                [e for e in sim_pool if int(e.player_id) not in vetoed_adds],
                values,
                everyone,
                scoring_period=settings.current_scoring_period,
                matchup_period=matchup_period,
                horizon=horizon,
                schedule=schedule,
                lam=plan.lam,
                starters=starters,
                matchup=matchup,
                acquisitions_used=sim_used,
                never_drop=self.cfg.never_drop,
                review_blocked=vetoed_names,
                just_added=just_added,
                margin_pct=self.cfg.addrop_margin_pct,
                churn_floor=self.cfg.addrop_churn_floor,
                # A man in today's lineup is still droppable, because at 09:00
                # no NBA game has begun, ESPN's own ``lineupLocked`` is what
                # catches the one that has, and the surplus already prices what
                # losing his starts costs. Conditional only on our being
                # allowed to refill the slot he leaves -- see the
                # ``may_drop_starters`` note in ``solve/addrop.py``.
                may_drop_starters=bool(self.cfg.autonomy_lineup),
            )
            if attempts == 1 and decision.acquisitions_left is not None:
                # Once, from the real counter. Re-reporting it per attempt would
                # print a countdown of a budget nothing has spent yet.
                notes.append(
                    "%d acquisition(s) left in matchup period %d"
                    % (decision.acquisitions_left, matchup_period)
                )
            log.info("add/drop: %s", decision.describe())
            if not decision.proposed:
                # The notes of the attempt that found nothing are the ones that
                # explain where the list stopped, so they are always kept. The
                # notes of the attempts that *did* propose are kept below, with
                # the swap they belong to.
                notes.extend(decision.notes)
                ended_early = True
                break
            notes.extend(decision.notes)

            # How many swaps this one is priced on top of -- the accepted ones,
            # not the attempts. A blocked candidate is never applied to
            # ``sim_roster``, so a swap found after one rejection is still
            # priced against the real roster and must not claim otherwise. Using
            # the attempt number here told the user a card assumed a swap "above
            # it" that the reviewer had thrown away.
            rank = len(accepted)
            if rank:
                # On the card, not only in the record. The gain was computed
                # against a roster that only exists if the swaps above this one
                # are approved, and a user tapping this one in isolation is
                # entitled to know the number assumes company.
                decision = dataclasses.replace(
                    decision,
                    # "above it" in both cases: the pronoun is this card's own
                    # swap, which is singular however many are stacked on top
                    # of it. Only the verb agrees with the count.
                    rationale="%s\n\nPriced as the %s move of this run, "
                    "assuming the %s above it %s approved."
                    % (
                        decision.rationale,
                        _ordinal(rank + 1),
                        "swap" if rank == 1 else "%d swaps" % rank,
                        "is" if rank == 1 else "are",
                    ),
                )

            reviewed, review_notes, unreachable = self._review_addrop(
                lg, decision,
                roster=sim_roster, pool=sim_pool, matchup=matchup,
                injuries=injuries, projections=everyone, absences=absences,
            )
            notes.extend(review_notes)
            if reviewed is None:
                # The verdict is the last note the review added, which is the
                # sentence written for a person. Recorded whether the reviewer
                # judged it or could not be reached: both ended the same way
                # for this swap, and only the words say which.
                # The verdict is the last note the review added, which is
                # the sentence written for a person. ``unreachable`` is
                # carried beside it rather than read back out of the prose:
                # "the reviewer said no" and "the reviewer could not be
                # asked" are different events -- that distinction is the
                # whole reason ``Verdict.errored`` exists -- and the page
                # colours them differently.
                declined.append((
                    decision,
                    review_notes[-1] if review_notes
                    else "the reviewer did not approve it",
                    bool(unreachable),
                ))
                if unreachable:
                    # Not a judgment about this swap, so the next one would be
                    # withheld for the same non-reason. Stop rather than spend
                    # the remaining attempts failing the same way.
                    notes.append(
                        "stopped looking for further swaps: the reviewer is "
                        "unreachable, so none of them could be shown either"
                    )
                    ended_early = True
                    break
                vetoed_adds.add(int(decision.add.player_id))
                if decision.drop is not None:
                    vetoed_names.append(decision.drop.name)
                continue

            accepted.append(reviewed)
            sim_roster, sim_pool = _apply_swap(sim_roster, sim_pool, reviewed)
            # A man this run just picked up is not a candidate to give away in
            # the same run. The arithmetic would normally never choose him -- he
            # was taken for being better than everyone -- but a thin pool and an
            # unlucky schedule can make the newest bench player the cheapest
            # drop, and "add him, then drop him" is two cards that cancel out
            # and one acquisition spent on nothing.
            just_added.append(int(reviewed.add.player_id))
            if sim_used is not None:
                sim_used[matchup_period] = sim_used.get(matchup_period, 0) + 1

        if not ended_early and len(accepted) - already < wanted:
            # Fell out of the loop having neither filled the order nor run out
            # of candidates, which leaves only one explanation: the reviewer
            # spent the run's looks refusing things. Said plainly, because the
            # alternative -- an empty list and silence -- is indistinguishable
            # from "the pool had nothing in it", and the two call for opposite
            # responses from the user.
            notes.append(
                "stopped after %d candidate(s): the reviewer blocked %d of "
                "them, and %d is the most one run will ask it about"
                % (attempts, attempts - (len(accepted) - already), budget)
            )

        return accepted, notes, declined

    @staticmethod
    def _addrop_payload(decision: Any, matchup_period: int) -> Dict[str, Any]:
        """Both ids *and* both names.

        The ids are what the write path needs; the names are what the approval
        card and the notification show, and re-reading them at approval time
        would mean a second ESPN round trip to answer a question we already
        knew the answer to when we decided. A swap that was declined is
        recorded in the same shape as one that was offered, so the page can
        render either with the same code.

        ``bid`` is always ``None``. A FAAB league never reaches here --
        ``plan_addrop`` declines rather than bidding zero -- so there is no bid
        to carry, and writing ``0`` would look like a deliberate minimum bid to
        anyone reading the row later.
        """
        add = decision.add
        back = getattr(decision, "activating", None)
        payload = {
            "add": int(add.player_id) if add is not None else None,
            "add_name": add.name if add is not None else None,
            "drop": int(decision.drop.player_id) if decision.drop else None,
            "drop_name": decision.drop.name if decision.drop else None,
            "bid": None,
            # False with no add, and it has to be: ``waiver`` picks ESPN's
            # transaction type, and a lone drop sent as a waiver claim is
            # refused -- see the TRAN_* note in ``espn/write.py``. Defaulting
            # it to True for a plan with nothing coming in would turn the one
            # irreversible move the app makes unasked into a wire error.
            "waiver": bool(add.waiver) if add is not None else False,
            "matchup_period": int(matchup_period),
            "reason": decision.reason,
        }
        if back is not None:
            # The write does not use these -- he is already on the roster and
            # the next lineup pass seats him. They are here for the card and
            # the history, which otherwise show a drop with nothing beside it
            # and no way to tell it from giving a player away for free.
            payload["activate"] = int(back.player_id)
            payload["activate_name"] = back.name
        return payload

    def _record_declined(self, run_id: str, decision: Any, why: str,
                         matchup_period: int, *,
                         unreachable: bool = False) -> None:
        """Journal a swap the app turned down. Never raises.

        Wrapped whole: this is a record of something that did *not* happen, and
        failing to write it must not cost the run anything that did. The
        decision has already been made and acted on by the time this is called.

        ``unreachable`` rides in the payload so the page never has to read it
        back out of the prose. A swap the reviewer judged and a swap it could
        not be asked about are not the same event -- one is the gate working
        and the other is a degraded run -- and a page that cannot tell them
        apart makes a week of outages look like a week of good judgment.
        """
        payload = self._addrop_payload(decision, matchup_period)
        payload["declined"] = "unreachable" if unreachable else "blocked"
        try:
            self.store.propose(
                run_id, "ADD_DROP", payload,
                rationale="%s\n\n%s" % (why, decision.rationale),
                value_delta=decision.gain,
                declined=True,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("could not record the declined swap: %s", exc)

    def _absence_reads(
        self, lg: "League", players: Sequence[Any], notes: List[str]
    ) -> Dict[Any, Any]:
        """Who is missing from each of these men's NBA teams. Never raises.

        One ESPN request for every team involved -- see
        ``EspnRead.pro_team_players``, which is why they go in together rather
        than one call per team. Degrades to an empty map and a note: it informs
        the reviewer and appears on the player card, and neither is worth a run
        when the lineup is already written.
        """
        teams = sorted({int(getattr(e, "pro_team_id", 0) or 0) for e in players})
        teams = [t for t in teams if t]
        if not teams:
            return {}
        try:
            pro = lg.read.pro_team_players(teams)
        except Exception as exc:  # noqa: BLE001 - informational only
            log.warning("could not read team-mate availability: %s", exc)
            notes.append(
                "team-mate availability unavailable (%s), so the reviewer is "
                "judging on the box scores alone" % exc
            )
            return {}
        return absence_mod.read_absences(players, pro)

    def _review_addrop(
        self,
        lg: "League",
        decision: "addrop_mod.AddDropPlan",
        *,
        roster: Sequence[Any],
        pool: Sequence[Any],
        matchup: Optional[Any],
        injuries: Optional[Any],
        projections: Optional[Mapping[Any, Any]] = None,
        absences: Optional[Mapping[Any, Any]] = None,
    ) -> Tuple[Optional["addrop_mod.AddDropPlan"], List[str], bool]:
        """Show the swap to the reviewer before the user sees it.

        Returns the plan to go ahead with or ``None`` when it was blocked, the
        notes, and whether the block was *"could not be reached"* rather than a
        judgment. All three outcomes carry notes, because all three are things
        the user is entitled to read afterwards -- *"it should be able to show
        why it rejected a request to add drop"*. A block with no stated reason
        would be the same silence the points model was already criticised for.

        The third value exists because the caller offers several swaps a run and
        the two kinds of block mean opposite things for the next one: a judgment
        is about this pair and says nothing about the next, while an unreachable
        reviewer would withhold every remaining swap for the same non-reason.

        A plan that proposes nothing is returned untouched without a call. The
        reviewer exists to veto moves, and there is nothing to veto; asking it
        to confirm an absence would spend a request to be told what we knew.
        """
        if self.judge is None or not decision.proposed:
            return decision, [], False

        notes: List[str] = []
        reports = join_injuries(list(roster) + list(pool), injuries)
        keeper = bool(lg.ref.keeper)
        # Age and draft slot, for the two men in this swap and only in a
        # keeper league. The request is public, cookie-free and cached for a
        # week, and it answers the one question ownership share answers
        # backwards: a nineteen-year-old lottery pick is held in few leagues
        # *because* he is not producing yet, which reads as "replaceable" to
        # anything that cannot see how old he is.
        bios: Mapping[int, Any] = {}
        look_up = getattr(self, "bio_source", None)
        if keeper and look_up is not None:
            bios = look_up([
                c.player_id
                for c in (decision.add, decision.drop,
                          getattr(decision, "activating", None))
                if c is not None
            ]) or {}
        # Why the numbers above may be stale, and why they may be about to
        # be. Both are minutes facts and the reviewer is the only layer that
        # can weigh them against position -- ``solve/absence.py`` records the
        # measurement that failed and why this is prose rather than a term.
        roles = {
            pid: proj.role
            for pid, proj in (projections or {}).items()
            if getattr(proj, "role", None) is not None
        }
        verdict = self.judge.review(
            league_name=lg.name,
            keeper=keeper,
            plan=decision,
            matchup=matchup,
            reports=reports,
            bios=bios,
            roles=roles,
            absences=absences or {},
            acquisitions_left=decision.acquisitions_left,
        )
        swap = _swap_label(decision)

        if not verdict.approve:
            notes.append("%s was not proposed -- %s" % (swap, verdict.describe()))
            if verdict.errored:
                # Distinguished in the log as well as in the note. A week of
                # outages and a week of sound judgment produce the same absence
                # of proposals, and only this line tells them apart.
                log.warning(
                    "add/drop review unavailable, so %s was withheld rather "
                    "than shown unexamined", swap,
                )
            return None, notes, bool(verdict.errored)

        notes.append("%s cleared review -- %s" % (swap, verdict.reason))
        # Everything the reviewer said goes on the card, not only into the
        # record: the card is where the decision is actually made, and words
        # filed somewhere the user is not looking are words nobody reads. Only
        # the *caveat* used to come through, which meant a swap the reviewer
        # had genuinely weighed and cleared looked, on the card, exactly like
        # a swap it had never been shown -- "dont see any ai analysis on this
        # one. why?". The approval is the commoner outcome, so that was most
        # cards. Both are appended to the computed rationale rather than
        # replacing it -- see the invariant on ``models.Move.rationale`` -- and
        # the caveat stays last, which is where the card's disclosure puts the
        # part most worth reading.
        tail = []
        if verdict.reason:
            tail.append("Reviewer's read: %s" % verdict.reason)
        if verdict.concern:
            tail.append("Reviewer's caveat: %s" % verdict.concern)
        if not tail:
            return decision, notes, False
        return (
            dataclasses.replace(
                decision,
                rationale="\n\n".join([decision.rationale] + tail),
            ),
            notes,
            False,
        )

    def plan_from_roster(
        self, lg: "League", settings: Any, roster: Sequence[Any]
    ) -> LineupWork:
        """Roster in, lineup out, with every input that produced it.

        Extracted from ``run_league`` when the post-acquisition rebalance
        needed the same chain. It deliberately does no writing, no notifying
        and no aborting -- it reads, computes, and hands back what it found,
        including the notes. What to *do* about an infeasible plan differs
        between the caller that is starting a run and the caller that has just
        made an irreversible move, and only they can know.

        The three slow reads behind this are all cached on the instance
        (``season_calendar``, ``pro_schedule``, ``injury_notes``), so calling it
        twice in one run costs one extra projections fetch rather than a second
        multi-megabyte season document.
        """
        notes: List[str] = []
        sources_used: Dict[str, str] = {}
        sources_missing: Dict[str, str] = {}

        cal, matchup_period, cal_notes = self._calendar_for(settings)
        notes.extend(cal_notes)
        schedule = self.pro_schedule()
        if not schedule:
            sources_missing["pro-schedule"] = "unavailable"

        injuries = self.injury_notes()
        overrides, injury_notes = self._availability_overrides(roster, injuries)
        notes.extend(injury_notes)
        if injuries is None:
            sources_missing["espn-injuries"] = "unavailable or stale"
            notes.append(
                "no injuries page this run: availability falls back to ESPN's "
                "fantasy status alone"
            )
        else:
            parse = injuries.payload.get("parse") or {}
            # The join count is here, not just the page counts, because it is
            # the only number that can tell a healthy quiet run from a broken
            # one. Observed on-device 2026-10-21: 80 notes parsed, 61 refined,
            # and exactly 2 of 24 rostered players on the page -- both already
            # OUT in ESPN's fantasy feed, so the run produced no notes at all.
            # Without "2 of 24" in the record, that silence looks identical to
            # the join matching nobody because the id spaces drifted apart.
            sources_used["espn-injuries"] = (
                "%d notes, %d refined by beat report, %d of %d rostered "
                "players on the page"
                % (
                    parse.get("notes", 0),
                    parse.get("refined_by_comment", 0),
                    len(overrides),
                    len(roster),
                )
            )

        splits = lg.read.player_projections([e.player_id for e in roster])
        projections, availability, skipped = projections_mod.build_projections(
            roster, splits, as_of=datetime.now(timezone.utc),
            statuses=overrides,
            opponent=self._matchup_multipliers(lg, settings, roster),
        )
        if skipped:
            notes.append(
                "no projection for: %s" % ", ".join(e.name for e in skipped)
            )

        def work(plan: Optional["pipeline.LineupPlan"],
                 games_used: Optional[Any]) -> LineupWork:
            return LineupWork(
                plan=plan,
                projections=projections,
                availability=availability,
                skipped=skipped,
                overrides=overrides,
                injuries=injuries,
                cal=cal,
                matchup_period=matchup_period,
                schedule=schedule,
                games_used=games_used,
                notes=tuple(notes),
                sources_used=sources_used,
                sources_missing=sources_missing,
            )

        if not projections:
            sources_missing["espn-projection"] = "no players projected"
            return work(None, None)

        games_used = usage_mod.measure(
            lg.read,
            self.store,
            league_id=lg.ref.league_id,
            team_id=lg.ref.team_id,
            calendar=cal,
            scoring_period=settings.current_scoring_period,
            matchup_period=matchup_period,
            # Bounds the season-delta fallback: a day has this many starting
            # slots and a start is the only way to spend a game, so no reading
            # above ``days * slots`` is a reading of this week.
            starting_slots=sum(
                int(n) for sl, n in settings.lineup_slot_counts.items()
                if int(n) > 0 and int(sl) not in (ids.BENCH_SLOT, ids.IR_SLOT)
            ),
        ) if settings.has_gp_cap else None
        if games_used is not None:
            log.info("games used: %s", games_used.describe())
            notes.append(games_used.describe())

        plan = pipeline.plan_lineup(
            settings,
            roster,
            projections,
            scoring_period=settings.current_scoring_period,
            matchup_period=matchup_period,
            schedule=schedule,
            calendar=cal,
            games_used=games_used,
            availability=availability,
        )
        notes.extend(plan.notes)
        return work(plan, games_used)

    def run_league(self, lg: "League") -> str:
        run_id = _ulid()
        # Before anything is journalled: the run is *about* a day, and ESPN's
        # own number for which day that is lags.
        settings, period_note = self.settings_now(lg)
        self.store.start_run(
            run_id,
            settings.current_scoring_period,
            self.cfg.shadow_mode,
            league_id=lg.ref.league_id,
        )
        log.info("=== run %s | %s | scoring period %d ===", run_id,
                 settings.name, settings.current_scoring_period)

        notes: List[str] = []
        if period_note:
            notes.append(period_note)
        sources_used: Dict[str, str] = {"espn": "ok"}
        sources_missing: Dict[str, str] = {}

        # Named explicitly, and named as the period we are about to *write*.
        # ESPN's read and write sides do not roll over to a new scoring period
        # at the same moment: on 2026-11-10 at 09:00 the settings read still
        # said period 21 while the write endpoint had already moved to 22 (a
        # ROSTER transaction aimed at a non-current period is refused outright
        # with "Transaction type can only be executed in the current scoring
        # period", and ours was not). An unqualified read during that window
        # returns the *previous* period's lineup, so every
        # ``fromLineupSlotId`` we then send describes yesterday -- including,
        # that morning, a player ESPN had already moved to IR on the queued
        # FUTURE_TO_IR from the day before. Ask for the period we mean.
        roster = lg.read.roster(
            scoring_period=settings.current_scoring_period)
        # The period is on this line because the read is now qualified by it,
        # and because a run that read the wrong period's roster is exactly the
        # failure this is here to make visible. It doubles as the deploy
        # canary: see docs/DEPLOY.md.
        log.info("roster: %d players, %d locked (scoring period %d)",
                 len(roster), sum(1 for p in roster if p.lineup_locked),
                 settings.current_scoring_period)

        work = self.plan_from_roster(lg, settings, roster)
        notes.extend(work.notes)
        sources_used.update(work.sources_used)
        sources_missing.update(work.sources_missing)
        cal, matchup_period = work.cal, work.matchup_period
        schedule, injuries = work.schedule, work.injuries
        projections = work.projections

        # Before the plan is examined, because the scoreboard is a fact about
        # the week rather than about this run's decisions, and the two paths
        # that abort below are exactly the ones where the owner most wants to
        # open the page and see where he stands.
        matchup = self._read_matchup(lg, matchup_period, notes)
        self._record_scoreboard(run_id, lg, settings, work, roster, matchup)
        self._record_forecasts(run_id, lg, settings, work, roster)

        if work.plan is None:
            notes.append("aborting: no usable projections for any player")
            self._finish(run_id, sources_used, sources_missing, {}, {}, notes)
            self._notify_problem(
                "Autopilot: no projections",
                "%s: ESPN returned no usable projections, so no lineup was "
                "computed. Yesterday's lineup is untouched." % lg.name,
            )
            return run_id
        plan = work.plan
        for line in pipeline.summarize(plan, roster).splitlines():
            log.info("  %s", line)

        coefficients = getattr(
            value_mod.build_value_model(settings), "coefficients", {}
        )
        # Keyed by the pseudo-slot ESPN hangs the pooled cap on, so the stored
        # dual is self-describing when it is read back out of the journal.
        shadow_prices = (
            {ids.TEAM_TOTAL_LIMIT_SLOT: plan.lam} if plan.cap else {}
        )

        if not plan.feasible:
            self._finish(run_id, sources_used, sources_missing, shadow_prices,
                         coefficients, notes)
            self._notify_problem(
                "Autopilot: lineup not applied",
                "%s: the computed lineup failed its own validation, so nothing "
                "was sent to ESPN. Reasons:\n%s"
                % (lg.name, "\n".join(n for n in plan.notes
                                      if n.startswith("invalid target"))),
            )
            return run_id

        if plan.changed:
            written = self._apply_lineup(run_id, lg, plan, roster, settings)
        else:
            log.info("lineup already optimal; nothing to do")
            notes.append("no change needed")
            written = True   # target and current slots already agree

        # Deliberately after the lineup write. The lineup is the reversible,
        # time-critical half; add/drop is the permanent half and needs several
        # more ESPN reads. Doing it second means a pool fetch that hangs or
        # fails costs the run nothing it had already earned.
        decisions, addrop_notes, declined = self._consider_addrops(
            lg, settings, roster, projections, plan,
            cal=cal, matchup_period=matchup_period, schedule=schedule,
            injuries=injuries, matchup=matchup,
            # Whether the slots on that roster are still the slots. See
            # ``_after_lineup``.
            lineup_written=written,
        )
        notes.extend(addrop_notes)
        for turned_down, why, unreachable in declined:
            self._record_declined(run_id, turned_down, why, matchup_period,
                                  unreachable=unreachable)
        # Best first, each its own approval. Offered in the order they were
        # priced, because that is the order their estimates assume: the second
        # was computed as if the first went through. Nothing here waits for an
        # answer -- under ``autonomy_add_drop`` they all execute, and otherwise
        # they all sit in the queue and the user takes the ones he wants.
        for decision in decisions:
            self._offer_addrop(run_id, lg, decision, matchup_period,
                               scoring_period=settings.current_scoring_period)

        self._finish(run_id, sources_used, sources_missing, shadow_prices,
                     coefficients, notes)
        return run_id

    def _read_matchup(
        self, lg: "League", matchup_period: int, notes: List[str]
    ) -> Optional[Any]:
        """This week's score, or ``None`` with the reason in the notes.

        Wrapped because nothing downstream of it is worth a run: the score
        waives the churn floor in add/drop and fills a panel on the status
        page, and both degrade to "not shown" rather than to a failure.
        """
        try:
            return lg.read.matchup_score(matchup_period=matchup_period)
        except Exception as exc:  # noqa: BLE001
            log.error("could not read the matchup score: %s", exc)
            notes.append("matchup score unavailable (%s)" % exc)
            return None

    def _record_forecasts(
        self,
        run_id: str,
        lg: "League",
        settings: Any,
        work: LineupWork,
        roster: Sequence[Any],
    ) -> None:
        """Store what this run believed, for tomorrow's reckoning. Never raises.

        The one write in the run that nothing downstream reads today. It is
        here because the numbers it stores cannot be recovered later: ESPN
        overwrites its season projection as the season moves, so a day that
        goes unrecorded can never be scored against what actually happened.
        The actuals, by contrast, keep -- see the ``forecasts`` table comment.

        Wrapped whole and swallowing everything, for the same reason
        :meth:`_record_scoreboard` is: this runs before the lineup write, and
        an exception escaping a bookkeeping step must not cost the run the part
        that matters.
        """
        plan = work.plan
        if plan is None:
            return
        try:
            # Denormalized on purpose: the reconciliation must be readable
            # without a live ESPN call, and a player who has since been
            # dropped is both the row that matters most and the name that is
            # hardest to recover later.
            names = {e.player_id: e.name for e in roster}
            rows = []
            for pid, value in plan.values.items():
                slot = plan.target.get(pid)
                note = (work.availability or {}).get(pid)
                rows.append({
                    "player_id": int(pid),
                    "name": str(names.get(pid, "")),
                    "slot": None if slot is None else int(slot),
                    # The slot decides this, not the value: a player can be
                    # priced highly and still sit, which is exactly the
                    # decision the regret metric is built to catch.
                    "started": int(
                        slot is not None and ids.is_starting_slot(int(slot))
                    ),
                    "projected": float(value),
                    "p_play": None if note is None else float(note.p_play),
                    "status": "" if note is None else str(note.status),
                    "status_source": (
                        "" if note is None else str(note.status_source)
                    ),
                })
            n = self.store.record_forecasts(
                run_id,
                league_id=lg.ref.league_id,
                scoring_period=int(settings.current_scoring_period),
                rows=rows,
            )
            log.info("recorded %d forecast(s) for scoring period %d", n,
                     settings.current_scoring_period)
        except Exception:  # noqa: BLE001
            log.exception("could not record forecasts; the run continues")

    def _record_scoreboard(
        self,
        run_id: str,
        lg: "League",
        settings: Any,
        work: LineupWork,
        roster: Any,
        matchup: Optional[Any],
    ) -> None:
        """Cache the head-to-head for the status page. Never raises.

        The page reads the score from ESPN itself on every load, so this row is
        not where the number on screen normally comes from. It earns its keep
        two other ways:

        * it is the page's floor when that read fails -- an expired cookie costs
          the reader a stale score, labelled with its age, not the whole page;
        * it carries the two fields that are *not* on the score response and so
          could not be live even in principle -- ``games_cap``, a league setting
          fixed for the season, and ``my_games_today``, which depends on the
          lineup this run just set and therefore holds for the rest of the day.

        Wrapped whole and swallowing everything. A scoreboard is the least
        important thing this run does, and it is recorded *before* the lineup
        write -- so an exception escaping here would cost the run the one part
        of it that matters.
        """
        if matchup is None:
            return
        try:
            try:
                cap = budget_mod.cap_for(settings, work.cal, work.matchup_period)
            except Exception:  # noqa: BLE001
                # A per-slot cap, which budget.py refuses to model. The score
                # is still worth showing; it just loses its denominator.
                cap = None
            self.store.record_scoreboard(
                lg.ref.league_id,
                run_id=run_id,
                matchup_period=int(matchup.matchup_period),
                scoring_period=int(settings.current_scoring_period),
                my_team_id=int(matchup.my_team_id),
                my_name=matchup.my_name,
                my_abbrev=matchup.my_abbrev,
                my_logo=matchup.my_logo,
                my_points=float(matchup.my_points),
                opp_team_id=matchup.opp_team_id,
                opp_name=matchup.opp_name,
                opp_abbrev=matchup.opp_abbrev,
                opp_logo=matchup.opp_logo,
                opp_points=float(matchup.opp_points),
                my_games_used=matchup.my_games_used,
                opp_games_used=matchup.opp_games_used,
                my_games_today=_starts_today(work, roster,
                                             settings.current_scoring_period),
                games_cap=None if cap is None else int(cap),
                # What is still *playable*, which is the half of the budget
                # question the spend counter cannot answer: ten of forty used
                # looks alarming on a Wednesday and is fine when thirty-three
                # are still startable.
                my_startable_left=(
                    int(work.plan.startable_left)
                    if work.plan is not None and work.plan.startable_left
                    else None
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("could not cache the scoreboard: %s", exc)

    def _finish(
        self,
        run_id: str,
        sources_used: Mapping[str, str],
        sources_missing: Mapping[str, str],
        shadow_prices: Mapping[int, float],
        category_weights: Mapping[int, float],
        notes: List[str],
    ) -> None:
        self.store.finish_run(
            run_id,
            sources_used=sources_used,
            sources_missing=sources_missing,
            shadow_prices=shadow_prices,
            category_weights=category_weights,
            notes=notes,
        )

    def _apply_lineup(
        self,
        run_id: str,
        lg: "League",
        plan: "pipeline.LineupPlan",
        roster: Any,
        settings: Any,
    ) -> bool:
        """Journal, execute, notify. Lineup and IR only -- never an acquisition.

        Returns whether ESPN took the write, which is what tells the add/drop
        layer whether the roster it was handed is still the roster.

        ``auto_approve=True`` is the autonomy decision, and it still writes a
        proposal row: autonomy changes who approves, never whether there is an
        audit trail. The claim is still taken, so a scheduled run and a tap can
        never both execute the same plan.

        ``shadow_mode`` is enforced inside ``EspnWrite``, not here. There is one
        place that decides whether a packet reaches ESPN, and it is the same
        place that builds the packet.
        """
        # ``target`` is what gets written; ``moves`` is what happened. The
        # status page needs the second and cannot derive it from the first,
        # because the difference is against the roster as it was, which is not
        # journaled. Slot names rather than ids so a row stays readable if the
        # slot numbering is ever remapped under it.
        payload = {
            "target": {str(k): int(v) for k, v in plan.target.items()},
            "scoring_period": int(settings.current_scoring_period),
            "moves": [
                {
                    "player_id": int(m.player_id),
                    "name": m.player_name,
                    "from": ids.slot_name(m.from_slot or -1),
                    "to": ids.slot_name(m.to_slot or -1),
                    "kind": m.kind,
                    "why": m.rationale,
                }
                for m in plan.moves
            ],
        }
        rationale = "; ".join(
            "%s %s->%s" % (m.player_name, ids.slot_name(m.from_slot or -1),
                           ids.slot_name(m.to_slot or -1))
            for m in plan.moves
        )
        proposal = self.store.propose(
            run_id, "LINEUP", payload, rationale=rationale,
            value_delta=sum(m.value_delta for m in plan.moves),
            auto_approve=True,
        )
        if not self.store.claim_for_execution(proposal.id):
            log.warning("lineup proposal %s already claimed", proposal.action_id)
            return False
        try:
            result = lg.write.set_lineup(
                {int(k): int(v) for k, v in plan.target.items()},
                roster=roster,
                scoring_period=settings.current_scoring_period,
            )
            written = bool(result and result.ok)
            self.store.complete(proposal.id, written)
        except Exception as exc:  # noqa: BLE001 - one league must not kill the rest
            log.exception("lineup write failed for %s", lg.name)
            self.store.complete(proposal.id, False, str(exc))
            self._notify_problem("Autopilot: lineup write failed",
                                 "%s: %s" % (lg.name, str(exc)[:400]))
            return False

        title = "%s: %d move(s)%s" % (
            lg.name, len(plan.moves), " [shadow]" if self.cfg.shadow_mode else "",
        )
        try:
            self.ha.notify(
                title=title,
                message=pipeline.summarize(plan, roster),
                tag="autopilot-lineup-%d" % lg.ref.league_id,
                actions=(),
                time_sensitive=False,
            )
        except Exception as exc:  # noqa: BLE001 - a failed push is not a failed run
            log.error("could not deliver lineup notification: %s", exc)
        return written

    def rebalance_after_swap(
        self, run_id: str, lg: "League", payload: Mapping[str, Any], result: Any
    ) -> None:
        """Re-read, re-optimize and apply the lineup now that the roster moved.

        A pickup that sits on the bench is worth nothing. The lineup was written
        earlier in the run against a roster that did not contain him, so without
        this the points the swap was approved *for* arrive a day late -- and in a
        week with three days left, a day late is a third of the gain. The
        requirement was plain: *"remember when i make an add, we have to
        potentially rebalance the lineup"*.

        Immediately after the transaction rather than on the next scheduled run,
        because the next run is up to 24 hours away and tonight's games are not.

        **Only when the roster actually changed.** Three things can make the
        write a no-op for this purpose, and all three would otherwise produce a
        confident log line about a rebalance that rebalanced nothing:

        * a waiver claim is ``PENDING`` -- the player is not ours yet, and the
          drop has not happened either, so the roster on ESPN is the one the
          lineup was already optimized against;
        * ``shadow_mode`` means the swap never left the process;
        * a write that failed.

        **It honours ``autonomy_lineup``.** That flag is the standing answer to
        "may this app move players without asking", and an add/drop approval is
        not a second answer to it: approving a swap says who should be on the
        roster, not who should be in the starting five. With it off the run says
        what it would have done and leaves the lineup alone.

        Never raises. It runs after an irreversible, already-journalled
        transaction, and a failure here must not make a completed swap look
        failed -- the swap happened, and the worst case is a bench spot for a
        night.
        """
        if not (result is not None and getattr(result, "ok", False)):
            return
        if getattr(result, "shadow", False):
            log.info("shadow mode: roster unchanged, so no rebalance")
            return
        if payload.get("waiver"):
            log.info(
                "waiver claim is pending, so the roster is unchanged and the "
                "lineup is already optimal for it; it will be rebalanced on the "
                "run after the claim processes"
            )
            return

        swap = (
            payload.get("add_name")
            or ("%s off IR" % payload["activate_name"]
                if payload.get("activate_name") else None)
            or "the acquisition"
        )
        if not self.cfg.autonomy_lineup:
            log.info(
                "autonomy_lineup is off, so the lineup is left alone after %s; "
                "he will not be started until you move him or it is turned on",
                swap,
            )
            return

        try:
            settings, _ = self.settings_now(lg)
            # See the note in the morning run: the period is named on purpose.
            roster = lg.read.roster(
                scoring_period=settings.current_scoring_period)
            work = self.plan_from_roster(lg, settings, roster)
        except Exception as exc:  # noqa: BLE001 - the swap already succeeded
            log.exception("could not re-read %s after %s", lg.name, swap)
            self._notify_problem(
                "Autopilot: lineup not rebalanced",
                "%s: %s went through, but the roster could not be re-read, so "
                "the lineup still reflects the old one. %s"
                % (lg.name, swap, str(exc)[:200]),
            )
            return

        plan = work.plan
        if plan is None or not plan.feasible:
            # Deliberately loud. Everywhere else an unusable plan means
            # "yesterday's lineup stands", which is a safe default. Here the
            # roster underneath it just changed, so the lineup standing is one
            # that may start a player who is no longer on the team.
            log.warning("no usable lineup for %s after %s", lg.name, swap)
            self._notify_problem(
                "Autopilot: lineup not rebalanced",
                "%s: %s went through, but no valid lineup could be computed "
                "afterwards. Worth a look -- the lineup may still be set for "
                "the old roster." % (lg.name, swap),
            )
            return

        if not plan.changed:
            log.info("lineup still optimal after %s; nothing to do", swap)
            return

        log.info("rebalancing %s after %s: %d move(s)",
                 lg.name, swap, len(plan.moves))
        try:
            self._apply_lineup(run_id, lg, plan, roster, settings)
        except Exception as exc:  # noqa: BLE001 - see "never raises" above
            # ``_apply_lineup`` handles a refused ESPN write itself, so reaching
            # here means the journal or the store broke. Caught anyway because
            # one of this method's two callers is the approval loop, and an
            # exception escaping it would stop every *other* pending approval
            # from executing. A bench spot must not cost the queue.
            log.exception("could not rebalance %s after %s", lg.name, swap)
            self._notify_problem(
                "Autopilot: lineup not rebalanced",
                "%s: %s went through, but the new lineup could not be applied. "
                "%s" % (lg.name, swap, str(exc)[:200]),
            )

    def _unblock_proposal(
        self,
        blocked: Sequence[Any],
        ir_declined: Sequence[Tuple["addrop_mod.AddDropPlan", str, bool]],
        *,
        cap: int,
        use: int,
        league: "League",
    ) -> Optional["addrop_mod.AddDropPlan"]:
        """The drop to put in front of the user when ESPN has frozen the wire.

        A recovered player in an IR slot stops the team acquiring anybody
        (``TRAN_ROSTER_ADD_IR_VIOLATION``). When the active roster is full,
        the only way out is a drop -- and the reviewer has just refused every
        candidate cheap enough to be worth proposing.

        Those refusals are not wrong, they are answering a narrower question:
        is this player worth losing for the man coming back? Nobody asked them
        whether he is worth losing to make the team able to transact at all,
        and that trade-off is the user's to make, not the reviewer's and not
        this app's. So the cheapest refused candidate is re-offered as a
        question, carrying the reviewer's objection verbatim so the answer is
        an informed one.

        Returns ``None`` when there is no candidate at all -- every droppable
        man is ``never_drop``, locked, or started. Then there is nothing to
        approve and the user is told so directly, because the fix has to
        happen in ESPN's own app.

        2026-12-06, Chairman's. Quickley came back healthy onto a full roster;
        the reviewer blocked all three candidates on their own merits; the run
        noted it on the status page and went quiet. The user found out when a
        pickup he had approved came back as a 409 two days later.
        """
        who = ", ".join(e.name for e in blocked)
        plural = len(blocked) > 1
        head = (
            "%s %s healthy and still %s an IR slot, so ESPN is refusing "
            "*every* pickup for this team until %s moved "
            "(TRAN_ROSTER_ADD_IR_VIOLATION). All %d active spot(s) are "
            "taken, so seating %s means dropping somebody."
            % (who, "are" if plural else "is",
               "holding" if plural else "holding",
               "they are" if plural else "he is",
               cap, "them" if plural else "him")
        )
        tail = (
            "Lineups are not affected either way -- they are still being set "
            "every sweep. A drop is only needed to unfreeze pickups."
        )

        for plan, why, _unreachable in ir_declined:
            if plan.drop is None:
                continue
            return dataclasses.replace(
                plan,
                reason=addrop_mod.REASON_UNBLOCK,
                rationale="\n\n".join((
                    head,
                    "Cheapest way out: drop %s." % plan.drop.describe(),
                    "The reviewer refused this on the player's own merits: %s"
                    % why,
                    "It was weighing him against the one man coming off IR, "
                    "not against a roster that cannot transact. That is your "
                    "call.",
                    tail,
                )),
            )

        # Two very different no-candidate cases, and telling the user to go
        # and fix it by hand in the one that fixes itself would be worse than
        # saying nothing. A roster with room means the lineup layer can seat
        # him on its own and is only waiting for a write that lands -- the
        # drop is needed when there is nowhere to put him.
        if use < cap:
            why = (
                "There is nothing to approve and nothing for you to do: %d of "
                "%d active spot(s) are in use, so there is room to seat %s "
                "without dropping anybody. The lineup write does that by "
                "itself -- this run's was refused, and the next sweep will "
                "try again. Pickups stay blocked until it lands."
                % (use, cap, "them" if plural else "him")
            )
        else:
            # Deliberately does not name a cause. The first version asserted
            # that everybody droppable was on never_drop or locked, which on
            # 2026-12-06 was simply false -- the planner had declined on
            # points -- and a notification that explains the problem wrongly
            # is worse than one that does not explain it at all, because the
            # reader acts on it. The run notes carry the real reason.
            why = (
                "There is no move to propose -- including dropping %s, who "
                "is protected or locked. The run notes on the status page "
                "say why. You will have to make the move in the ESPN app."
                % ("them" if plural else "him")
            )
        self._notify_problem(
            "%s: roster frozen, no drop to offer" % league.name,
            "\n\n".join((head, why, tail)),
        )
        return None

    def _offer_addrop(
        self,
        run_id: str,
        lg: "League",
        decision: "addrop_mod.AddDropPlan",
        matchup_period: int,
        *,
        scoring_period: Optional[int] = None,
    ) -> None:
        """Journal the swap and ask, or -- under autonomy -- journal and do it.

        The payload carries both ids *and* both names. The ids are what the
        write path needs; the names are what the approval card and the
        notification show, and re-reading them at approval time would mean a
        second ESPN round trip to answer a question we already knew the answer
        to when we decided.

        ``bid`` is always ``None``. A FAAB league never reaches here --
        ``plan_addrop`` declines rather than bidding zero -- so there is no bid
        to carry, and writing ``0`` would look like a deliberate minimum bid to
        anyone reading the row later.
        """
        payload = self._addrop_payload(decision, matchup_period)
        # A plan the reviewer refused is never executed on our own authority,
        # whatever the autonomy flags say. ``REASON_UNBLOCK`` exists only to
        # ask the user a question the reviewer was not asked -- see
        # ``_unblock_proposal`` -- and auto-approving it would turn that
        # question into the app overruling its own safety check.
        escalation = decision.reason == addrop_mod.REASON_UNBLOCK
        auto = bool(self.cfg.autonomy_add_drop) and not escalation
        proposal = self.store.propose(
            run_id, "ADD_DROP", payload,
            rationale=decision.rationale,
            value_delta=decision.gain,
            auto_approve=auto,
        )

        # Both names, in that order, because a swap has two halves and a card
        # headed with only one of them is a prompt the user cannot answer. The
        # first version read "Dropping <the man coming in>", which named the
        # right player under the wrong verb.
        swap = _swap_label(decision)
        title = "%s: %s %s%s" % (
            lg.name,
            "ROSTER FROZEN -- drop to unblock?" if escalation
            else ("activate" if decision.add is None else "add/drop") if auto
            else ("activate off IR?" if decision.add is None
                  else "approve add/drop?"),
            swap,
            " [shadow]" if self.cfg.shadow_mode else "",
        )
        log.info("add/drop %s: %s", swap, decision.rationale)

        tag = bridge_mod.addrop_tag(lg.ref.league_id, proposal.action_id)

        if not auto:
            # The one class of move that asks. The buttons carry the verb; the
            # proposal id does not -- see ``ha.bridge.item_action_id``.
            try:
                self.ha.notify(
                    title=title,
                    message=decision.rationale,
                    tag=tag,
                    actions=(
                        Action(
                            action_id=bridge_mod.item_action_id(
                                proposal.action_id, bridge_mod.APPROVE
                            ),
                            title="Approve",
                        ),
                        Action(
                            action_id=bridge_mod.item_action_id(
                                proposal.action_id, bridge_mod.REJECT
                            ),
                            title="Reject",
                            destructive=True,
                        ),
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - the row is the record
                log.error("could not deliver add/drop notification: %s", exc)
                # Not fatal and not retried. The proposal is in the database and
                # the status page lists it, so the move is still approvable by
                # the surface that does not depend on push delivery.
            return

        # Autonomy. The claim is still taken, so a later tap on a stale
        # notification cannot execute the same swap twice.
        if not self.store.claim_for_execution(proposal.id):
            log.warning("add/drop proposal %s already claimed",
                        proposal.action_id)
            return
        try:
            result = lg.write.add_drop(
                add=payload["add"],
                drop=payload["drop"],
                bid=None,
                waiver=payload["waiver"],
                scoring_period=scoring_period,
            )
            self.store.complete(proposal.id, bool(result and result.ok))
        except Exception as exc:  # noqa: BLE001 - one league must not kill the rest
            log.exception("add/drop write failed for %s", lg.name)
            self.store.complete(proposal.id, False, str(exc))
            self._notify_problem("Autopilot: add/drop failed",
                                 "%s: %s" % (lg.name, str(exc)[:400]))
            return
        try:
            self.ha.notify(
                title=title,
                message=decision.rationale,
                tag=tag,
                actions=(),
                time_sensitive=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.error("could not deliver add/drop notification: %s", exc)

        # After the notification, not before. The swap is the news; the lineup
        # change that follows from it is a consequence, and the user should read
        # them in that order.
        self.rebalance_after_swap(run_id, lg, payload, result)

    # -- approval loop -----------------------------------------------------

    async def handle_action(self, ev: ActionEvent) -> None:
        """Apply a tap. Already authorized and shape-checked by the bridge.

        The verb is carried by the button, not by the proposal, so it must be
        stripped before any database lookup -- ``parsed.proposal_action_id`` is
        the id as ``state.py`` stores it. Passing the raw tapped id here matches
        no row and fails silently, which is the failure this whole module is
        built to prevent.
        """
        parsed = ev.parsed or bridge_mod.parse_action_id(ev.action_id)
        if parsed is None:
            log.warning("unrecognized action id %r", ev.action_id)
            return

        if parsed.is_bulk:
            for p in self.store.pending(parsed.run_id):
                self.store.decide(p.action_id, parsed.approve, ev.user_id or "?")
            log.info("%s for run %s", parsed.verb, parsed.run_id)
        else:
            decided = self.store.decide(
                parsed.proposal_action_id, parsed.approve, ev.user_id or "?"
            )
            if decided is None:
                # Already decided, expired, or never existed. A stale tap on an
                # old notification lands here and correctly does nothing.
                log.info("tap on %r changed nothing", parsed.proposal_action_id)
                return
        await self.execute_approved()

    async def execute_approved(self) -> None:
        for p in self.store.approved():
            if not self.store.claim_for_execution(p.id):
                # Lost the race to another tap or the scheduler. Correct
                # behaviour is to do nothing at all.
                log.info("proposal %s already claimed", p.action_id)
                continue
            try:
                # Inside the try: this reads the store, and an exception
                # escaping here would abandon every *other* approved proposal
                # in the queue. The `continue` below means it is always bound
                # by the time anything downstream reads it.
                lg = self.league_for_run(p.run_id)
                result = self._execute(p)
                self.store.complete(p.id, bool(result and result.ok))
            except Exception as exc:  # noqa: BLE001 - must not kill the loop
                log.exception("executing %s failed", p.action_id)
                self.store.complete(p.id, False, str(exc))
                self._notify_problem("Autopilot: move failed", str(exc)[:400])
                continue

            # Take the card down; send nothing in its place. The user decided
            # this himself a second ago and does not need telling -- but the
            # card must stop offering Approve and Reject for a swap that has
            # already happened, or a later tap on it reads as a no-op bug. What
            # he does still hear about is the lineup change below, if there is
            # one, because that part he did not do.
            if lg is not None and p.kind in ("ADD", "DROP", "ADD_DROP"):
                self.ha.dismiss(
                    bridge_mod.addrop_tag(lg.ref.league_id, p.action_id)
                )

            # The approved swap is on the roster; the lineup still is not. This
            # is the tap path, so it may be hours after the run that proposed
            # it -- which is exactly why the rebalance cannot wait for the next
            # scheduled one. Journalled under the original run, because that is
            # the decision this follows from.
            if p.kind in ("ADD", "DROP", "ADD_DROP") and lg is not None:
                self.rebalance_after_swap(
                    p.run_id, lg, p.payload or {}, result
                )

    def _execute(self, proposal: Any) -> Any:
        lg = self.league_for_run(proposal.run_id)
        if lg is None:
            raise ValueError(
                "cannot route %s to a league; not executing" % proposal.action_id
            )
        kind = proposal.kind
        payload = proposal.payload
        # Recomputed rather than read off the payload. This is the tap path, so
        # it can be hours -- or a night's sleep -- after the run that journalled
        # the proposal, and the period that was current then is exactly the one
        # ESPN now refuses.
        period = self.settings_now(lg)[0].current_scoring_period
        if kind == "LINEUP":
            return lg.write.set_lineup(
                {int(k): int(v) for k, v in payload["target"].items()},
                scoring_period=period,
            )
        if kind in ("ADD", "DROP", "ADD_DROP"):
            return lg.write.add_drop(
                add=payload.get("add"),
                drop=payload.get("drop"),
                bid=payload.get("bid"),
                waiver=bool(payload.get("waiver", True)),
                scoring_period=period,
            )
        raise ValueError("unknown proposal kind %r" % kind)

    # -- daemon ------------------------------------------------------------

    # -- the tip-off lineup sweep ------------------------------------------

    def _todays_games(self) -> List[Any]:
        """Today's NBA games, with tip-off instants. Empty on any failure.

        A sweep schedule is an optimization, never a precondition: if the
        public scoreboard is unreachable the app must still behave exactly as
        it did before this existed, which is to say the 09:00 run and nothing
        else.
        """
        try:
            from sources.nba_schedule import NbaSchedule

            # days_ahead=1 fetches the lead-in day and today; the lead-in is
            # kept out of `games` by the source itself.
            res = NbaSchedule(days_ahead=1).fetch()
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read today's tip-off times: %s", exc)
            return []
        if res is None:
            log.warning("could not read today's tip-off times: no result")
            return []
        payload = getattr(res, "payload", None) or {}
        return list(payload.get("games") or [])

    def _rostered_pro_teams(self) -> Set[int]:
        """The NBA teams we have a player on, across every league.

        A game between two teams we do not roster cannot change any lineup, so
        it earns no sweep. Read from the rosters rather than assumed, because
        a swap yesterday may have moved us onto a team we had nobody on.
        """
        teams: Set[int] = set()
        for lg in self.leagues:
            try:
                for e in lg.read.roster():
                    if int(e.current_slot) != ids.IR_SLOT:
                        teams.add(int(e.pro_team_id))
            except Exception as exc:  # noqa: BLE001
                log.warning("could not read %s's roster for sweep planning: %s",
                            lg.name, exc)
        return teams

    def install_sweeps(self) -> List[datetime]:
        """Put today's lineup sweeps on the scheduler. Returns the times.

        Called at startup and again after each daily run, which is what keeps
        the schedule current as the day's slate and our roster change. Jobs
        from a previous call are removed first, so this is idempotent and a
        second call never doubles the work.
        """
        sched = self._sched
        if sched is None:
            return []
        from apscheduler.triggers.date import DateTrigger

        for job in list(sched.get_jobs()):
            if str(job.name or "").startswith("sweep@"):
                job.remove()

        now = datetime.now(self.tz)
        times = sweep_mod.sweep_times(
            self._todays_games(), self._rostered_pro_teams(), now,
        )
        for at in times:
            sched.add_job(
                self.sweep,
                DateTrigger(run_date=at, timezone=self.tz),
                name="sweep@%s" % at.strftime("%H:%M"),
                # A one-shot that fires while the loop is busy must still run;
                # the whole point is that it lands before a tip-off, and five
                # minutes late is far better than not at all.
                misfire_grace_time=600,
            )
        log.info("%s", sweep_mod.describe(times, now=now))
        return times

    async def sweep(self) -> None:
        """One tip-off lineup re-check. See ``sweep_once`` for what it does."""
        await asyncio.to_thread(self.sweep_once)

    def sweep_once(self) -> None:
        """Re-seat every league's lineup, if anything has changed since 09:00.

        Deliberately *lineup only*. The measured loss -- 45 points across two
        incidents this season, both in Dynassty -- was recoverable from the
        bench in every case, so the expensive half of a run buys nothing here:
        no pool read, no reviewer call, no approval notification sitting
        unanswered while the game tips. It also makes a sweep safe to repeat,
        because re-seating is reversible and an acquisition is not.
        """
        for lg in self.leagues:
            try:
                self.sweep_league(lg)
            except EspnError as exc:
                log.error("sweep: league %s failed: %s", lg.name, exc)
            except Exception:  # noqa: BLE001 - one league must not kill the rest
                log.exception("sweep: league %s raised", lg.name)

    def sweep_league(self, lg: "League") -> bool:
        """Re-plan one league's lineup. Returns whether anything moved."""
        settings, _note = self.settings_now(lg)
        # See the note in the morning run: the period is named on purpose.
        roster = lg.read.roster(
            scoring_period=settings.current_scoring_period)
        work = self.plan_from_roster(lg, settings, roster)
        plan = work.plan
        if plan is None:
            log.info("sweep: %s: no usable projections; lineup untouched",
                     lg.name)
            return False
        if not plan.feasible:
            # Silent to the user by design. The morning run already notifies
            # on an infeasible plan, and a sweep that cannot improve things is
            # the same non-event as a sweep that finds nothing to do.
            log.warning("sweep: %s: computed lineup failed validation; "
                        "lineup untouched", lg.name)
            return False
        if not plan.changed:
            log.info("sweep: %s: lineup still optimal", lg.name)
            return False

        run_id = _ulid()
        self.store.start_run(
            run_id,
            settings.current_scoring_period,
            self.cfg.shadow_mode,
            league_id=lg.ref.league_id,
            kind="sweep",
        )
        log.info("=== sweep %s | %s | scoring period %d ===", run_id,
                 settings.name, settings.current_scoring_period)
        for line in pipeline.summarize(plan, roster).splitlines():
            log.info("  %s", line)

        written = self._apply_lineup(run_id, lg, plan, roster, settings)
        self._finish(
            run_id, {"espn": "ok"}, {},
            {ids.TEAM_TOTAL_LIMIT_SLOT: plan.lam} if plan.cap else {},
            {}, ["tip-off sweep"],
        )
        if written:
            self._notify_sweep(lg, plan, roster)
        return written

    def _notify_sweep(
        self, lg: "League", plan: "pipeline.LineupPlan", roster: Any
    ) -> None:
        """Tell the owner only when the lineup actually moved.

        Most sweeps change nothing and say nothing; a day with a full slate
        would otherwise be five pushes saying "still fine". What reaches the
        phone is the thing he would want to have been told at 09:00 and could
        not have been.
        """
        def where(slot: Any) -> str:
            return "?" if slot is None else ids.slot_name(int(slot))

        lines = ["%s: %s -> %s" % (mv.player_name, where(mv.from_slot),
                                   where(mv.to_slot))
                 for mv in plan.moves]
        if not lines:
            return
        try:
            self.ha.notify(
                title="Autopilot: lineup changed before tip-off",
                message="%s:\n%s" % (lg.name, "\n".join(lines)),
                tag="autopilot-sweep",
                actions=(),
            )
        except Exception as exc:  # noqa: BLE001
            log.error("could not deliver sweep notification: %s", exc)

    def missed_run(
        self,
        now: datetime,
        last_run: Optional[datetime],
    ) -> Optional[datetime]:
        """The run time that fired while nothing was running, if there is one.

        ``AsyncIOScheduler`` keeps its jobs in memory. They are registered
        fresh at every container start and the next fire is computed from
        *now*, so a fire that falls while the process is dead is never
        replayed. ``misfire_grace_time`` does not cover this: it forgives a
        scheduler that was running and busy, not one that did not exist.

        Observed live. On 2026-11-04 Home Assistant's own
        ``resolution.fixups.system_execute_reboot`` rebooted the Green at
        09:12:09 to commit an OS update, and the add-on was down until 09:15.
        That day's run had finished at 09:00:31 and was safe by eleven and a
        half minutes. Had the reboot landed a little earlier the run would have
        been skipped in silence -- no error, no notification, just a day on
        which no lineup was set.

        Only *today's* times count, and only the latest of them:

        * Replaying yesterday's 09:00 when the box boots at today's 14:00 would
          plan against a scoring period that has closed. That is worse than not
          running, so a missed day stays missed.
        * When two configured times have both gone by, doing the earlier one
          first is the same work twice over with staler inputs.

        ``last_run >= due`` rather than "some run happened today" is what makes
        this idempotent across the restarts that a deploy causes: three
        rebuilds in four minutes all see the 09:00 run already on record and
        none of them repeats it.
        """
        due: Optional[datetime] = None
        for t in self.cfg.run_times:
            hour, minute = (int(x) for x in t.split(":"))
            fire = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if fire <= now and (due is None or fire > due):
                due = fire
        if due is None:
            return None
        if now - due > CATCHUP_GRACE:
            return None
        if last_run is not None and last_run >= due:
            return None
        return due

    async def _catch_up(self, due: datetime) -> None:
        """Run a missed fire, isolated so its failure cannot take the daemon down.

        ``run_once`` already survives a single league throwing. This catches
        the rest -- a broken cookie, a store that will not open -- because a
        catch-up that raises must not stop the scheduler, the notification
        listener or the page from coming up behind it.
        """
        try:
            await self.scheduled_run()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception(
                "the catch-up run for %s failed; tomorrow's scheduled run is "
                "unaffected", due.strftime("%H:%M"),
            )

    async def scheduled_run(self) -> None:
        """The daily run, as the scheduler invokes it.

        **This must stay a coroutine function.** ``AsyncIOScheduler`` only
        awaits the job on the event loop when it *is* one; a plain function is
        handed to a worker thread instead, where there is no running loop. The
        first version of this was a ``lambda`` calling ``asyncio.create_task``,
        which meant every scheduled run died with ``RuntimeError: no running
        event loop`` -- the job was dispatched to a thread, so the one thing it
        did needed the loop it no longer had. Nothing caught it in testing
        because the failure needs a real fire to happen at all.

        ``run_once`` is blocking (ESPN reads, SQLite, notifications), so it goes
        to a thread deliberately -- just via ``await``, from inside the loop,
        rather than from a thread that is pretending to be in one.
        """
        await asyncio.to_thread(self.run_once)
        # Today's slate and our roster are both only known now -- the run may
        # itself have moved us onto a team playing tonight -- so the sweep
        # schedule is rebuilt here rather than guessed at startup and left.
        try:
            await asyncio.to_thread(self.install_sweeps)
        except Exception:  # noqa: BLE001
            log.exception("could not schedule today's lineup sweeps; the "
                          "daily run is unaffected")

    async def _serve_web(self) -> None:
        """The ingress status page, isolated so its failure is survivable.

        A crash here must not take the daemon down with it. The page is how you
        *see* proposals; the notification is how you get told about them, and
        losing the former while keeping the latter is a degraded app rather than
        a dead one. So the exception is logged and the task ends quietly.
        """
        try:
            import web

            await web.serve(self, self.cfg.ingress_port)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception(
                "the ingress status page stopped; scheduled runs and "
                "notification approvals are unaffected"
            )

    async def serve(self) -> None:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)

        queue: "asyncio.Queue[ActionEvent]" = asyncio.Queue()
        sched = AsyncIOScheduler(timezone=self.tz)
        # Held so `install_sweeps` can add and replace one-shot jobs on it as
        # the day goes on.
        self._sched = sched

        for t in self.cfg.run_times:
            hour, minute = t.split(":")
            sched.add_job(
                self.scheduled_run,
                CronTrigger(hour=int(hour), minute=int(minute), timezone=self.tz),
                name="run@%s" % t,
                # The default grace is one second. On a job that fires once a
                # day, a loop that happens to be busy for a second at 09:00
                # would discard the entire day's run as a misfire. An hour is
                # still far short of the next fire, so this cannot double up.
                misfire_grace_time=3600,
            )
            log.info("scheduled daily run at %s %s", t, self.cfg.timezone)

        # Expiry sweep. Approval must not carry over, and a proposal whose
        # notification was never tapped has to die on its own.
        sched.add_job(
            lambda: self.store.expire_stale(),
            CronTrigger(minute="*/15", timezone=self.tz),
            name="expire-sweep",
        )
        sched.start()

        # A fire that happened while this process did not exist is not replayed
        # by the scheduler, so it is replayed here. Bound to a name because a
        # bare `create_task` result is collectable mid-flight.
        now = datetime.now(self.tz)
        last = self.store.last_run_started()
        due = self.missed_run(now, last)
        catchup: "Optional[asyncio.Task[None]]" = None
        if due is not None:
            log.warning(
                "the %s run never happened -- nothing was running at the time; "
                "doing it now, %.0f minute(s) late",
                due.strftime("%H:%M"),
                (now - due).total_seconds() / 60.0,
            )
            catchup = asyncio.create_task(self._catch_up(due))
        else:
            # Logged even when there is nothing to do, deliberately. A check
            # that is silent when it passes is a check you cannot tell apart
            # from one that was never deployed -- which is the failure
            # docs/DEPLOY.md is about. It also answers "did it run today?"
            # from the log alone, without opening the database.
            log.info(
                "startup catch-up check: last run %s, nothing missed",
                "never" if last is None
                else last.astimezone(self.tz).strftime("%Y-%m-%d %H:%M"),
            )

        # Boot may be hours after the morning run -- a reboot, a deploy -- and
        # the sweeps that run installed are gone with the process. Rebuilt
        # here so a restart at 14:00 still covers tonight's tip-offs. Isolated
        # because an unreachable scoreboard must cost the daemon nothing.
        if due is None:
            try:
                self.install_sweeps()
            except Exception:  # noqa: BLE001
                log.exception("could not schedule today's lineup sweeps")

        listener = asyncio.create_task(self.ha.listen_actions(queue, stop=stop))
        # The review surface. Deliberately a sibling task rather than a
        # precondition: if uvicorn cannot bind, the scheduler and the
        # notification path must keep working, because they are what make the
        # app useful and the page is only the nicer way to answer it.
        web_task = asyncio.create_task(self._serve_web())
        try:
            while not stop.is_set():
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    continue
                await self.handle_action(ev)
        finally:
            if catchup is not None:
                catchup.cancel()
            listener.cancel()
            web_task.cancel()
            sched.shutdown(wait=False)
            self.store.close()
            self.http.close()
            log.info("stopped")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="nba-autopilot")
    ap.add_argument("--discover", action="store_true",
                    help="print league facts and exit")
    ap.add_argument("--once", action="store_true", help="one run, then exit")
    args = ap.parse_args(argv)

    try:
        cfg = appconfig.load()
    except appconfig.ConfigError as exc:
        print("configuration error: %s" % exc, file=sys.stderr)
        return 2
    appconfig.setup_logging(cfg.log_level)

    bot = Autopilot(cfg)

    if args.discover:
        failures = 0
        for lg in bot.leagues:
            log.info("")
            log.info("################ league %d (team %d) ################",
                     lg.ref.league_id, lg.ref.team_id)
            try:
                report = discovery.report(lg.read)
            except EspnError as exc:
                log.error("discovery failed for league %d: %s",
                          lg.ref.league_id, exc)
                failures += 1
                continue
            log.info("discovery complete; %d facts collected", len(report))
        return 1 if failures else 0

    if not bot.startup_checks():
        log.error("startup checks failed; not scheduling runs")
        return 1

    if args.once:
        bot.run_once()
        return 0

    asyncio.run(bot.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
