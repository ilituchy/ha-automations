# Changelog

All notable changes to this app are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `solve/outlook.py`: both sides of the matchup projected to the end of the
  period. The opponent's roster is read with `EspnRead.roster(team_id=...)` and
  priced through the same `build_projections` and value model ours is -- not
  ESPN's season averages, which on 2026-12-07 made a week 925-975 that the
  engine made 876-846, the same matchup with opposite favourites. One extra
  ESPN request per run, skipped entirely unless somebody is stranded on IR.
  `addrop.py` had asserted this was impossible ("we have our own roster to
  project but not the opponent's"); the request was missing, not the
  capability.

### Fixed
- The IR planner no longer offers the best player on the roster as the cheapest
  man to drop. It ranked release candidates by `surplus` -- points over the days
  left in the matchup period -- so on 2026-12-11 it proposed dropping Walker
  Kessler, 36.0 a game and 95% owned, because Utah had finished its week and his
  surplus was `+0.0`, below every bench body with a Saturday game. Dallas had
  finished too, so seating Luka Doncic was worth `+0.0`: a permanent loss for no
  gain. Releasing is now ranked on `release_value` (per-game quality scaled by
  the chance he suits up), neither term of which shrinks with the horizon, and
  surplus is demoted to the tie-break. On the live roster the drop moved from
  Kessler to Tristan da Silva, 24.9 a game and 14% owned.
- `p_play` is now treated as vacuous rather than zero for a player with no games
  left. It answers "will he suit up on the days that remain", and ESPN reports
  `0.00` when there are none -- which, multiplied in, said Luka Doncic was
  worthless to keep because Dallas had stopped playing. This was the same bug
  one level down, in the tie-break that decides whether the returnee is seated
  or given away, and it would have dropped him outright.
- The approval card says on its face which quantity chose the victim, instead
  of leaving it behind "Show details". The card asks approval for a permanent
  move and the net it prints is this week's, so the rationale now adds the
  per-game reading that actually decided it -- "a player whose NBA team has
  already finished the week is not cheap, he is merely idle" -- and the
  projected final of both rosters.
- A drop is now checked against the projected margin before it is proposed. The
  planner walks the release order worst-first and takes the first candidate the
  matchup can still afford, costed as the **net** of the returnee's remaining
  games against the departing player's. When nothing is affordable it declines
  and explains, instead of falling back to whoever is cheapest this week -- who
  is cheap precisely because his team has finished. A failed opponent read means
  no opinion and skips the gate; it must not read as a comfortable lead.
- The add-on no longer refuses to start when ESPN is briefly unreachable, which
  is what kept it down after a reboot. The host restarted together with its
  router on 2026-12-09; the supervisor started the add-on before WAN and DNS
  were up, the first ESPN read failed with a name-resolution error,
  `startup_checks` scored that the same as a wrong league id, `main` exited 1,
  and the watchdog retried into the same dead network and gave up. The next
  morning the add-on was still stopped, the panel said only "the app needs to
  be started", and the 09:00 run had not run -- the catch-up machinery that
  exists for exactly this case never got to fire, because nothing was running
  to fire it. A league that cannot be *reached* is now a warning and a retry; a
  league that must not be *written to* (unowned team, expired cookie, stuck
  write) still stops the boot, unchanged. The ownership check is skipped for an
  unreachable league, which is safe because `EspnWrite._require_ownership`
  re-verifies the owning SWID before every single write.
- A league whose run fails now notifies you instead of only logging. The
  add-on log keeps about a hundred lines, so the evidence of a missed run
  scrolls away within the day -- and making the boot check non-fatal is only an
  improvement if a league that keeps failing is still visible. One notification
  per run on the existing `autopilot-problem` tag, so a week of failures
  replaces its own notice rather than stacking.
- A healthy player stuck on IR is now always proposed as a move. The planner
  used to decline when seating him cost more than he was worth -- "he stays
  parked, and giving him away instead is a call for the owner" -- which was
  written as though parking him were free. It is not: while he holds an IR
  slot he no longer qualifies for, ESPN refuses every acquisition the team
  makes. On 2026-12-06 both leagues hit this in the same run, both declined on
  those grounds, and both spent the day unable to pick anybody up. Unfreezing
  is not optional, so the only question is who leaves, and the comparison now
  decides that rather than deciding whether to act: when the returnee is worth
  less than the cheapest man we would drop for him he is dropped himself
  (`REASON_UNBLOCK`, a plain drop flagged as the IR move it is), and otherwise
  the spot goes to him as before.
- That comparison no longer reads a spent horizon as worthlessness. `surplus`
  counts what is left of the matchup period, so on its last day every player
  whose NBA team has finished reads +0.0 however good he is -- live, Quickley
  read 40.3 per game and +0.0 against a 15.3-per-game bench man also at +0.0.
  Ties now break on per-game quality, the same tie-break `_pair_key` uses, so
  the better player stays.

### Added
- A frozen roster now reaches the user instead of stopping at the status page.
  When an ineligible player holds an IR slot and the active roster is full,
  the only way out is a drop, and the reviewer had been refusing every
  candidate on the player's own merits -- a fair answer to a narrower question
  than the one that mattered. Two changes: the reviewer is now told that one
  such player blocks *every* acquisition the team makes, so it weighs the drop
  against the week's transactions rather than against one returnee's minutes;
  and if it still refuses them all, the cheapest refused drop comes back as an
  approval card carrying the objection verbatim, under the title "ROSTER
  FROZEN -- drop to unblock?". Such a card is never auto-executed, whatever
  `autonomy_add_drop` says, because it is a move the reviewer vetoed and the
  point of it is to ask. Where no candidate exists at all the user is notified
  directly, and the message distinguishes a roster with room -- which the next
  lineup write seats him from, with nothing for the user to do -- from a full
  one, which needs a move in ESPN's own app.

### Fixed
- A recovered player still sitting on IR no longer costs the run its pickups
  silently. ESPN gates *every* acquisition behind it --
  `TRAN_ROSTER_ADD_IR_VIOLATION`, "No adds allowed until ineligible player in
  IL/IR slot is moved" -- which is a separate and earlier check than the
  active-slot arithmetic. On 2026-12-06 in Chairman's, Immanuel Quickley came
  back ACTIVE onto a roster with all 13 active spots taken, so the lineup
  layer could not seat him and reported him stranded; the reviewer then
  blocked every man cheap enough to drop for him, and the run went on to offer
  an ordinary swap regardless. The approval came back as a raw 409 traceback.
  Add/drop now stops before the pool read while such a player is on IR and
  says what unblocks the roster, and the preflight refuses an add by naming
  him. Bare drops and IR activations are untouched -- neither is an add, and
  they are how the block is cleared. The predicate reads the player's status
  rather than `ir_eligible`, which is also false for a player ESPN has itself
  pinned to IR with a queued activation.
- After a refused lineup write, add/drop now counts an active spot as taken
  when *either* ESPN's fresh read or the refused plan has the man off IR,
  rather than trusting the read alone. A refusal leaves two accounts of where
  everybody is and no way to tell which will hold -- and the rebalance that
  follows an approved add applies the plan immediately, before the next add of
  the same batch is priced. On 2026-12-03 in Chairman's the morning write was
  refused, add/drop correctly re-read 11 of 13 active spots with Towns and
  Quickley on IR, and offered two unpaired pickups; approving the first added
  Scoot Henderson and its rebalance brought Towns off IR into C, so three
  seconds later the second approval hit `roster is full (13/13 active spots)`
  and Toumani Camara was lost for the day.
- A slot-limit refusal *inside* the stepwise lineup retry no longer abandons
  the write. The step planner only ever fills a slot ESPN just reported empty,
  so overflowing one means the roster moved under us -- an IR ejection, which
  takes one refusal per ineligible player. It now re-reads and re-plans, up to
  twice per write and only when the roster actually changed. On 2026-12-03 in
  Chairman's the old behaviour wrote nothing at all and left two players with
  a game on the bench on a three-game slate.
- The empty-starting-slot alarm no longer fires on a slot the solver
  deliberately left empty. It measured occupancy against the league's slot
  table, which cannot tell a hole ESPN tore from a seat with no worthwhile
  occupant; it now measures against the solver's target. This reported a
  correct lineup as a failed write on 2026-11-25 and again on 2026-12-02, and
  because the check runs before the refused-IR branch it also pre-empted the
  recovery for that case -- a player ESPN would not put on IR stayed in a
  scoring slot instead of being benched, which matters when he is holding a
  slot the rest of the plan is waiting on.
- Notification deep links no longer break when the first notification that
  needs one is sent from the approval loop. `asyncio.run` cannot be called
  from inside a running event loop, and the resolution is lazy and its failure
  cached, so one approval tap on 2026-11-30 cost every later notification its
  tappable destination for the life of the process.
- A refused lineup write no longer leaves add/drop planning against the
  roster from the top of the run. ESPN can move a player while rejecting a
  packet, so a write that failed means the roster is *unknown*, not unchanged;
  add/drop re-reads it, and declines the run's swaps if that read fails. On
  2026-11-30 the old behaviour counted a man still on IR who had already been
  ejected into an active slot, offered a pickup with nothing going out, and the
  approval was refused by the preflight five hours later as "roster is full
  (24/24 active spots) and no drop was paired with this add".

- **A slot-limit rejection was retried from the roster as it was *before* the
  write, so the retry could address players where they no longer were.** A 409
  is not evidence that nothing happened: ESPN validates the whole transaction,
  and on its way to rejecting one it may correct the roster itself.

  2026-11-30, Dynassty. Zach Edey was parked on IR with his designation
  improved to DAY_TO_DAY, which no longer qualifies. The plan asked for
  `Edey IR->BE` among five moves; ESPN ejected him from IR into the first open
  seat -- UTIL, the very seat the packet had freed for Cam Whitmore -- and then
  rejected the packet with `Too many players in the UTIL slot`. The stepwise
  retry ran from the pre-write snapshot, so it still believed Edey was on IR.
  Every item it sent for him carried `fromLineupSlotId: IR`, which no longer
  matched, so ESPN discarded them with a 200; and `plan_lineup_steps`, ordering
  the batch around a UTIL seat it thought was about to open, gave up with "no
  safe order exists". Keyonte George had already left G and Brayden Burries
  never arrived, so **G stood empty** with the next sweep six hours away.

  The retry now re-reads the roster first, which is the rule the silent-drop
  path beside it already followed and the one `_set_lineup_stepwise`'s own
  docstring states: plan against what ESPN reports, never against what we
  asked for. The 409 path was the last place planning its first step against
  a fiction.

- **A player with no recent games was priced on his preseason projection
  alone, which put men who had not played all season at the top of the
  add/drop board.** `per_game_mean` anchors on ESPN's season projection and
  blends recent form in at `games / (games + 2.5)`. For a player with an empty
  last-15 split that weight is zero, so the projection passed through
  untouched -- and `p_play_for` then read the *same* projection's GP estimate
  as its durability signal, so nothing in the chain ever consulted whether he
  had actually played.

  On 2026-11-16 the Chairman's free-agent pool ranked Cam Thomas, Kevin Porter
  Jr., D'Angelo Russell and Cam Whitmore as its four best available players.
  Between them they had appeared in two NBA games all season. Whitmore had
  been assigned to the G League three days earlier and was priced at 0.90 to
  suit up; the app offered him for Jared McCain, who had played 14 games.

  `p_play_for` now also reads realized availability -- how many of the last
  fifteen days' games the player actually appeared in, against what a
  fully-available player managed over the same window -- and takes the worse
  of that and the status read rather than compounding them. Whitmore falls
  from 4th in the pool to 162nd. Players with an ordinary recent window are
  untouched, and the measure switches itself off when nobody has recent games,
  so it does not fire in the preseason, in opening week or over the All-Star
  break.

- **ESPN's `BE` count was read as a cap on the bench, which forced starts over
  the games-played cap.** `lineupSlotCounts` reports `BE` as roster size minus
  starting slots -- 10 + 3 for a 13-man roster -- and not as a limit on how
  many players may sit. ESPN lets a manager bench every player he owns. Read
  literally, a `BE` of 3 said only three could ever be benched, so a fourth was
  seated no matter what the optimizer thought of him.

  With a games-played cap that is how a lineup goes over one. On 2026-11-15 the
  Chairman's roster held 13 players, 11 of them with a game, against a budget
  of 7 games. The optimizer priced Jared McCain below `lambda` and wanted him
  benched; three players were already down, so it started him anyway -- eight
  bodies against a seven-game budget. Going over is not just a forfeited game:
  ESPN drops the overflow from the score (one game over cost this team 64.5
  points in matchup period 3) and the league's commissioner penalises it.

  Bench capacity now comes from `ids.effective_slot_capacity`, which sizes `BE`
  at the active roster and leaves `IR` alone -- that one is a real cap, on both
  its size and ESPN's own eligibility rule. Applied in the assignment, in
  `validate_target`, in the stepwise write planner and in `_preflight_lineup`,
  which had been rejecting a legal four-man bench outright.

- **ESPN silently refuses IR moves in both directions, and the app only
  guarded one.** The 2026-11-09 fix stopped it planning a move *onto* IR for an
  entry marked `FUTURE_TO_IR`. The mirror case went unguarded: a player already
  on IR whose activation ESPN has queued for a later period carries
  `FUTURE_FROM_IR`, and `IR -> <slot>` is discarded just as quietly. Caught
  live on 2026-11-11 -- the rebalance after an IR activation sent
  `George IR->SG; Rollins SG->BE`, ESPN applied the vacate and dropped the
  fill, and the SG slot stood empty through a game night while the write
  reported 200. Such a player is now pinned to IR as lineup-locked, so the
  optimizer does not build a lineup around a vacancy that never appears.

  ESPN sets these flags *in response to* the discarded request, so they block
  the second attempt and never the first -- which is why the roster read-back
  above is needed as well. And any refusal that leaves a **starting slot
  empty** now raises instead of warning: an unfilled slot scores zero, and the
  whole cost of this class of bug was that it looked like success.

- **Found the cause of the `Too many players in the SG slot` refusals: ESPN
  returns 200 for lineup items it silently does not perform.** Caught live on
  2026-11-11. The app sent `Murphy SG->IR`, ESPN answered 200 and recorded the
  item as `SG -> SG` -- a same-slot no-op -- so Murphy never left SG, and the
  next write putting George into SG was refused for holding two players in a
  one-deep slot. ESPN's arithmetic was right throughout; the app was planning
  against a vacate that had never happened. ESPN's own transaction record is
  no help either: `Jackson IR->BE; Murphy BE->IR` came back 200 with both
  items recorded as executed and a roster read seconds later had Murphy back
  on the bench. And there is no error text to match on -- an ineligible player
  drew an explicit 409 naming the reason, while this was dropped without a
  word four times running.

  So `set_lineup` now **reads the roster back after every write** and treats
  any player who is not in the slot that was asked for as a refusal, reported
  by name and by where he actually is (`WriteResult.unhonored`). The stepwise
  retry re-plans from that read-back instead of from what it assumed its last
  write did, which is what stops the cascade. A refused move *to IR* for a
  player still in a starting slot is re-aimed at the **bench** -- the solver
  wanted him off the floor, and the bench is reachable where IR was not, which
  also frees the slot the rest of the plan is waiting on. A refusal with no
  fallback is abandoned and the moves depending on it are reported as
  unreachable, rather than sent to be rejected. `_find_cycle` no longer
  returns a single doomed move when no ordering can free a slot; the planner
  says so and the retry stops with what landed.

- **A slot-limit refusal no longer costs the day's lineup.** On 2026-11-10
  ESPN refused the morning write in Chairman's three times with `Too many
  players in the SG slot (maximum 1)` -- for a target holding exactly one
  player in SG, against a roster whose SG was empty. Probing the live API
  afterwards eliminated every candidate cause: item order is irrelevant, an
  in-transaction swap is accepted, an off-IR move into a slot vacated in the
  same transaction is accepted, a refused IR move reports itself as an IR
  error, and a write to a non-current scoring period is refused with its own
  distinct message. Rather than guess, `set_lineup` now responds to a
  slot-limit refusal by re-sending the same target as a short series of
  transactions ordered so each move lands in a slot that is *already* empty
  -- which cannot overflow under any counting rule or item order. A rotation
  with nowhere to stage through has no safe serialization and is sent whole,
  which ESPN accepts. A step that fails too raises with the moves that landed
  and the ones that did not, named.

- **A lineup write now logs its items before sending them.** A refused
  transaction leaves nothing behind on ESPN's side -- no row, no echoed
  items -- so the only evidence of the 2026-11-10 failures was the slot ESPN
  named. Every write now logs each move by player name and slot first.

- **The roster read names the period the write will use.** ESPN's read and
  write sides do not roll over to a new scoring period together: at 09:00 on
  2026-11-10 the settings read still said period 21 while the write endpoint
  had already moved to 22. An unqualified roster read during that window
  returns the *previous* period's lineup, so every `fromLineupSlotId` sent
  describes yesterday -- that morning including a player ESPN had already
  moved to IR overnight on a queued `FUTURE_TO_IR`. The three reads that feed
  a lineup write now pass the corrected period explicitly.

- **One ineligible IR move took a whole league's lineup write with it.** The
  roster entry's `injuryStatus` is a different field from the player's: the
  player's carries the medical status, the entry's carries the transaction
  state. Only the player's was read. On 2026-11-09 Keyonte George read as
  `OUT` with slot 13 offered, so `ir_eligible` came out true and the optimizer
  planned `UTIL -> IR` to free a seat for Zach Edey. His entry said
  `FUTURE_TO_IR` -- ESPN had queued him for IR in a later period and would not
  take him now, and said so only by **returning HTTP 200 and discarding the
  move**. The UTIL seat never opened, the paired `BE -> UTIL` overflowed it,
  and ESPN rejected the transaction with `TRAN_ROSTER_SLOT_LIMIT_EXCEEDED`.
  `ir_eligible` now also requires the entry to read `NORMAL`, which players
  already on IR do. A player we must not move to IR is treated as an ordinary
  player and, being Out, gets benched -- the outcome we wanted, and one ESPN
  accepts.

  The same silent discard hit the other league without any error at all: the
  transaction returned 200, the app recorded success, and an Out player stayed
  in the PG slot. Worth noting for anyone tempted to add naive post-write
  verification: ESPN's read API lagged a successful write by over a minute in
  testing, so comparing the roster straight after a write produces false
  alarms.

- **Removed the three branches that implemented the exhausted-cap bug.** The
  shadow price was only half of it. `pipeline` gave every playable player a
  reduced cost of `-1.0` while players with no game kept `0.0`, so the
  assignment actively preferred the men who were not playing; `addrop` valued
  every acquisition at zero and refused to propose one. All three rested on
  games past the cap being worthless. They are not: across 36 team-weeks in
  both leagues, reconstructed from ESPN's own historical lineups, the official
  matchup total equals the plain sum of the starters' scores in every single
  case -- including nine team-weeks that finished over the cap. A new test
  asserts `shadow_price` never returns infinity for any input, which is what
  makes removing the branches safe.

- **An exhausted games cap benched players who were playing.** Once usage
  reached the cap the shadow price went to `+inf`, which dropped every
  candidate from the assignment and backfilled the starting slots with players
  who had no game that day -- a guaranteed zero. It is now priced at `0`.
  Starting weakly dominates benching once the cap is blown: strictly better if
  ESPN still scores the over-cap game (which measurement supports -- official
  `totalPoints` equals the plain sum of starters, including a 44-game week
  against a cap of 38), and exactly equal if ESPN discards it. There is no
  reading under which `+inf` wins. This was latent until the cap fix below
  started reporting the real, lower caps; it then fired live in both leagues,
  benching Walker Kessler, Trey Murphy III and Daniel Gafford for three
  players who were not playing.

- **The games-played cap varies by week, and was being read as a constant.**
  ESPN's `lineupSlotStatLimits.limitValue` is a rate *per game day*, not a
  weekly total, and ESPN assigns no scoring period to a date with no NBA
  games. The cap is `round(limitValue * game days in the matchup period)`.
  `solve/budget.py` multiplied by a fixed seven instead, on a written
  assumption that the cap "is still 40 even for a six-day opening week" —
  which was never tested against what ESPN enforces, and is false.

  Matchup period 3 (2026-11-02..08) contained election day. The real cap was
  **38** for the 11-starter league; the app priced **44**, and the team
  finished the week at **39/38 GP**, over the limit, with ESPN's own app
  showing it. The opening week was the same mistake: six game days, cap 34/38,
  priced 40/44.

  Verified against `cumulativeScore.statBySlot["15"].limitExceeded` for every
  team in both leagues across all three completed matchup periods — six
  brackets of (highest unflagged, lowest flagged), six agreements. No other
  rounding fits all six: ceiling breaks the 10-starter rows, flooring breaks
  the 11-starter ones.

  This is not a small correction going forward. The first eight matchup
  periods of 2026-27 have 6, 7, 6, 7, 7, 6, **4** and **2** game days — the
  last two being the NBA Cup knockout stage, which ESPN excludes from fantasy
  entirely. Those weeks cap the 11-starter league at 25 and 13.

  `matchup_cap` now takes a required `game_days` keyword with no default, and
  `cap_for(settings, calendar, matchup_period)` derives it from the live
  calendar. `remaining_budget` takes the cap rather than recomputing it, so
  exactly one place knows how a cap is derived.

### Added

- **Tip-off lineup sweeps.** The 09:00 run is blind to everything that happens
  in the seven hours before the earliest tip. `sweep.py` schedules a
  lineup-only re-check 45 minutes before each distinct tip-off on today's
  slate, restricted to games involving NBA teams we have a player on, with
  tips inside 20 minutes of each other sharing a sweep.

  Measured first. Across every completed scoring period of 2026-27, counting
  days a player in a starting slot recorded zero while his NBA team played:
  Chairman's had 3 such days and **0** where a legal substitute existed;
  Dynassty had 3 and **2**, worth **45.0 points**. On 2026-11-04 Trey Murphy
  III held Dynassty's `F` slot at zero while Bobby Portis (24.5) and Ziaire
  Williams (23.5) sat on the bench, both `F`-eligible with games. ESPN said
  `PROBABLE` at 09:00 and `OUT` the next morning. The same scratch cost
  Chairman's nothing, because its only other `F`-eligible men were already
  starting and its two bench players with games were guards — which is why a
  sweep re-runs the optimizer instead of patching the slot.

  Deliberately lineup-only: no pool read, no reviewer call, no approval
  notification left unanswered while the game tips. Both recoverable incidents
  this season were solvable from the bench, re-seating is reversible where an
  acquisition is not, and it makes a sweep safe to repeat. `lineup_locked`
  already keeps it off anyone whose game has started, and the games cap is
  priced by the same solver the morning run uses.

  Notifies only when it actually moves someone. `runs.kind` distinguishes a
  sweep from the day's run, so an afternoon sweep cannot convince the startup
  catch-up that the 09:00 run happened.

### Fixed

- **A run time that passes while the app is stopped is no longer lost.**
  `AsyncIOScheduler` keeps its jobs in memory: they are registered afresh at
  every container start and the next fire is computed from *now*, so a fire
  that lands while the process is dead was simply dropped. The
  `misfire_grace_time=3600` already set does not cover this -- it forgives a
  scheduler that was running and busy, not one that did not exist -- and
  nothing logged an error, so the only symptom was a day on which no lineup
  was set.

  Not hypothetical. On 2026-11-04 Home Assistant's own
  `resolution.fixups.system_execute_reboot` rebooted the Green at 09:12:09 to
  commit an OS update and the add-on was down until 09:15. That day's run had
  finished at 09:00:31 and survived by eleven and a half minutes. HA picks
  that moment itself, so the margin is luck.

  `Autopilot.missed_run` now reads `Store.last_run_started` at startup and
  runs once if a time has gone by today with no run started after it. Bounded
  twice: only today's times, because replaying yesterday's plan writes into a
  scoring period that has closed; and only within `CATCHUP_GRACE` of six
  hours, because the earliest NBA tip-off is seven hours after the 09:00 fire
  and a later catch-up would be seating players ESPN is about to lock. The
  test is `last_run >= due` rather than "a run happened today", which is what
  makes repeated restarts -- three in four minutes on the day this was found
  -- run it at most once.

### Added

- **A projection whose role assumption has gone stale is now reweighted.**
  `solve/role.py` compares the minutes a player is actually getting against the
  minutes ESPN projected him for. Past a 3-minute deadband the weight on his
  recent form rises toward 0.90, reaching it at 12 minutes, and the window read
  switches from the last 15 days to the last 7 when the shorter one shows the
  role is still moving.

  The existing form shrinkage answers *how much of a small sample should I
  believe* and is measured and untouched. This answers a different question that
  looks identical from outside: *is the thing I am shrinking toward still true*.
  ESPN projected Nikola Jovic at 24.6 minutes a night; he plays 13.2. That
  projection is not a noisy estimate of his current role, it is an accurate
  estimate of a role he no longer has.

  Minutes rather than points, because points move when the player changes *or*
  when the ball bounces and minutes move only when somebody decides. Measured
  on **1,588 player-days** this season, within player: fantasy points run
  **+1.33 per extra minute**, R² 0.255, linear from −12 to +10 minutes. Scored
  against what players then did over three games on 31 player-seasons: MAE
  **4.45 → 4.09**, RMSE **5.59 → 5.50**, and MAE **4.14 → 3.30** on the thirteen
  the rule moves. Both metrics had to improve; an earlier version cut MAE and
  raised RMSE, which is the wrong trade for a rule that benches people.

  Three guards, each of which cost accuracy when absent: ACTIVE players only
  (Jaren Jackson Jr's last-7 was one 10-minute game he left injured — read as a
  demotion it moved his value from 34.3 to 16.0 against an actual 30.7), a
  minimum of three games in the window, and the deadband.

- **Who else is missing from a player's NBA team is now read and reported.**
  `EspnRead.pro_team_players` pulls every player on every NBA team the rosters
  touch — injury status and season minutes — in **one** request per run, via
  `filterProTeamIds` on `kona_player_info`. `solve/absence.py` turns that into
  "a starter-sized hole is missing from his rotation", which goes on the swap
  card and into the reviewer's brief.

  This is the signal the rule above structurally cannot see. Anfernee Simons'
  recent minutes are *below* his projection, so it shrinks him, while his actual
  production is far above both — LeBron James and Joel Embiid have been sitting
  and the vacated minutes land on him. No backward-looking window contains
  tonight's absence.

  **Reported, not priced.** Fitting vacated team-mate minutes against minutes
  actually gained, on 246 team-days, gave a slope of **+0.014** with buckets in
  no order at all. That is a measurement failure, not an absent effect — the
  proxy bundles injured with rested, the archive sees only one to six of a
  nine-man rotation, and position is everything, so averaging over positions
  cancels the effect. Rather than invent the coefficient, the app states the
  fact and leaves it to the layer that can reason about position.

- **A healthy player stuck on IR is now bought a roster spot.** ESPN withdraws
  a player's IR eligibility as soon as he is healthy but does not move him, and
  on a full active roster there is no legal slot for him to return to. The
  lineup layer may not drop anybody, so it forced him back onto IR every
  morning and reported it to a notes section nobody was reading.

  `solve.addrop.plan_ir_activation` is the decision that was referenced from
  three docstrings and never written. It proposes a **drop with no add**,
  priced through the same `_pricer` and `_droppable_set` as every other drop —
  so `never_drop`, today's starters, the keeper gate and the rest hold here
  too. Someone else on IR is never the drop; that frees an IR slot, not the
  active one. It spends no acquisition, and it does not count against
  `addrop_max_moves`: a roster that cannot field a player it owns is not churn.
  When the returnee is worth less than anyone droppable, nothing is proposed
  and the note names him, because giving away a player you own is the owner's
  call and not the app's.

  Found on both live rosters at once. Alperen Sengun — `ACTIVE`, no longer
  IR-eligible, second-most valuable player on one of the two teams — spent a
  week in an IR slot in **both** leagues, including a 42-point game in 33
  minutes that counted for neither. On the live rosters the new decision prices
  the fix at **+93.1** points this week in the dynasty league and **+70.7** in
  the redraft one, and the week after that is the same number again.

  The *drop* is retried when the reviewer blocks it, up to `MAX_IR_REVIEWS`
  candidates, cheapest first. On the morning this shipped the reviewer blocked
  dropping Jakob Poeltl and was right to — *"a one-game shoulder sit, not a
  long-term absence"* — and with one shot per run that single sound veto would
  have left the returnee on IR for another day, which is the whole failure the
  feature exists to stop. A reviewer that cannot be *reached* stops the search
  instead: that is not a judgment about the man leaving, so the next candidate
  would be withheld for the same non-reason.

### Added

- **A decision now says it is working.** *"no way to know something s
  processing"* — and there wasn't. Approve posts a form, the server writes to
  ESPN, an accepted add/drop then re-reads the roster and re-plans the lineup,
  and only then does the 303 come back and the page reload. Five to fifteen
  seconds, and in between the plain form post showed nothing at all; inside
  Home Assistant's ingress iframe the browser's own loading indicator is not
  visible either, so a tap produced a card that sat there looking untapped.

  The tapped button now carries a spinner and **Working…**, the card dims and
  goes `aria-busy`, and every decide button on the page is disabled until the
  reload lands — a second submit mid-flight replaces the first navigation, so
  the user would see one decision's result with no sign of the other, and both
  were already sent.

  Deliberately **not** a fetch and never `preventDefault`: the post and the 303
  remain the only things that decide anything, so with JavaScript off the page
  behaves exactly as it did. And the card is not removed, because a removed card
  claims the move went through — a claim that can be wrong here, since the
  approval can be refused or ESPN can reject the write and the proposal ends
  `FAILED` with an error worth reading. "Working" is true of every outcome; the
  reload says which one it was, and the queue lists only `PROPOSED` rows so a
  card that did go through disappears on its own.

### Fixed

- **The scoreboard's games line read backwards.** It printed `used + today`
  under the words *"N games after today"* — a count of what will have been
  **spent**, wearing the grammar of what is **left**. *"20 games left? im going
  to be way under the limit?? is this right"*. It was not: ten of forty spent
  with thirty-three still playable, so the cap binds and three good games have
  to sit — the opposite of the worry the label created.

  The panel now names both halves, because which of them is smaller is the
  entire question: `30 left · 33 playable`. Left is budget, playable is the
  games the roster can still start before Sunday with each day capped at its
  starting slots. More playable than left is the ordinary case. **Fewer
  playable than left** means the allowance goes to waste, which is the one
  worth acting on, and it says `only 12 playable of 30 left` in red.

  `LineupPlan.startable_left` carries the second number out of the cap pricing
  that already computes it, through a new nullable `scoreboards` column. Rows
  written before it existed fall back to the old sum, said the right way round:
  `16 of 30 used after today`.

- **Being in today's starting lineup no longer protects a player from being
  dropped.** *"its 9 fucking am when this runs"* — the block was justified as
  "his game may already be under way, and a drop that empties a started slot
  cannot be undone", and neither half survives: the run fires at 09:00 and the
  earliest NBA tip-off is seven hours later, ESPN's own `lineupLocked` is what
  catches a game that *has* started and is checked separately, and a proposal
  expires after six hours — before tip-off — so within its own lifetime the risk
  cannot materialise.

  What it cost was the candidates. The lineup plan has just promoted the best
  available men into starting slots, so the block removed exactly the players
  most worth comparing. In the test fixture it made the app give away a player
  worth 30 a game in order to protect one worth 5.

  It was never needed to keep a good starter safe, either: the surplus already
  prices what losing his starts costs. Toumani Camara, starting, priced at
  **+29.8** against **+21.1** for a bench player — the most expensive of three
  candidates rather than the cheapest. Lifting the block took the redraft
  league's droppable pool from 5 of 15 to all 15 and changed the chosen drop not
  at all.

  The one genuine cost is the emptied slot, which `_rebalance_after_swap`
  refills by re-planning the lineup. That repair is gated on `autonomy_lineup`,
  so the block is still applied when it is off — there, nothing would fix the
  hole. `Candidate.starting_today` carries the fact to the reviewer regardless,
  since dropping a man in today's lineup is something it should know.

- **A player on no NBA team was protected from being dropped, and had been all
  season.** *"why has he been on the team the whole year without being on a
  team lol"* — Jaden Ivey and Cam Thomas both carry ESPN `proTeamId` 0. Nobody
  has signed them, so they cannot be started by anybody and cannot score. They
  were holding two of twenty-four spots on the dynasty roster.

  Every other signal said they were fine. `p_play` is the healthy 0.75 prior,
  because availability is read off an injury designation and they have none.
  Their per-game values are **32.3** and **39.3**, because ESPN's preseason
  projection was written while they still had teams and still says 62 and 65
  games. That ranked them 20th and 23rd of 27, so the keeper gate — whose whole
  premise is "this player has value beyond this week" — *protected* them.

  `Candidate.on_nba_team` is now its own fact, because none of the others catch
  it: only the game count knows, at zero, and that is also what a man on a bye
  week looks like. A teamless player is droppable whatever the keeper gate says,
  and sorts **first** among equal-surplus drops in both `_pair_key` and
  `plan_ir_activation` — ahead of `p_play`, which would otherwise put him behind
  every genuinely injured player and behind anyone with a lower projection. The
  reviewer is told plainly, since without it it is being asked to approve giving
  away a 32-point scorer.

  The two decisions now state that ordering once instead of twice, which is how
  they came to disagree about who was expendable. On the live roster the IR
  activation went from proposing Nikola Jovic — who can play — to Jaden Ivey,
  who cannot.

- **Documented the deploy trap that shipped the previous fix as a no-op.**
  `POST /store/reload` fails intermittently with an empty `unknown_error`, and
  when it does the Supervisor's cached repository stays at the previous commit
  and the rebuild builds *that* — while the add-on stops, restarts and logs
  every sign of a successful deploy. The cap fix below was pushed, rebuilt and
  "deployed" at 09:55 on 2026-11-02; the 09:58 run still priced a game off the
  cap at 33.21 where the new code gives 0.00. `docs/DEPLOY.md` now records the
  retry loop and the rule that follows from it: verify a number only the new
  code can produce, because the add-on pins `0.1.0` and `update_available` is
  always false however far behind the image is.

- **The games-played cap read as two-thirds spent on the first day of the
  week, and that is what was actually benching playable men.** ESPN fills
  `cumulativeScore.statBySlot` as games finish, so on day one of a matchup
  period it is empty — a reading of **zero**, not a missing reading. `usage.py`
  treated it as missing and reconstructed the number from a season-games-played
  delta against a stored baseline. On 2026-11-02, day one of matchup period 3,
  that delta came back **23** of a 44-game cap in the dynasty league and **21**
  of 40 in the other, from a baseline belonging to an earlier week.

  So `lambda` was 33.21 with 21 games "left" instead of 44, and the optimizer
  was right to ration on the numbers it had: two of eleven starting slots went
  to men with **no game that night** while Ace Bailey, VJ Edgecombe, Payton
  Pritchard and nine others sat with games. ESPN's own counter for the period
  was `{}`, and for the period just finished a tidy 44 of 44.

  And the mechanism behind the stale baseline, which took finding because both
  halves of it look impossible together: the row was flagged as a week's first
  day *and* recorded on a day that week does not contain. The season grid is
  rebuilt from ESPN's scoring-period dates on every run, and early in a season —
  when few dates exist — it can put a week boundary in the wrong place. A
  baseline written under that calendar is permanent, because
  `Store.record_gp_snapshot` is `INSERT OR IGNORE` by design: the useful reading
  is the earliest one in the week and a later run must not overwrite it. So a
  baseline is now checked against today's calendar by the scoring period it
  records, which is certain, rather than inferred from the size of the delta,
  which is only a net.

  Three fixes. An empty counter on the period's first day now reads as zero —
  recorded **after** the baseline snapshot, never before, because the first day
  is the only moment a baseline can be captured and returning early would trade
  one correct zero for a week with no baseline at all. And the season-delta is
  now bounded by `days elapsed x starting slots`, which a start cannot exceed
  however the week has gone; above it the baseline is from the wrong week and
  is refused with a note that says so.

  This was the real cause of the idle starting slots. The per-day candidate cap
  below is a genuine and separate fix — it took the dynasty candidate list from
  91 entries to 57 — but with the budget reading 21 instead of 44 the cap still
  bound hard, and that is why the first deploy appeared to change nothing.

- **`lambda` now reaches the logs.** It is the single number that decides
  whether a playable man sits, and it was going to the status page only — the
  logs carried it incidentally, inside an add/drop rationale, and only on runs
  that happened to propose a swap. A run that benched four players for the cap
  left no record of the price it benched them at. `pipeline.plan_lineup` now
  logs `games cap: … startable player-game(s) of … scheduled, lambda …`, which
  also serves as the standing deploy canary.

- **The games-played cap was priced against starts no lineup could make, and
  it cost points every night.** `pipeline._cap_candidates` emitted one entry per
  player-game left in the window with no per-day ceiling.
  `budget.shadow_price` sorts those by value and reads off the marginal one the
  budget reaches, so an entry for a game that cannot be started at any price
  pushes that margin up and makes every real opportunity look dearer than it is.

  On 2026-11-02 the dynasty roster produced **91** candidate entries of which
  only **57** were startable — four days carried 25, 23, 17 and 13 players with
  games against 11 starting slots — and `lambda` came out at **25.72** where the
  correct answer was **0.00**. The cap was not binding that week at all: 42.3
  expected games against a cap of 44. The optimizer rationed it hard anyway, and
  the result was visible in the live lineup: **two of eleven starting slots went
  to men with no game that night** while Ace Bailey, VJ Edgecombe, Payton
  Pritchard, Trey Murphy III and nine others sat on the bench *with* games. The
  week before, the same bug left ten of eleven slots idle on 2026-10-27 and nine
  on 2026-11-01, and both leagues finished under the cap they were being
  rationed against — 43 of 44 and 38 of 40.

  Each day is now capped at its starting-slot count, keeping that day's
  highest-valued players, with today's locked starters seated first because
  their games are already spent. Position eligibility is still not modelled, so
  the ceiling remains an upper bound — deliberately, because over-counting
  prices the cap too high and wastes points while under-counting forfeits games
  outright, and three teams in the dynasty league threw away 141, 137.5 and 40.5
  points to the cap in a single week.

  After the fix both leagues fill every starting slot with a man who plays:
  11 of 11 and 10 of 10, against 9 of 11 before.

- **A lineup move's reasoning said "last-15" whichever window it read.** Now
  that the blend can read the last 7 days, naming the wrong one is worse than
  naming none: a reader checking the number against ESPN's own card finds a
  different one and concludes the model is broken. The window is named from the
  projection, and the role change is appended as the reason the weight is what
  it is.

- **A starting slot was priced off players who cannot start.**
  `solve.addrop.slot_prices` ranked the whole roster, IR occupants included, to
  find "the worst player currently filling a starting slot" — but a man on IR
  fills nothing and is not who a newcomer displaces, so the price came off a
  player who was not in the running for it.

  Worst on the decision where the IR man is the subject: in
  `plan_ir_activation` the returnee is on the roster being priced, so he set
  the very threshold his own surplus was measured against. Two starting slots
  and a returnee second-best by value priced the slot at exactly his value, his
  surplus came out `0.0`, and an activation worth fifty points a week was
  declined by arithmetic that looked, in the notes, like a considered judgment.

- **`judge.build_prompt` crashed on any plan without an add.** It read the
  incoming player off `plan.add.player_id` unconditionally; the only decision
  that produces no add is the one above, so the `AttributeError` stayed latent
  for exactly as long as the feature was missing. The returnee now arrives
  under `COMING OFF IR`, with the prompt saying he is already ours and that no
  acquisition is being spent — a reviewer shown a bare drop is being asked
  "should we give this man away?", which is a different question and a much
  easier no.

- **Three places named a move by reading `decision.add.name`**, and a fourth
  called it "the acquisition". All four now go through one `_swap_label`, so a
  notification about an activation names the player coming back and the player
  leaving instead of neither.

- **The card said "Add / drop" over a single outgoing name.** `ADD_DROP` is one
  database word for two unrelated moves. An activation now renders as
  *Activate off IR* with a leg of its own for the returnee, tagged `off IR`, on
  the incoming side. Rendered through the old path it read as a drop for
  nothing, which is the one thing it is not.

### Changed

- **The reviewer's reasoning is on the card, not only in the run log.** It was
  only ever shown when the reviewer attached a *caveat*. A swap it had read in
  full and cleared without reservation carried nothing — so the commonest
  outcome, a clean approval, produced a card indistinguishable from one no
  reviewer had ever seen: *"dont see any ai analysis on this one. why?"*

  Open *Show details* and the approval now reads under `Reviewer's read:`,
  with `Reviewer's caveat:` after it when there is one. Still appended, never
  substituted: the computed arithmetic stays on the card and stays first, per
  the invariant on `models.Move.rationale`. A card with neither line now means
  what it looks like — nobody reviewed that swap.

### Added

- **Where the game actually is, on every roster row.** A tip-off time that has
  passed is the one thing on a row that is certainly no longer true. Once a
  game starts it is replaced by `@NYK · Q2 1:16 · 25-20` — his team's score
  first — and the minutes he has played appear under his points as `17m`.
  Also `Half`, `End Q3`, `OT 2:11` and `Final`. On the lineup editor and the
  matchup sheet both.

  12.0 in six minutes and 12.0 in thirty-six are the same cell and opposite
  facts, which is what the minutes are there to settle. They come off the same
  ESPN stat row the day's points already came from, so they cost no request:
  `_day_points` became `_day_row` and the caller reads two fields instead of
  one.

  The quarter and the score come from ESPN's public NBA scoreboard at
  `site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard` — a
  different host from the fantasy API, no cookie, nothing private on it. The
  two disagree about what a team is *called* (the scoreboard says `NY` and
  `SA` where the fantasy API says `NYK` and `SAS`) and agree about its **id**,
  so the join is the id and the abbreviation is never read. Cached for 25
  seconds, short because a game clock is the one thing on these pages that is
  wrong the moment it is stale; read only for today, because ESPN answers for
  the current slate and asking it about Thursday would file tonight's clock
  under Thursday's games. A scoreboard that cannot be read costs the clock and
  nothing else.

  A live game also beats an injury tag on the line, but only once he has
  minutes on the board: "Day-to-day" is a guess about today that minutes have
  answered, while a man who is out should keep saying so as his team plays
  without him.

- **The player card.** Clicking a name now opens his card over the page you
  were on, instead of sending you to ESPN: season and trailing 7/15/30-day
  averages, a game log of every game he has played with the fixture and what
  he scored, and Rotowire's recent notes with ESPN's "Spin" on each.

  The numbers are ESPN's own `appliedTotal` and `appliedAverage` under the
  league's scoring, not recomputed here, so the card can be held up against
  ESPN's own and agree with it — including the rounding, which is half-up
  rather than Python's half-to-even (`"%.1f" % 7.25` is `7.2` here and `7.3`
  there).

  Fantasy points lead both tables rather than closing them as they do on
  ESPN. Eight numeric columns do not fit a phone, so the table scrolls, and
  ESPN's order puts the one column it is read for off the right edge. Pinning
  it there with `position: sticky` was tried first and is worse: the pinned
  cell sits over whichever column is beneath it and the numbers show through
  around its edges.

  Built on two endpoints. `view=kona_playercard` on the league returns the
  aggregate splits **and no per-game rows at all** — 7 stat blocks instead of
  88 — unless the `X-Fantasy-Filter` carries
  `filterStatsForTopScoringPeriodIds`; neither `filterIds` alone nor the
  `scoringPeriodId` query parameter is enough, and the failure is a 200 with a
  silently empty game log. The filter was read off ESPN's own request by
  hooking `XMLHttpRequest` and opening the card, not guessed. News comes from
  the public, cookie-free
  `site.api.espn.com/apis/fantasy/v3/games/fba/news/players`, whose `v3` shape
  nests the feed one level deeper than `v2` did.

  The dialog is a progressive enhancement over a real page at
  `player?league=…&id=…`: no JavaScript, an unsupported `<dialog>`, a failed
  fetch or a modified click all fall through to navigating there.

### Changed

- **The add/drop reviewer is shown who a player *is*, in keeper leagues.** Age,
  NBA draft year and draft slot, from ESPN's public athlete record.

  The reviewer's best signal was ownership share, and on this question it reads
  backwards. Most leagues are redraft leagues, so a nineteen-year-old lottery
  pick is held in very few of them **because** he is not producing yet, and to
  anything that can only see ownership that is indistinguishable from
  "replaceable". The system prompt now says so, and says what to do about it: a
  high pick in his first or second season is a hold by default, a cold start
  being the ordinary beginning of a career rather than evidence of anything. It
  cuts both ways — a journeyman in his tenth season who is hot this fortnight
  is not a dynasty asset, and the reviewer will now give up points this week to
  take a prospect over him.

  Checked against the live reviewer on three shapes. A 20-year-old fifth pick
  going out for a 31-year-old journeyman was blocked both before and after, but
  only the "after" blocked it for the right reason — without the bio it
  reasoned from a fantasy ADP of 149 and called that "taken as a real asset",
  which is a late-round flier. The case that actually needed this is a prospect
  with *no* fantasy market at all: 1% owned, no ADP, no preseason rank. There
  the reviewer had nothing to work with, and with the record it blocks on
  "19-year-old, 2nd overall pick in his first NBA season". A genuinely
  replaceable 30-year-old second-rounder for a +22 upgrade is still approved,
  and the reverse trade — giving up 5 points this week for a 20-year-old
  seventh pick — is now approved where it would not have been.

  The record is public and cookie-free, cached for a week, and fetched only for
  the two players in a swap and only in a keeper league. The redraft league is
  never shown it: next season does not count there, so a player's age is not a
  fact about his value. Nothing in `solve/` reads it, deliberately — how old a
  player is has no bearing on who should start tonight, and letting it reach
  the optimizer would be a way of quietly playing for next season with this
  week's lineup.

- **Recent form now counts from the first game instead of the tenth.** The
  model blended ESPN's season projection with the last-fifteen-days split only
  once a player had ten games behind him, then on a `games/82` ramp capped at
  half. Below ten games it used the projection alone — which meant that for the
  first three weeks of a season it could see nothing of that season at all. On
  2026-10-28, game four, that started Cam Whitmore (7.8 points a game on 7.5
  minutes) over Keyonte George (44.6) and kept Jakob Poeltl (12.7) in the
  starting five over Ace Bailey (36.0), because the only evidence it would read
  was a projection written before any of them had played.

  The gate is gone. The weight is now `games / (games + 2.5)` capped at 0.75,
  shrinkage against a 2.5-game prior, the same shape already used for the
  double-double bonus rates.

  2.5 is fitted, not chosen. Over the 2023–2026 seasons, for every player with
  a projection and enough season left to score against, the blend of
  (projection, first N games) that best predicts his next twenty games was
  fitted at N = 2, 3, 4, 5, 6, 8, 10, 15 and 20 on about 1,300 players per
  bucket. The best weight runs from 0.45 at two games to 0.90 at twenty, and
  the implied prior strength sits between 2.2 and 2.7 games at every horizon.
  At four games the fitted optimum is 0.60 against the 0.00 that was being
  applied, and it cuts RMSE from 8.3 to 6.3 points a game.

  The cap is deliberately short of the fit. What the fit measured is first-N
  games against the next twenty — the early-season case, which is the one that
  was broken. What the model actually blends is the last-fifteen-days split,
  and by March that is a seven-game window against a projection ESPN has been
  updating all season, which is a different comparison and an unmeasured one.

  The weight also now keys off the **recent split's own** games rather than the
  season's. They are the same number in October and they are not in March, and
  weighting a seven-game window as if it were sixty is how a fortnight takes
  over a season.

  On the live roster this moves Poeltl 36.3 → 22.7 and Whitmore 31.6 → 20.7,
  both out of the starting lineup, and George 32.5 → 39.5 and Bailey 30.7 →
  33.5, both comfortably into it.

### Fixed

- **An IR activation silently took the roster spot the next add was offered
  into.** Add/drop runs after the lineup write, deliberately, and it was handed
  the roster read at the *top* of the run. Most of that staleness is harmless —
  which bench a man sits on does not change whether he can be dropped — but IR
  is not an active roster spot, so a player the lineup has just activated has
  consumed one, and `active_roster_use` counting his old IR slot reports room
  that is gone.

  On 2026-10-28 it did, in both leagues in the same run. The lineup brought AJ
  Dybantsa off IR at 09:36:01; two seconds later add/drop counted 12 of 13 and
  offered Toumani Camara as a free pickup into the open spot; forty minutes
  later the approval reached `_preflight_add_drop` and ESPN's own count said 13
  of 13 — *"roster is full (13/13 active spots) and no drop was paired with
  this add"*. The preflight did its job; the offer should never have been made.

  `starters` was already derived from `plan.target` for exactly this reason,
  with a comment saying so. The slots now come from there too. The correction
  lives inside `_consider_addrops` beside that line rather than at the call
  site, and defaults to on, so a caller who forgets the flag errs towards
  declining a legal add rather than offering an illegal one. `_apply_lineup`
  returns whether ESPN took the write, so a failed lineup write leaves the
  roster read as it was.

- **The games-played cap was priced against the wrong number, and it was
  benching the best players on the roster.** Games used this matchup period is
  read two ways: `statBySlot`, the counter ESPN enforces the cap against, and
  a reconstruction from the season-to-date total minus a baseline snapshot.
  When they disagreed the larger won. The argument for that was asymmetry —
  over-counting costs a marginal start, under-counting costs a legal lineup —
  and it assumed the two readings were equally plausible. They are not. The
  reconstruction rests on a baseline snapshot taken at the right moment *and*
  on this app's **derived** matchup-period boundaries, derived because ESPN's
  own `matchupPeriods` map is self-referential and demonstrably not what ESPN
  is using.

  2026-10-28 was the first day the two could differ — before that,
  matchup-to-date and season-to-date are the same number by construction — and
  the reconstruction lost in both leagues at once: `statBySlot` said 10 and 8,
  the delta said 25 and 18. Counting the lineups of every completed scoring
  period of the matchup period by hand gave 10 and 8.

  The cost was not marginal. Pricing a 44-game cap as 19 games from exhaustion
  when 34 remained put the shadow price at 32.8 points a game, which benched
  Keyonte George (31.4 projected, **44.6 actual** over his four games), benched
  Ace Bailey (29.6 projected, **36.0 actual**), left a UTIL slot empty and left
  three starting slots occupied by players with no game or ruled out. With the
  enforced counter the price falls to 25.9 and all of them start.

  `statBySlot` now wins any disagreement. The reconstruction is still computed,
  logged and reported, because a reconstruction that disagrees is how this was
  found.

- **The player card's edges.** Three things on a phone, all of them the card
  looking broken where it was only being cut off.

  The facts beside the headshot were an even grid, so every column was as wide
  as the widest label and a manager called "Brendan Bridges" wrapped onto a
  line of its own inside a column with room to spare either side of it. They
  are a wrapping strip now, each fact as wide as it needs to be. The close
  button's width was reserved down the whole hero rather than only beside the
  name, which was costing that strip a column.

  Both stat tables and the dialog body cut their content off flush at an edge
  with nothing to say it scrolls — a sentence sliced in half at the bottom of
  the dialog, a column sliced down the middle at the right of the table. Both
  now carry scroll shadows, drawn the CSS-only way: a pair of cover layers
  attached to the content (`local`) sit over a pair of fixed shadows and
  travel off them as you scroll, so the shadow appears only on the side that
  has more to show.

  And the dialog now says `position: fixed` itself. It is what a current
  browser's UA stylesheet already gives an open modal, but an older WebView
  says `absolute`, which anchors the card to the top of the *document*: open
  one from halfway down the matchup page there and it is above the screen.

- **Every player name linked to the same page.** A name opened the league's
  player *list* narrowed to his NBA team, which was the closest thing found
  the first time this was looked at. Two things were wrong with it. The page
  is a list, not a player — he was one of about fifteen rows on it. And three
  of the four places a name is rendered never passed the NBA team the filter
  needed, so those names fell back to the unfiltered list of every player in
  the league: the add/drop queue, the history, and both legs of every swap all
  pointed at one identical URL.

  A name now opens `playernews?leagueId=&playerId=`, which is a page about
  that one man — his injury status and ESPN's note and "Spin" on each piece of
  news about him. That route was listed as existing in the previous note and
  never tried with an id on it; it does read one. Verified by loading
  `playerId=1966` and `playerId=3133628` and confirming each renders exactly
  one headshot and that it is the right man's, and that dropping the parameter
  gives the whole league's news feed instead.

  The card with position rank and percent rostered still has no URL, and this
  time that was established by opening it rather than by inference: in ESPN's
  own tables a player's name is an `<a>` carrying no `href`, and `location.href`
  does not change when the card opens. `playercard`, `player/card` and `player`
  all render ESPN's "Page not found". ESPN's own card links out to
  `espn.com/nba/player/stats` for the stat line.

- **A triple-double was not being paid as a double-double.** ESPN's bonus
  counters are cumulative, not mutually exclusive: of the **149** triple-doubles
  in the 2024-25 season archive, **149** also carry stat 37. The model read
  `P(exactly n)` off its convolution, so a triple-double collected the 8.0 and
  not the 4.0 that comes with it.

  The subtler half of the same bug: split `00` reports the *observed* rates
  cumulatively too, so `derive_scored_stats` was blending a modelled
  `P(exactly 2)` against an observed `P(at least 2)` — two different
  quantities. Now a tail sum, `P(at least n)`, on both sides.

  Found by validating the model against five seasons of real box scores rather
  than by reasoning about it. The same check confirmed the model is otherwise
  well calibrated — predicted double-double rate 0.082 against an actual
  0.086 over 1,774 player-seasons — and that `OREB_SHARE_DEFAULT = 0.25`,
  which was a guess, is very nearly exact: the league-wide offensive rebound
  share is **0.2519**.

### Added

- **Opponent defence in the projection.** A player's projected line is now
  scaled by who he faces that day: one multiplier per NBA team, plus an extra
  adjustment for centre-eligible players only.

  Measured against **131,986 player-games** over five seasons, pulled from a
  **public, unauthenticated** ESPN endpoint. Full working in
  `docs/opponent-defence.md`. Team defence is a real and persistent property
  — split-half reliability **0.75–0.90**, year over year **r = 0.43–0.61** —
  but splitting it across all five positions is noise (reliability 0.25). The
  signal collapses onto a single centre axis, where reliability is **0.56**.
  So the fit deliberately refuses to model the other four positions.

  Worth **+1.2 fantasy points a week** out of sample, nearly all of it on the
  ~17% of days where it actually reorders a lineup. Recorded plainly because
  the rebound fix above was worth 30–55 a week in the same units: this is
  25–45 times smaller and is included because it is nearly free, not because
  it matters much.

  An unresolved opponent, an unseen team, or a fit that could not be obtained
  all give exactly 1.0 — the behaviour the app had before this existed. The
  multiplier is applied to the raw line *before* the derived stats are
  computed, so a centre facing good rim protection also gets a lower
  double-double chance rather than only lower rebounds. It deliberately does
  not touch percentages, minutes, or games played: a hard opponent does not
  change how many games a player appears in, and `GP_STAT` feeds the
  games-played budget.

- **A local archive of ESPN per-game actuals.** `tools/archive.py` pulls whole
  seasons into SQLite through the same parser the add-on uses, and
  `tools/measure_defence.py` re-runs every measurement behind the opponent
  model. Neither is imported by the add-on and neither needs credentials. One
  request returns ~1,080 players with a row per game played — including the
  offensive/defensive rebound split and the real double-double counters, none
  of which ESPN's *projection* carries.

  Two traps are documented and handled: `seasons/<Y>/players` returns season Y
  **and** Y−1 in one response, and `proTeamSchedules_wl` contains no season id
  anywhere, so the season has to be supplied by the caller. Getting either
  wrong produces a plausible-looking archive with the wrong opponent on tens
  of thousands of games.

- `defense` table in the state database, caching the fitted table for a week.
  Persisted rather than held in memory because the add-on's normal mode is one
  process per run, where an in-process cache would refetch 25 MB on every
  wake-up and never once hit.

- **Every rebound in both leagues was worth exactly zero.** The projection and
  the scoring were in different stat spaces and nothing bridged them.

  ESPN's season projection (split `10`) publishes total `REB` (stat 6). Both
  live leagues score `OREB` (4) at 1.5 and `DREB` (5) at 1.0 and put **no
  coefficient on the total at all**. `PointsValue.conditional_value` sums
  `coeff * mean.get(stat, 0.0)` over the scored stats, so both components found
  nothing and contributed nothing, for every player, on every run since the app
  was built. The same hole swallowed double-doubles, which both leagues price
  at 4.0/8.0/15.0 and ESPN projects for nobody.

  The bug was never in the value model, which was correctly summing what it was
  handed. It was that the mean had holes in it exactly where the league's money
  was. `solve/projections.derive_scored_stats` is the bridge: it splits
  projected rebounds by the player's own offensive share (his actuals where he
  has any, a league-average 25% otherwise) and estimates the double-double rate
  from his projected line, shrinking toward his observed rate as games
  accumulate.

  Found by replaying week 1 of the 2026-27 season against the actual box
  scores, which is worth recording because nothing about the symptom pointed
  here. What showed up first was that the best legal lineup each day would have
  scored **9% more** than what was started, and that the same three names kept
  appearing on the bench behind guards who outscored nobody: Walker Kessler
  (benched for 51.5, then 60.5), Donovan Clingan, Zach Edey. Kessler was priced
  at 19.94 fantasy points a game against 10.8 projected rebounds, and returned
  41.3.

  The residuals say why a near-zero *average* error hid it. Actual minus
  projected over week 1 came to +3.0 and -2.6 fantasy points a game across the
  two rosters — unremarkable — and split by rebounding into **+10.4 for players
  above seven rebounds a game against -1.7 for everyone else** in the worse
  league. A uniform bias cancels out of a ranking. A bias that tracks position
  is the one kind a lineup optimizer cannot absorb, because ranking is its
  entire job.

  Replaying the same six days through the fixed code, holding projections,
  eligibility and the games-played cap constant so that pricing rebounds is the
  only change:

  | | actually started | before | after | hindsight oracle |
  |---|---|---|---|---|
  | Chairman's Fantasy | 1135.5 | 1212.5 | **1243.5** | 1252.0 |
  | Dynassty | 1392.0 | 1414.5 | **1470.0** | 1527.0 |

  **+31.0 and +55.5 fantasy points a week**, closing 93% and 41% of the gap to
  a lineup that knew the scores in advance.

  One consequence worth stating plainly: the add/drop layer had proposed
  **dropping Walker Kessler**, and the AI reviewer blocked it. The gate was
  doing its job, and it was covering for an arithmetic hole — which is the
  wrong division of labour. A language model's sense of who a player is should
  not be the thing standing between a missing term in a dot product and an
  irreversible transaction.

  A rate is not a count, so `variance_from_mean` now gives the bonus stats
  Bernoulli variance `p(1-p)` rather than `PHI * mu`, which on a 0.3
  double-double rate would have claimed 0.48 — more than the 0.25 a Bernoulli
  can reach at all. Inert today, since the risk term needs a matchup state
  nothing supplies, and wrong in the direction that would have penalized
  rebounders again when it goes live.

  A league scoring both total rebounds *and* the split is now refused by
  `build_value_model` rather than paid twice for the same rebound. Neither live
  league does this; the check is the difference between a loud failure and a
  plausible-looking wrong ranking if a third league is configured differently.

### Added

- **A `forecasts` table: what the model believed, one row per player per run.**
  The projection it used, the availability it assumed, and whether it started
  him.

  Nothing reads it yet, and it is written unconditionally anyway, because of an
  asymmetry that decides the whole design: **actuals are permanent and
  forecasts are perishable.** ESPN will replay any past day's lineups and box
  scores on request — `scoringPeriodId` rewinds both — so "what happened" can
  be reconstructed at any time, for any day. But the projection is split `10`,
  which ESPN *overwrites* as the season moves. Nothing anywhere recorded what
  the number was on the morning a lineup was set, and once the day passes that
  reading cannot be recovered from any endpoint. Every run that does not write
  here is a day of evidence gone for good.

  `projected` is `conditional_value` — fantasy points *given that he suits up*,
  before the cap shadow price. Deliberately the same conditioning as the actual
  it will be compared against, since a player with a box score played.
  Multiplying by `p_play` here would compare an expectation against a
  realization and read forever after as a negative bias. `p_play` is stored
  beside it, because how well the availability model does is a different
  question with a different answer.

  Keyed on the run rather than the day, so a second run in a day inserts rather
  than overwrites; reconciliation takes the newest run per period, since an
  earlier lineup was superseded and is not what the day was played with.
  Wrapped whole and swallowing everything, like the scoreboard write and for
  the same reason: it runs before the ESPN write, and bookkeeping may not cost
  a run the part that matters.

  The rebound bug above was found by doing this reconciliation by hand, before
  the table existed. That is the argument for the table.

### Fixed

- **Every write was addressed to yesterday for the first half of the morning.**
  The run of 2026-10-23 lost both leagues' entire lineup to this:

  ```
  ESPN rejected LINEUP (409): Transaction type can only be executed in the
  current scoring period
  ```

  ESPN's two services disagree about what day it is. `status.latestScoringPeriod`
  is the latest period it has *results* for, and it lags the period the league
  is actually in until it rolls over around midday Eastern — on 2026-10-22 the
  09:00 run read period 2 and the 09:54 run read 3, with no NBA game having
  finished in between. The write service does not lag: it accepts the current
  period and answers `TRAN_INVALID_SCORINGPERIOD_NOT_CURRENT` to every other
  one. The 09:00 runs had been sending a stale number for days and nobody
  noticed, because `set_lineup` sends nothing when the lineup is already
  optimal — the bug could only bite on a morning that actually had a move.

  The date is now the authority. The season calendar already knows which
  period a date is, in the same US Eastern the periods are keyed in, and it is
  cross-checked against ESPN every run; `latestScoringPeriod` is the fallback
  for when there is no trustworthy calendar or when today is out of season,
  which is the offseason and not a disagreement about anything. The correction
  happens once, in `Autopilot.settings_now`, because the same field drives the
  optimizer, the budget horizon, the games-used baseline and every write, and
  the only way those can be made to agree is to fix it before any of them read
  it. It is applied in `main` and not in `read` or `solve`: the read layer's
  contract is ESPN verbatim, and the solver is pure and has no clock.

  ESPN's own number is kept beside it in `espn_latest_scoring_period`, because
  `SeasonCalendar.verify` is asking whether our week model reproduces ESPN's
  `currentMatchupPeriod` and ESPN's two numbers lag *together* — pairing a
  corrected period with a lagging matchup would report a disagreement at every
  week boundary that was ours and not ESPN's. When the two differ the run says
  so in its notes, which is also the only place a calendar that had genuinely
  drifted would show up.

  The approve path recomputes rather than reading the period off the journalled
  payload: a swap can be approved from a notification hours — or a night's
  sleep — after the run that proposed it, and the period that was current then
  is exactly the one ESPN now refuses.

- **One player ESPN would not keep on IR stopped the lineup being set at all.**
  The run of 2026-10-22 produced this, on both leagues, before it had set a
  single starter:

  ```
  ERROR pipeline: rejected target lineup: AJ Dybantsa is not IR-eligible per ESPN
  ERROR pipeline: rejected target lineup: Anthony Black is not IR-eligible per ESPN
  ```

  Both men were sitting in IR slots that ESPN had since declared them
  ineligible for. There was no active spot to move them into — both rosters
  were full — so the target left them where they were, the validator vetoed the
  target for containing an illegal IR occupancy, and the whole day's lineup was
  discarded. Ten starting slots nobody was arguing about went unset because of
  one man in a slot we had not touched. Every run would have done the same
  thing, silently, until somebody read the log.

  The validator and the write preflight now refuse to *create* an illegal IR
  occupancy but tolerate one ESPN already has: `set_lineup` sends only the
  differences, so a player left exactly where he is generates no item and
  cannot be what a rejection is about. Refusing to make a bad state is right;
  refusing to work around one is how it got worse.

  Which man stays on IR is now also our decision rather than the matching's.
  Left to itself the assignment seats the returnee and strands whichever player
  it values least — possibly one sitting legally on the bench, who then fails
  validation for real. The cheapest returnee is held back explicitly, and the
  rest of the lineup is optimized around him.

  He is reported upward by id, because the fix is an add/drop and not a lineup
  move: freeing a spot means dropping somebody, which the lineup layer may not
  do. The surprise in the live data, worth recording because it would mislead
  anyone debugging from the injury status: both stranded men were **OUT**, not
  healthy. ESPN reported `injuredReserveEligible` false for a rookie who had
  not yet debuted, however hurt he was — so the trigger is ESPN's eligibility
  flag and nothing else. See ADR-023.

### Changed

- **Player names open the fantasy player list, not ESPN's NBA page.** *"the
  player link doesnt load the fantasy pl,ayer sctreen... it loads their stats
  which isnt as helpful"*. Fairly: tapping a name mid-decision is asking "what
  has he been scoring and does anybody else want him", and the NBA page
  answers neither.

  A name now goes to that league's fantasy player list, narrowed to his own
  NBA team — about fifteen rows with him among them, carrying fantasy points,
  percent rostered and projections. Every name beside a roster knows its
  league, so this is every name on the matchup sheet, the lineup editor, the
  approval queue and the run log.

  It is not his own fantasy page because **ESPN does not have one**. Checked
  three ways on 2026-10-26 rather than assumed:

  * the fantasy app is a Next.js app, so its routes are its page bundles, and
    the only ones under `/basketball` are `league`, `league/settings`, `team`,
    `boxscore`, `recentactivity`, `playernews` and `players/add`. `playercard`
    and `player` fall through to the ESPN homepage — in football too, so the
    familiar `fantasy.espn.com/football/playercard` is also not a thing;
  * `players/add` reads exactly `leagueId`, `seasonId`, `status`, `proTeamId`,
    `lineupSlot`, `playing`, `view`, `replayDate` and `previousSeasonId` off
    the query string. A `playerId` on it is silently ignored;
  * the legacy `games.espn.com/fba/playercard?playerId=` 302s to a generic
    landing page and drops the id.

  `status=ALL` and not ESPN's default: the default availability filter is
  "available", and most names on this page are players we already roster —
  exactly the ones it hides. A player whose pro team is unknown is not
  filtered to team `0`, which is ESPN's "no team" and would list nobody.

  A name with no player id behind it stays unlinked, as before. The league
  list is not a substitute: without the id there is no pro team either, so
  nothing would narrow it, and "this player" would resolve to "some players".


- **The status page is now three bands of the same league columns.**
  *"this should show two cards on each row saying no updates for each league.
  next for matchip score they should be wider and matching each column at the
  top as well. so each column is score card, then approvals, then the rest"*.

  The page is read down a column, not across a row — the score, the swap it
  argues for and the run that applied it are one league's story — and two of
  the three bands were not honouring that:

  * The scoreboards sat *beside* the masthead, which used dead space but
    squeezed them into half the width. At that size they were narrower than
    the columns underneath and landed over the gutter between them. They are
    now their own full-width band under the title, sharing one
    `grid-template-columns` rule with the lists below rather than a second
    rule that happens to agree: `.leagues, .boards`. A league whose score
    could not be read holds its cell with an empty `<div>`, because
    collapsing it would slide the next league's panel over the first league's
    approvals — a misalignment with no visible cause.
  * An empty approval queue was one full-width card. That answers "is
    anything waiting" but not "is anything waiting *in this league*", which
    with two leagues is the question actually being asked. The per-league
    grid now renders whether or not anything is pending, so the answer is two
    cards and the columns keep their positions. Recent runs does the same,
    for the same reason: one league having not yet run must not shift the
    other league's column.

  The sentence explaining *why* the queue is empty — only add/drop asks a
  human, so a notification saying "2 move(s)" with nothing to approve reads as
  a broken page — moved out of the card and under the heading as a lede. Said
  once it reads as how the thing works; said twice, once per column, it reads
  as boilerplate.

  Two breakpoints went away with the margins they were turning off. The gap
  between stacked columns was `margin-top` on the second one, cancelled at
  `min-width: 1000px` — but `auto-fit` starts pairing the columns at about
  690px, so between those two widths the right-hand column sat 18px lower
  than the left. It is a grid `row-gap` now, which applies between rows and
  only between rows, and so cannot disagree with the template about how many
  rows there are.

- **The status page was rebuilt around the decision instead of the data.**
  *"it looks crappy. make it more modern and sleak"* — fairly. Every line on
  the page was grey text at some opacity, a proposal's reasoning ran four
  times the height of the move it explained, and eight runs' worth of notes
  and reviewer text sat expanded below the approve buttons, so the thing the
  page exists for was the smallest element on it.

  A swap now reads as what it is: the man arriving above the man leaving, each
  with a coloured pip, the projected gain as a pill beside the league, and the
  two buttons weighted so Approve is the filled one and Reject is quiet. The
  rationale goes behind *Show details* in full — the reviewer's caveat is
  always the last paragraph and is the part most worth reading, so it is
  disclosed rather than truncated. Status chips at the top
  answer the two questions the page is opened with: is it really writing to
  ESPN, and does it want something from me.

  Dark mode now actually works. The page named Home Assistant's own CSS
  variables and relied on them for the theme, but ingress serves it in an
  iframe and custom properties do not cross a document boundary — the
  fallbacks were what rendered, always light, inside a dark frontend. The HA
  variables are still named first so a theme can drive the page if one ever
  reaches us; the fallbacks are now a pair of token sets selected by
  `prefers-color-scheme`, which the iframe does inherit.

  Still no JavaScript, no template engine, no static-file mount, and every URL
  still relative. The disclosures are `<details>`.

- **A run now opens on what it changed, not on how it worked it out.**
  *"what it should show is clearly indicating each move that was automatically
  made today"*. A run's body led with its working notes — games-used
  arithmetic, shadow prices, every player it declined to drop and why — a
  dozen lines of them, with the lineup it had actually set compressed into one
  semicolon-joined sentence somewhere above. The moves are now listed one per
  row, each with the player's headshot, the slot he left and the slot he was
  put in, and the reason underneath; the notes moved behind a **Logs (n)**
  dropdown.

  A run is no longer a disclosure either — *"this should be shown, just logs
  in the dropdown"*. Collapsing the whole run was the right fix for a body
  that was a dozen notes long, but once the notes had their own control the
  body was a few moves, and hiding those made the page's one answer the
  thing hardest to reach. Every run now shows what it changed on the surface
  of its card.

  Lineup writes journal a `moves` array for this, since the page cannot
  recover the per-move detail from the target lineup: the difference is
  against the roster as it was, which is not journalled. Runs recorded before
  that array existed are parsed back out of their one-line rationale, so the
  history reads the same way — only without the faces, which need the player
  id. A rationale that does not parse cleanly keeps its paragraph rather than
  showing a half-read list as if it were the whole move.

  The headshots come from ESPN's public CDN (`a.espncdn.com`), with no cookies
  and no identifiers of ours attached. It does mean the browser showing this
  page tells ESPN which players are on it. A player ESPN has no photo for
  degrades to an empty disc: the image is a CSS background rather than an
  `<img>`, so there is no broken-image icon and no script needed to handle
  one.

- **Each league gets its own column of runs.** *"can we put dynasty and the
  other league side by side two columns rather than one combined centered
  column"*. The runs were one list in time order, and since both leagues run
  within a second of each other the list simply alternated between them: every
  card had to be read to find out whose it was. They are now grouped under a
  heading per league, side by side on a wide screen and stacked on a narrow
  one, with the league named once instead of once a card — which leaves the
  run itself led by when it ran, the thing that actually tells two of the same
  league's runs apart.

  Column order follows the configured order of the leagues rather than
  recency, so it does not change under the reader between refreshes.

- **Swaps awaiting approval are in those columns too, and nothing explains
  itself before it is asked to.** *"needs approval should be in the sepearate
  columns please. and ALL the subtext should be hidden in show details which
  includes the calculations and reasoning"*. Two things:

  The approval queue was a single centred list while the runs beneath it were
  two columns, so a waiting swap sat above neither league in particular and
  had to name its own league on every card. It is now the same grid in the
  same configured order, a column per league — including a league with nothing
  waiting, which gets a *Nothing waiting* card rather than silently letting
  the other league's swap slide under its heading. The league name comes off
  the card with it, and the kind takes that slot.

  And the rationale now discloses whole. It kept a clamped three-line lead
  outside the control, which meant every card opened with the first third of
  its own arithmetic — shadow prices, the games-used figure, the matchup score
  — above the two buttons it exists to offer. Closed, a card is the swap and
  the decision; the pricing and the reviewer's caveat are one tap away and
  unabridged when they arrive.

  The header band is capped at reading width but no longer centred within the
  wide wrapper: with both lists now full-width grids, a title and status chips
  floating 190px to the right of the first column read as a different page
  laid on top of this one.

### Added

- **The swaps it did not put to you: a dropdown under each league's approval
  column.** *"id like a way to view rejected add drop reuqests (hidden
  somewhere in logs or xsomething, like when it says Nothing waiting for add
  drop it should have a drop down where i can see what it considered"*, then
  *"no i dont care about what I did. i care about the ones you and the ai
  judge decided to not surface"*.

  So only the app's own refusals: a swap the owner rejected and one that
  expired unanswered are his own decisions, already known, and the run log has
  them. Two outcomes remain, kept apart because they are different events --
  *Reviewer said no* is the gate working, *Review unavailable* is a degraded
  run, and folding them together would make a week of outages look like a week
  of good judgment. That is the same distinction `judge.Verdict.errored`
  exists upstream to preserve, and it now rides in the stored payload so the
  page never has to read it back out of prose.

  Refusals from before this landed were never rows: the only account of them
  is the sentence the run wrote in its own notes. Those are parsed back and
  listed, so the feature is useful on the day it ships rather than in a week
  -- 26 of them on the live instance, with the reviewer's full reasoning. A
  run that recorded rows never has its notes read, so nothing is listed twice
  and the fallback retires itself as rows accumulate. A recovered entry is one
  line with no headshots and no links, because that is all the note kept; it
  is shown as the smaller record it is rather than as a degraded card.

  Prose is a bad thing to parse and a worse thing to depend on silently, so a
  test asserts that the live reviewer path still writes sentences the parser
  matches. The failure mode of the wording moving is otherwise a dropdown that
  quietly goes empty.

  The cap is per league and not over the list. A global one would let the
  busier league crowd the other out of its own column, leaving a league with a
  fortnight of history answering "nothing".

  "Nothing waiting" is true and unsatisfying on its own. It cannot tell a
  quiet week from one where the reviewer turned down six swaps a day, and
  those call for opposite responses. The dropdown names both players, says
  why, and puts the reviewer's own words behind the same *Show details*
  control the live cards use. Closed by default, and not rendered at all for a
  league that withheld nothing.

  A blocked swap used to leave only a line of prose in a run's notes, so it
  was not retrievable as *a swap* at all. It is now a proposal row in a new
  state, `BLOCKED`. That is safe for one specific reason: every transition out
  of a proposal is a guarded `UPDATE` on the state it starts from, so a row
  born terminal can never be approved, executed or swept — and the tests that
  matter are the ones that try all three anyway.

  `_consider_addrops` still writes nothing. It returns what it turned down
  alongside what it chose, and the caller — which holds the `run_id` and owns
  every write in a run — records it. That separation is why a pool fetch that
  fails costs the run nothing it had already earned, and it was worth
  preserving over the shorter change of writing from inside the search.
  Recording is wrapped whole and swallows everything: it is a record of
  something that did *not* happen and must not take down something that did.


- **Previous matchups, and the week as a strip of days.** *"id love to be able
  to toggle back to previous matchups"*.

  Arrows beside the week number step back through finished matchups — a
  different opponent each week, each with its own final score, its own
  games-used and its own day-by-day. They stop at the week being played:
  ESPN's schedule carries every *future* fixture as a real row with a real
  opponent and 0.0–0.0 on it, so an unbounded arrow walks into seventeen
  matchups that have not happened and all look alike.

  The pair of day arrows underneath is gone, replaced by the whole week as a
  row of chips, each carrying what **both** sides scored that day. The arrows
  made a reader page blindly through six days to find the one that decided the
  week; the strip puts it on one line — *we lost it on Thursday* is visible
  before anything is tapped, and Thursday is one tap away. The numbers are
  free: `pointsByScoringPeriod` is on the same matchup row the totals already
  come from. A day ESPN has published nothing for shows a dash rather than a
  zero, the same distinction the per-player column makes.

  A finished week now reads in the past tense — `FINAL`, and *Won by 105.0* or
  *Lost by 31.5* instead of *Ahead* or *Behind*. `MatchupScore.outcome`
  normalizes this where it can be done correctly and nowhere else: ESPN
  reports `winner` as `HOME`/`AWAY`, which means nothing without knowing which
  side of the row we are on, and the row is the only thing that knows. Probed
  on 2026-10-26, one live league won week 1 from the away side and the other
  lost week 1 from the away side — exactly the pair a naive reading gets
  backwards for one of them.

  The URL still carries one parameter, the scoring period, and the week is
  derived from it. Two would be two things that can contradict each other. A
  day outside the season, or past the week being played, is clamped onto a
  real day of a real week rather than refused — a kept link should land
  somewhere, and a hand-edited one should not be able to address a read to
  somebody else's fixture.


- **A matchup sheet behind every scoreboard panel, and a Team tab that edits
  the lineup.** *"when we click on one of the matchup cards it should take us
  to this... second is a tab on the top called Team that just shows you your
  team... this is where you can drag and drop players and manually update and
  save"*.

  The panel on the overview answers *what is the score* and raises the
  question it cannot settle: *who is still to play*. Tapping it now opens the
  matchup — both lineups paired slot by slot, each player's fixture, tip-off
  and points for the day, and the day's subtotal for each side. Arrows either
  side of the date walk the days of the matchup week, and no further: the
  score in the header is the *week's*, and an arrow that stepped outside it
  would put a day's rows under a total that excludes them.

  The Team tab is the first place in this app where a person moves a player
  rather than the optimizer. Drag by the handle to swap two players; or tap
  the slot pill, which is a `<select>`, and pick. The pill is the control and
  the drag is a gesture that writes to it — so the page works with no script
  at all, under a keyboard, and under a screen reader, and what was dragged
  and what gets posted cannot disagree. Pointer events rather than HTML5
  drag-and-drop, because `dragstart` does not fire for touch and this page is
  read on a phone.

  Nothing is validated twice. `EspnWrite.set_lineup` already refuses a partial
  map, a phantom player, an ineligible slot, an over-full slot, a locked
  player being moved and a roster that would change size, and it is the path
  every scheduled lineup goes through; the page posts a target and reports
  what came back. A refusal is shown in ESPN's own words above a roster
  re-read from ESPN — not the form that was posted, because after a refusal
  those are different and the useful one is what ESPN has.

  Two findings from probing a live league on 2026-10-24, both of which the
  obvious implementation gets wrong:

  * `scoringPeriodId` on `mRoster` really does rewind the lineup — the same
    request for period 4 and period 5 returned different `lineupSlotId`s for
    the same players, and the played day came back with everyone locked. That
    is what makes the day arrows show the lineup that was actually fielded.
  * **a day's points are not `playerPoolEntry.appliedStatTotal`.** That field
    is populated for a period with no games played, carrying the *previous*
    day's number: on the probe it claimed 29.5 for a player who had not
    tipped off. The real figure is the `statSourceId: 0` /
    `statSplitTypeId: 5` row for that exact period, and **its absence is the
    answer** on a day not yet played. So `DayEntry.points` is `Optional`, a
    missing row renders as a dash and a `0.0` renders as `0.0` — one means he
    has not played, the other that he played and did nothing.

  New on the read side: `EspnRead.day_rosters`, which gets every team's
  lineup and that day's scores in one request (so a head-to-head costs the
  same as one team), and `EspnRead.pro_games_by_period`, which keeps the pro
  schedule whole instead of reducing it to a count — the opponent, the side
  and the tip-off were already in the payload `pro_team_scoring_periods`
  parses, and that is where "@DAL 5:00 pm" comes from.

  That payload now has one fetch between its three parsers
  (`EspnRead.pro_schedule_raw`). Adding a third reader of a several-megabyte,
  season-static response made it obvious that each of them had been fetching
  it: the first page load printed three identical request lines in the log.

  Saving is behind the same owner check as the approve buttons, which now say
  so in words that are true of both: other members of the household cannot
  bench anybody.


- **Every lineup move now says what the player has actually been scoring, and
  how much of it counted.** Prompted by a fair question: Walker Kessler scored
  51 on 2026-10-22 and was benched the next morning for Myles Turner, who had
  scored 24. The move was right — ESPN projects Turner at 28.4 against
  Kessler's 19.9 on this league's own scoring, and one game is not evidence —
  but the note on the page said only `value 19.9 vs lambda 0.0`, which gives
  the reader no way to tell a number that was weighed from one that was never
  read. It now says:

  ```
  value 19.9 vs lambda 0.0; last-15 51.5 from 1 game, too few to count
  (needs 10); p_play 0.94: ACTIVE (espn), ESPN projects 75/82 games
  ```

  The form figure is priced through the same value model as the projection, so
  the two are in the same units and comparable; a raw sum of ESPN's stat line
  would invite exactly the wrong comparison. It is stated *especially* when the
  weight is zero, which is the entire point — "too few to count" is a
  defensible answer, silence is not.

  No change to how lineups are chosen. `MIN_GAMES_FOR_FORM` stays at 10 and the
  blend weight stays `games/82` capped at half. Worth recording why, since the
  obvious reaction to the above is to lower the gate: with the gate removed
  entirely, one game of Kessler at 51.5 moves him from 19.9 to 20.3 against
  Turner's 28.4, so it would not have changed the lineup either. It takes about
  19 games of that split before form flips the call, which is roughly the right
  amount of evidence to ask for.

  `Projection` gained `form_mean` / `form_games` / `form_weight`, carried for
  the rationale and read by nothing in the optimizer, which still sees `mean`
  and nothing else. `recent_form` and `form_weight` were split out of
  `per_game_mean` so the gate has one definition and the page can report what
  was discounted without recomputing it.

- **This week's score sits at the top of the status page.** *"i need to know
  the current score, how many players have played, and how many will have been
  played after today."* One panel per league in the space beside the title,
  which was empty: both team names and logos, both totals with only the
  leader's in full-strength ink, each side's games against the weekly cap as
  ESPN itself counts them, the gap computed rather than left to the reader, and
  the projection for tonight — `12 of 30 games` now, `16 games after today`.

  **The score is read from ESPN on every page load**, not recovered from the
  last run. It was cached-only first, on the reasoning that the page had no
  credentials and no event loop — *"there has to be a way to live pull"* —
  and both halves of that were wrong. Every `League` carries its own
  authenticated reader, the handler is already `async`, and one
  `matchup_score()` call is a single HTTP request that returns both teams'
  points, names, abbreviations, logos and games-used. Leagues are read
  concurrently in a worker thread, since `EspnRead` wraps a synchronous
  `httpx.Client` and calling it on the loop would stall every other request
  behind it.

  The reads are memoised for 25 seconds, so holding down refresh — or the
  redirect that follows every Approve — is not a request apiece. A *failed*
  read is remembered for 10, because without that an expired cookie would make
  every single load sit through the 4-second timeout before showing anything.

  Nothing in that path may stop the page rendering: the Approve button is on
  it. A timeout, a dead cookie, a league with no matchup row this period — each
  degrades to the row the last run cached, and the panel header says which one
  you are looking at (`● LIVE` against `as of 9:54 am`). A score that *looks*
  live and is four hours old is the exact failure that label exists to prevent.

  Two fields still come from the run's cached row, because they are not on the
  score response and are not worth extra requests to rebuild: `games_cap`, a
  league setting fixed for the season, and `my_games_today`, which needs the
  lineup *and* the pro schedule — and the run that wrote it also wrote the
  lineup, so it stays true for the rest of the day.

  That cache is a new `scoreboards` table: one row per league, overwritten
  every run. The opposite of `gp_snapshots`, where the earliest reading is the
  only useful one. The row is written before the lineup is planned and before
  the two paths that abort, because those are exactly the mornings the owner
  most wants to open the page and see where he stands — and
  `_record_scoreboard` swallows every exception, since a cosmetic panel must
  never cost the run its lineup write.

  The run's own read costs nothing extra either. The names, abbreviations and
  logos all ride on the `mTeam` view the matchup read already asks for, and the
  opponent's `cumulativeScore.statBySlot` turns out to sit on the same matchup
  row as ours, so both sides' games-used come off the one response. The read
  was hoisted out of `_consider_addrops` into `run_league` rather than
  duplicated — `EspnRead._get` does no caching, so a second call would have
  been a second round trip on every run.

  "Games after today" counts under the same two conditions ESPN does: a
  starting slot, and an NBA team playing on this scoring period. It measures
  the lineup *about to be written* rather than the one ESPN currently has,
  because by the time anyone reads the page the write has happened. With no pro
  schedule to check against it says nothing rather than implying a quiet night,
  and a league with no `lineupSlotStatLimits` gets `12 games` rather than an
  invented denominator.

  A team logo is not an ESPN asset the way the player headshots are. A third of
  the live ones are `logoType: CUSTOM_VALID` — an arbitrary address a league
  member typed in, observed pointing at imgflip, twitter and ifunny. So the
  crest accepts `https://` only, refusing `data:`, `javascript:` and relative
  values outright rather than escaping them and hoping, and falls back to the
  team's initials. The document's own URL contains the ingress session token,
  so the page now sends `<meta name=referrer content=no-referrer>` and each
  image repeats it — which also closes a pre-existing leak, since the headshot
  requests had been handing that URL to `a.espncdn.com` all along.

- **Player names link to their ESPN pages.** *"i need to look deeper
  sometimes."* Every name on the page names a real player, and the numeric id
  needed to build the URL was already in hand at both render sites because the
  headshot needs it. New tab, because the page it leaves is the one with the
  Approve button on it, and `rel=noopener noreferrer` so the tab keeps no
  handle on the authenticated frontend it was opened from. The id goes through
  `int()` rather than `_e()` — the only safe thing to put in a URL is a number
  — and a row with no parseable id renders the bare name rather than a link to
  nowhere, which is what every move journalled before today looks like. The
  link keeps the colour of the name it replaced; twenty blue names down a
  column read as a navigation list, and the thing being looked at is the move.

- **An approved add/drop clears its card instead of sending a second push.**
  Tapping Approve produced a confirmation notification for a decision the user
  had just made by hand — *"i get a notification when i accept the add drop
  request. dont need that"* — while the card he tapped stayed on the lock
  screen still offering Approve and Reject for a swap that had already
  executed. The card is now taken down and nothing is posted in its place. The
  lineup change that follows the swap is still announced, because that part he
  did not do.

  The tag is built in one place now (`bridge.addrop_tag`). The teardown and the
  card disagreed about how to spell it — the teardown used the run id where the
  card used the league id and the proposal id — so it posted an unrelated
  second notification and left the original buttons live.

- **A swap the reviewer blocks no longer uses up one of the run's moves.**
  `addrop_max_moves` counts swaps that reach the user, and a vetoed swap is not
  one. The first live run with the review switched on spent all three of its
  moves on candidates the reviewer refused — correctly, in all three cases —
  and ended with an empty list, never pricing a fourth it might have approved.
  The funnel now keeps looking past a veto, bounded instead by a separate
  budget of five candidates shown to the reviewer per league per run, since
  each review costs a request and several seconds. Blocking all five is a
  normal outcome and is recorded as one, with a note that tells it apart from
  "the pool had nothing in it" — the two look identical from outside and call
  for opposite responses. See ADR-022.

  Fixes a related defect in the conditional-pricing line, which was derived
  from the attempt number. A blocked candidate is never applied to the
  simulated roster, so the swap found after a rejection is still priced against
  the real roster — yet the first card could claim its number assumed a swap
  "above it" that the reviewer had thrown away. It now counts approved swaps.

  And a veto is no longer reported as configuration. The vetoed name used to be
  appended to the `never_drop` list passed down to the solver, so a league with
  an empty `never_drop` was told *"not droppable: Aaron Gordon (never_drop),
  Karl-Anthony Towns (never_drop), Walker Kessler (never_drop)"* — sending the
  user to look for a setting he had never made. The reviewer's own refusals now
  travel separately and say so.

- **A run can offer up to three swaps, each approved separately.** New
  `addrop_max_moves` option (1–5, default 3). Previously a run that found three
  worthwhile moves showed the best one and left the other two until tomorrow,
  which in a four-day matchup period is a quarter of the week. Each swap is its
  own notification, its own row and its own tap — there is no basket approval,
  because a drop is irreversible. The notification tag is now per proposal;
  iOS treats the tag as an identity, so a single league-wide tag meant the
  third card replaced the first two on the lock screen.

  The list is re-priced rather than ranked: who should go out depends on who is
  on the roster, so `_consider_addrops` works out the best swap, advances a
  simulated roster and pool through it, and asks again. Ranking against a fixed
  roster would have produced three cards naming three different pickups and the
  same single man going out, of which exactly one could be approved. Every
  entry after the first says on the card that its number assumes the ones above
  it. The acquisition counter advances with the list, so the league's own limit
  caps the real total, and a man picked up earlier in a run is never offered as
  a drop later in it (`just_added`, reported as its own reason rather than as a
  `never_drop` entry it is not).

  The review runs per swap, and its two refusals now mean opposite things: a
  judgment retires that pair and the run carries on looking, while an
  unreachable reviewer stops the search, since every remaining swap would be
  withheld for the same non-reason. See ADR-021.
- **An acquisition rebalances the lineup immediately.** A pickup on your bench
  is worth nothing, and the day's lineup was written earlier in the run against
  a roster that did not contain him. So the moment a swap actually lands — in
  the autonomy path, or hours later when you tap Approve — the roster is
  re-read from ESPN, the lineup is re-planned against it and written, and you
  get the swap notification first and the lineup change second. Waiting for the
  next scheduled run would deliver the points the swap was approved for after
  the games it was meant to win. A pending waiver claim, a shadow run and a
  refused write all mean the roster did not change, and none of them rebalance;
  `autonomy_lineup` is honoured, because approving a swap says who should be on
  the roster, not who should be in the starting five. See ADR-020.
- `plan_from_roster` and `LineupWork`, so the roster-to-lineup chain has one
  call site rather than two. `plan_lineup` takes eight arguments that each
  change the answer; a second hand-assembled copy would be eight chances to
  compute a different lineup for the same roster, and both would look valid.
- **Every proposed swap is reviewed before you see it.** Set
  `anthropic_api_key` and `judge.py` shows each fully-priced add/drop to Claude
  first — both players' projections, games left, ownership share, draft
  position, ESPN's preseason rank, the beat reporters' own injury wording, the
  matchup score and the model's full reasoning — and asks whether the
  statistical case survives contact with what those numbers cannot encode. It
  can only **block**: it never picks a player, never proposes a move and never
  ranks the pool, so a rejection is checkable against the case it was shown.
  When it blocks something it says why, in its own words, in that run's notes.
  This exists because the week-surplus model is blind outside the current
  scoring period by design, which makes a first-round pick on a three-day
  injury worth exactly zero and therefore the cheapest man on the roster to
  give away — observed twice in two runs on a live roster. See ADR-019.
- Four **market readings** on every player — `percent_owned`, `draft_adp`,
  `draft_rank` and ESPN's `seasonOutlook` — carried from the wire through to
  the decision layer and priced by **nothing**. Ownership share is thousands of
  other owners' answer to the exact question a drop asks, and it is not
  denominated in fantasy points, so it informs the review and never enters the
  arithmetic. A test fails if that changes. `None` rather than `0.0` when ESPN
  omits a field: an unowned player and an unreported one must not read alike.
- The review **fails closed but not off**. With no key configured there is no
  gate and nothing changes. With a key configured, a swap the reviewer could
  not be reached about is withheld rather than shown unexamined — a timed-out
  request is not permission to make an irreversible, publicly attributed move
  — and "blocked on the merits" stays distinguishable from "could not be
  reached" in the notes, so a week of API outages does not read as a week of
  good judgment.
- **Availability now reads the beat reports, not just the status field.**
  `sources/espn_injuries.py` fetches ESPN's NBA injuries page and uses it in
  two tiers. Tier 1 is the structured `status`, which turns out to have only
  two values in practice — `Out` and `Day-To-Day` — and that second bucket was
  hiding the whole decision: on the live page it covered players listed
  probable, questionable, doubtful, *and* players already ruled out for that
  night. Treating them alike means a `p_play` of 0.75 for a man who will not
  play. Tier 2 recovers the distinction from `shortComment`, which is the beat
  reporter's own attributed, timestamped sentence that ESPN bundles into the
  feed ("Hawkins (illness) is out for Wednesday's game against the Raptors,
  K.C. Johnson of Chicago Sports Network reports"). No scraping and no
  language model: the wording is already structured enough for a regex, and
  every refinement records the phrase it matched so it can be audited in the
  run notes. Measured against the 80 live notes on 2026-10-21 it refined 25 of
  28 `Day-To-Day` entries. The three it did not — practice updates carrying no
  game-level verdict — fall back to the coarse status rather than guess.
- A **ceiling rule** on that refinement: a comment may only improve a note up
  to what its structured status allows (`Day-To-Day` tops out at `PROBABLE`,
  `Out` at `OUT`). Being on the injuries page at all means ESPN does not
  consider the player cleared, so no amount of optimistic wording can promote
  a note to `ACTIVE`, and a comment reading "probable" beside a structured
  `Out` is a mixed or stale note rather than permission to start someone.
  Clamps are recorded on the note instead of applied silently.
- The join needs **no crosswalk**: ESPN's fantasy `playerId` and its site
  `athlete` id are the same number (verified 2026-10-21 — Mouhamed Gueye is
  4712863 in both the fantasy player list and the injuries page). Players
  whose links carry no id fall back to a normalised-name lookup and are listed
  explicitly, per the contract's unmatched-list rule, rather than dropped.
- The source **holds no cookies**. It builds its own client rather than
  accepting the shared one, which is a deliberate inversion of this package's
  convention: the fantasy session cookies live in the same process, and making
  it impossible to hand them in is the only way to guarantee `espn_s2`/`SWID`
  never reach a public endpoint.
- `run_league` reports the page in `sources_used`/`sources_missing` and writes
  every disagreement between ESPN's fantasy `injuryStatus` and the injuries
  page into the run notes. It **reports** the disagreement rather than
  resolving it: `p_play_for` still honours an override only when it is *worse*
  than ESPN's reading, so a stale note can bench a player but never start one.
  The page is cached for 15 minutes — long enough for every league in a cycle
  to share one fetch, short enough that a 6:40pm scratch still lands before a
  7pm tip.
- `tests/fixtures/espn_injuries.json`, eight real notes trimmed from that live
  page, so these tests fail when ESPN's feed changes rather than when an
  invented example stops parsing. The fetch tests pin `base.utcnow`, because
  staleness is measured against the wall clock and an unpinned fixture would
  pass today and start failing on its own in a couple of days.

- **The ingress status page actually exists**, in the sidebar, listing every
  proposal waiting on a decision with its rationale next to an Approve and a
  Reject button, plus the last eight runs and their notes. A notification is a
  one-shot thing — miss it, swipe it away, or read it on a locked screen and
  the approval is gone until the proposal expires six hours later. This page is
  always there and survives being ignored. It calls the same
  `Store.decide` → `execute_approved` pair a notification tap calls, so the
  double-decision guard, the stale-proposal guard and the audit trail are
  shared rather than duplicated; and it mirrors the tap's owner check, so
  another Home Assistant user on the same instance cannot drop a player.
  Decisions from the page are attributed to the Home Assistant user who made
  them. Every URL it emits is relative, because ingress serves the app under a
  rotating `/api/hassio_ingress/<token>/` prefix, and everything interpolated
  into it is HTML-escaped — rationale text carries ESPN player names today and
  LLM output later, and the page renders inside the authenticated frontend.
- `Store.query`, a locked read-only helper, so the page never touches the
  shared SQLite connection directly. Runs execute on a worker thread, so an
  unlocked cursor would interleave with their writes.

- **The solver runs.** `run_league()` is wired end to end: projections →
  per-player value → games-played shadow price → assignment → proposal →
  journal → notification. Previously it read the league and stopped, recording
  `"read-only run: solver pipeline not yet wired"`. `shadow_mode` is still the
  default and is enforced inside `EspnWrite`, so a run computes and reports a
  lineup without sending anything to ESPN. Verified against both live leagues.
- `pipeline.py` — assembles the day's decision as a max-weight matching over
  every eligible (player, slot) pair. Emits a `LineupPlan` whose `target` is
  **total** (one slot per rostered player), plus the moves, `λ`, the
  utilization ratio and the notes explaining them. See ADR-014.
- `solve/calendar.py` — Monday–Sunday matchup periods derived from the NBA
  calendar, with `verify()` cross-checking the model against ESPN's own
  `currentMatchupPeriod` on every run. See ADR-012.
- `usage.py` and the `gp_snapshots` table — games used this matchup period,
  reconstructed as a difference of season-to-date readings against a baseline
  captured on the week's first day, cross-checked against `statBySlot` where
  ESPN populates it. See ADR-013.
- The run record now reports the matchup-period window and game-day count, the
  games-used reading and its provenance, `λ`, the utilization ratio, and any
  rostered player ESPN gives **no NBA team** (`proTeamId 0`) — who is
  unstartable all week and invisible to the cap, which is correct but worth
  saying out loud. Two players were in that state on the first live run.
- **Multiple leagues.** The `leagues` option takes one entry per team you
  manage (`league_id`, `team_id`, optional `label`). Each league is optimized
  independently — roster, player values and games-played budget are
  league-local — and only the ESPN cookie and the notification channel are
  shared. A league that errors is skipped for that run; the others continue.
  Notifications name their league.
- `runs.league_id` and `journal.league_id` columns, so history and the write
  journal can be read per league. Added by an additive `ALTER TABLE` migration
  that is safe to replay, since `CREATE TABLE IF NOT EXISTS` cannot widen a
  database that already exists.
- **Points-league scoring.** A player-game is now valued as the dot product of
  his projected line against the league's `scoringItems`. The categories model
  is unchanged and still present; the league type is read from ESPN's own
  `scoringType` rather than configured. See ADR-010.
- Per-league `season` in the `leagues` option, and a validity check on it. A
  wrong season is the one setting that fails *silently* — ESPN serves a
  finished season happily, with final standings — so the season in use for each
  league is now reported in the run record. Leave it at `0` to derive it from
  the date. Note that ESPN labels a season by the year it ends in: 2026-27 is
  `2027`.
- `tools/espn_probe.py`, read-only league reconnaissance. It builds the read
  client, so it physically cannot write, and it takes cookies from a `0600`
  file rather than from `argv`.

### Changed

- **The games-played cap is modelled as one pooled weekly budget** rather than
  a per-slot season-long one, which is what two live leagues actually report:
  a single entry whose value scales with starter count (40 and 44 per matchup
  period against 10 and 11 starting slots). One shadow price instead of one per
  slot. The cap binds harder than the old reading implied — a deep-bench league
  has roughly twice as many startable player-games in a week as it has budget —
  so `utilization_ratio` is surfaced to explain deliberate benching. See
  ADR-011.
- Under a binding cap, the start/bench threshold now compares the value
  **conditional on the player playing** rather than the availability-weighted
  value. The cap counts games *played*, so availability cancels out of the
  comparison: a questionable star and a healthy role player with the same
  expected line are not the same bet, and the star is the better one.
- The app now lives in the [`ha-automations`][repo] repository alongside other
  Home Assistant automations, at `nba_autopilot/`. The store entry, slug and
  `/data` contents are unchanged; re-point the repository URL in
  **Settings → Apps → Repositories** if you added the old one.

### Removed

- `espn_league_id` and `espn_team_id`, replaced by `leagues`. They survive only
  as a development escape hatch via environment variables.

### Fixed

- **Tapping a notification landed on the home dashboard, again.** The deep
  link was *constructed* as `/hassio/ingress/<slug>`, which is only a frontend
  route while an ingress add-on has no sidebar panel of its own. This one
  declares `panel_title`, so Supervisor registers a top-level panel instead and
  the route is `/<slug>` — `get_panels` on the Green returns `url_path` of
  `d0cfb82c_nba_autopilot` and no `/hassio/ingress/...` route at all. Handed a
  path matching no route, the companion app falls back to the default dashboard
  without an error, which is exactly how the previous hardcoded
  `/lovelace/fantasy` failed. The route is now *looked up* in the panel
  registry that builds the sidebar, matched on `config.addon` against the
  Supervisor's own slug; the constructed ingress path is kept only for the case
  where no panel claims the add-on, where it is genuinely correct. An
  unreadable registry omits the `url` rather than guessing. Reported from the
  phone both times, because the tests had never asserted against what the
  frontend says the route is — now they do.
- **An empty approval queue no longer looks like a malfunction.** Tapping a
  "2 move(s)" notification and finding "Nothing waiting" reads as a broken
  page. Lineup and IR moves are applied without asking, so the empty state now
  says so and points at Recent runs, where they are.
- `sources_used["espn-injuries"]` now records **how many rostered players were
  found on the page**, not just how many notes the page carried. Observed
  on-device 2026-10-21: 80 notes, 61 refined, and exactly 2 of 24 rostered
  players listed — both already `OUT` in ESPN's fantasy feed, so the run
  produced no injury notes at all. Without the join count in the record, that
  silence is indistinguishable from the join matching nobody because the two id
  spaces drifted apart.
- **No scheduled run could ever have executed.** The daily job was a `lambda`
  calling `asyncio.create_task`, and `AsyncIOScheduler` awaits a job on the
  event loop only when the job *is* a coroutine function — anything else it
  hands to a worker thread, where `create_task` raised `RuntimeError: no
  running event loop`. Startup logged "scheduled daily run at 09:00" and looked
  healthy; the failure only existed at the moment of firing. Found by pointing
  the live instance at a run time two minutes out instead of waiting for
  morning. The job is now an `async def` with a test asserting that predicate
  directly, plus a `misfire_grace_time` of an hour — the one-second default
  would discard a whole day's run if the loop were busy at 09:00.
- **The app refused to start**, because the s6 run script still required the
  `espn_league_id` and `espn_team_id` options that `leagues` replaced — so a
  correctly configured app exited 1 with *"Required option 'espn_league_id' is
  not set"*, naming a setting that no longer exists in the Configuration tab.
  Found on the first real install. The guard now covers only the scalar
  options; `leagues` is checked by `_parse_leagues`, which can say *which*
  entry is wrong, and which `bashio::config.has_value` could not have checked
  anyway — it sees an empty list as the string `"[]"` and passes it.
- **Nothing was listening on the ingress port.** `config.yaml` declared
  `ingress: true` and `ingress_port: 8099`, the 0.1.0 notes listed an "ingress
  status UI", `fastapi` and `uvicorn` shipped in the image, and the approval
  notification's deep link resolved to the app's ingress path — but no server
  was ever started, so following that link opened the Home Assistant app on its
  home page. The notification tap was not the weakest approval surface; it was
  the only one.
- **The add/drop and cancel write paths were all three wrong**, and are now
  verified end to end against a throwaway ESPN league rather than against the
  documented grammar. Every item below was found by a real request on the first
  attempt to use it.
  - **The transaction `type` was chosen from the waiver flag**, so a drop was
    sent as `FREEAGENT` and refused with `TRAN_INVALID_ITEM_TYPE_COUNT`. ESPN
    gates the permitted `items` against `type`: a lone `DROP` needs `ROSTER`,
    and `ROSTER` in turn cannot carry an `ADD`. This would have broken *every*
    add/drop the app made. See ADR-015.
  - **`cancel()` addressed the claim by `id`**, which ESPN discards and
    replaces — the target belongs in `relatedTransactionId`, because a cancel
    is a *new* transaction rather than a mutation of the old one. The 409 read
    `"Transaction with ID null could not be found"`, which was ESPN describing
    its own null field, not ours. `type` and `scoringPeriodId` are mandatory
    too and are now read off the live claim; `cancel()` also looks the claim up
    first, so cancelling something that is not pending no longer reaches the
    network.
  - **An instant add of a player on waivers** is now blocked in preflight with
    a message naming the fix, instead of being sent and rejected.
- **A dropped player stays in the roster read**, keeping his old
  `lineupSlotId`, and `roster()` returned him. `len(entries)` is not a roster
  count. Left unfixed this would have assigned a lineup slot to someone no
  longer on the team — which ESPN rejects, losing the whole day's lineup — and
  made the exact-capacity matching infeasible for a reason nothing logged would
  explain. Exclusion now requires positive evidence of departure, and is logged
  per player. See ADR-016.
- **`free_agents()` could not distinguish a free agent from a player on
  waivers**, because `RosterEntry` had nowhere to put it. This is per-player,
  not per-league: one live league had all 300 available players on waivers
  while the other had 299 free agents and one on waivers. `acquisition_status`
  and `must_claim_on_waivers` now carry it. See ADR-017.
- **`scheduleSettings.matchupPeriods` was being trusted.** Both live leagues
  send a self-referential map — all 22 entries map period *n* to `[n]` — which
  read literally says every matchup period is one day long. That would have
  priced the games-played cap over a one-day horizon and spent the whole weekly
  budget by Tuesday, with a plausible-looking shadow price the whole time. The
  degenerate shape is now detected at the parse boundary, logged once, and
  discarded in favour of the derived calendar. See ADR-012.
- Dates are now produced in exactly one place, in one timezone.
  `scoring_period_map()` derived them in UTC — which puts a scoring period on
  the wrong day for every evening game on the US west coast — and
  `pro_team_game_days()` derived them a second, inconsistent way. Both are
  replaced by `scoring_period_dates()` in US Eastern.
- `player_projections` sent a `limit` without a sort, which ESPN rejects with
  `400 FILTER_LIMIT_MISSING_SORT`.
- **Four league-settings fields were parsed wrongly**, all found by the first
  read of a real league:
  - `lineupSlotStatLimits` is `{slot: {statId, limitValue}}`, not
    `{slot: int}`. Reading it as an int raised `TypeError`.
  - the waiver mode was read from `waiverProcessDays`, which is a *list* of
    weekday names, so both leagues reported their mode as `['SUNDAY']`.
  - the FAAB budget was taken from `acquisitionBudget` without checking
    `isUsingAcquisitionBudget`. Both leagues send a budget of 100 while running
    traditional waiver priority, so the app would have tried to bid FAAB in a
    league that has none.
  - the roster lock mode was read from `lineupLockTimeType`; ESPN spells it
    `lineupLocktimeType`, so every league reported `UNKNOWN`. Both leagues are
    `INDIVIDUAL_GAME` — the strictest mode, where each player locks at his own
    tip-off rather than at the day's first game.
- Named the last two unmapped scoring stats (quadruple-double and team win), so
  no live scoring item is unknown. A league that scores on a *non-additive*
  stat — a percentage or a per-game average — is now refused outright instead
  of being valued by a sum that does not apply to it.
- **Approval taps were recorded as rejections and matched no proposal.** The
  tapped action id (`<run>:<kind>:<seq>:<VERB>`) was passed verbatim to the
  database lookup, which stores `<run>:<kind>:<seq>`, so it never matched; and
  the verb was read off the wrong field, so an **Approve** tap evaluated as not
  an approval. Action-id construction and parsing now live in one place with
  round-trip tests. Nothing irreversible could have been triggered by this — it
  failed closed — but no approval could have been granted either.
- `check_external_url` reported success whenever the `cloud` component was
  loaded, which proves nothing: on a live Nabu Casa instance `external_url` is
  `None` and `cloud` is present whether or not the remote connection is up or
  the subscription is current. It now queries `cloud/status` and checks
  `logged_in`, `active_subscription` and `remote_connected`, because the
  difference between those states is the difference between "approvals work"
  and "approvals silently do nothing".
- Notification action events are now shape-checked before parsing, and action
  ids belonging to other integrations are ignored at `debug` instead of
  being warned about — every notification action on the instance arrives on the
  same event bus.

## [0.1.0] - 2026-10-20

Initial release.

### Added

- ESPN fantasy basketball roster evaluation on a configurable daily schedule
  (`run_times`, interpreted in `timezone`).
- Automatic lineup optimization (`autonomy_lineup`) and IR slot management
  (`autonomy_ir`), both on by default because both are reversible.
- Approval workflow for add/drop moves: a companion-app notification with
  action buttons, authorized against `ha_owner_user_id`, plus a task on
  `ha_todo_entity`.
- `shadow_mode`, on by default, which computes and reports every decision
  without sending anything to ESPN.
- `never_drop` safety list and `max_faab_bid` cap (0-1000).
- Ingress status UI on internal port 8099; no host port is published.
- Persistent run history in SQLite at `/data/autopilot.db`.

### Notes

- `autonomy_add_drop` defaults to `false` and is expected to stay that way for
  most users; dropping a player cannot be undone.
- `espn_s2` and `espn_swid` are stored in plaintext by the Supervisor and are
  included in Home Assistant backups. Enable backup encryption. See DOCS.md.
- Built on `ghcr.io/home-assistant/base-python:3.13-alpine3.24-2026.06.1` with
  the base image pinned directly in the `Dockerfile`. There is intentionally no
  `build.yaml`: it is deprecated, and since Supervisor 2026.04.0 `BUILD_FROM`
  is only injected when a build file exists.
- No numpy/scipy; the solver is pure Python.

[repo]: https://github.com/ilituchy/ha-automations
[Unreleased]: https://github.com/ilituchy/ha-automations/compare/nba_autopilot-v0.1.0...HEAD
[0.1.0]: https://github.com/ilituchy/ha-automations/releases/tag/nba_autopilot-v0.1.0
