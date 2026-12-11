# NBA Fantasy Autopilot

Automated ESPN fantasy basketball lineup management, running as a Home Assistant
app. It evaluates your roster on a schedule, sets your lineup, manages IR slots,
and asks for approval — via a notification with action buttons — before doing
anything irreversible.

## Installation

1. In Home Assistant, go to **Settings → Apps → Repositories** (the three-dot
   menu in the top right → **Repositories**).
2. Add `https://github.com/ilituchy/ha-automations` and close the dialog.
3. Find **NBA Fantasy Autopilot** in the store and click **Install**.
4. Fill in the **Configuration** tab (see below) and **Save**.
5. Start the app, then open it from the sidebar to see the status UI.

Leave **Shadow mode** on for the first few days. The app will tell you exactly
what it *would* have done without touching your ESPN team.

## Configuration

| Option | Required | Default | Notes |
| --- | --- | --- | --- |
| `leagues` | yes | — | One entry per team you manage, see below |
| `espn_s2` | yes | — | Session cookie, see below |
| `espn_swid` | yes | — | Session cookie, see below |
| `ha_notify_device` | yes | — | e.g. `mobile_app_ians_iphone` |
| `ha_owner_user_id` | yes | — | Authorizes approval taps |
| `ha_todo_entity` | no | `todo.fantasy_autopilot` | Reserved; nothing is filed here yet |
| `timezone` | no | `America/Los_Angeles` | IANA name |
| `run_times` | no | `["09:00"]` | Local `HH:MM`, one or more |
| `autonomy_lineup` | no | `true` | Start/bench without asking |
| `autonomy_ir` | no | `true` | Move IR-eligible players without asking |
| `autonomy_add_drop` | no | `false` | Keep off; drops are irreversible |
| `never_drop` | no | `[]` | Full player names |
| `max_faab_bid` | no | `0` | 0–1000, whole dollars |
| `addrop_margin_pct` | no | `12` | How much better a pickup must be, on quality alone |
| `addrop_churn_floor` | no | `3` | Smallest points gain worth a permanent move |
| `addrop_max_moves` | no | `3` | 1–5. Swaps one run may offer, each approved separately |
| `anthropic_api_key` | no | — | Turns on the add/drop review, see below |
| `ai_judge_model` | no | `claude-sonnet-4-6` | Which model reviews swaps |
| `shadow_mode` | no | `true` | Compute + notify, never POST to ESPN |
| `log_level` | no | `info` | `trace`…`fatal` |

### A note on the autonomy switches

`autonomy_lineup` and `autonomy_ir` default to **on** because both are
reversible — if the app benches the wrong player you just move them back.

`autonomy_add_drop` defaults to **off** and should stay off unless you really
mean it. Dropping a player is irreversible, and in an active league someone else
can claim them within seconds. With it off you still get every suggested
add/drop as a notification with an **Approve** button, so nothing is lost except
the few seconds it takes you to tap.

### How add/drop decides

Two things have to be true before a swap is proposed, and they do different
jobs.

**It has to gain points this week.** A pickup is worth the points he would
actually score *for you*, which is not his per-game average. On a night when
more of your players have games than you have starting slots, a newcomer takes
the place of whoever would otherwise have started, so he is only worth the
difference. On a light night you cannot fill the lineup at all, a slot is free,
and his whole line is gain — which is why games played drives this more than
quality does. A 30-point player whose games all fall on your busiest nights can
be worth less than a 15-point player on a night you'd otherwise start nobody.
The games-played cap is priced in the same way: in a league where you are
nowhere near the cap an extra game is free upside, and in one where the cap is
binding, starting a mediocre pickup costs you a game you'd rather spend on
someone better later in the week.

`addrop_churn_floor` is the smallest gain worth making a permanent move for.
Every roster has some swap available that gains a fraction of a point; taking
all of them would spend a whole week's acquisitions on noise. The floor is
**waived automatically** when the move would by itself erase the deficit in
your current matchup — a 2-point gain is noise in general and is not noise when
you are losing by one.

**And it has to have a reason** — either of:

- *Quality*: the pickup is at least `addrop_margin_pct` better per game than the
  player going out.
- *Games*: the pickup simply has more games left this week that you could start
  him in. "Could start him in" and not "are on the NBA schedule": a player out
  for the season still has games on the schedule and none you can use.

Either reason is enough, and the points gain is required regardless — so a
reason can never license a move that loses you points, and the quality bar can
never block free ones.

A pickup is only proposed without a matching drop when there is genuinely
somewhere to put him. An **empty IR slot does not count** — ESPN will only let a
player into one if his own injury designation qualifies him, and someone worth
picking up never does. So a roster whose active slots are all taken gets a
paired add/drop or nothing, even when the IR slots are empty. For the same
reason the player going out has to be one holding an active slot: dropping
someone off IR frees an IR slot and leaves the pickup with nowhere to go, so
when the roster is full he is left out of the running, and the status page lists
him under that run's notes with the reason.

The matchup score is read every run and shown in the notes, but it is only ever
used to *waive* the floor, never to raise it. ESPN publishes no projected final
for basketball, so a lead you can see accumulated is not evidence the week is
safe — there is no opponent projection behind it.

### A player with no recent games is not a player we know nothing about

Every projection starts from ESPN's **season projection**, with recent form
blended in proportionally: the more games the last-15-days window holds, the
more of it counts. A player with no games in that window gets a blend weight of
zero — which, read literally, means the preseason projection stands untouched.

That is backwards, and it was wrong in a way worth stating because it looked
like caution. ESPN keeps projecting a player it wrote up in September: a man
who has not played since October is still carried at 69 of 82 games and
twenty-odd fantasy points a night. The projection is not revised downward
when he stops playing, it is simply never revisited. So the players with the
least evidence behind them floated to the top of the pool, and the ones with
a real season on record were ranked beneath them.

On 2026-11-16 the four best free agents in Chairman's, by the app's own
expected value, were Cam Thomas, Kevin Porter Jr., D'Angelo Russell and Cam
Whitmore. They had appeared in two NBA games between them. Whitmore had been
assigned to the Grand Rapids Gold three days before, and the app offered him
in a swap for Jared McCain, who had played fourteen.

The projection itself is left alone — thirty points a night is a fair estimate
of what Whitmore *would* do with thirty minutes, and that is what the value
model is for. What is corrected is **`p_play`**, the probability he suits up at
all. It now reads how many of the last fifteen days' games the player actually
appeared in, measured against what a fully-available player managed over the
same window, and takes the **worse** of that and his injury designation rather
than multiplying the two. Taking the worse of two reads is the rule this app
already applies to an external status source, and it matters in both
directions:

- A player carrying a `DAY_TO_DAY` tag who has still played six of the last
  eight keeps the probability that tag implies. The absence is described twice
  and counted once.
- A player carrying the same tag who has played *none* of them is no longer
  sheltered by it. The first version of this change skipped designated players
  to avoid double-counting, and so missed exactly the players a soft
  designation covers — `DAY_TO_DAY` priced one night off while nothing priced
  the two months behind it.

Three things follow that are worth knowing:

- **It is invisible in the ordinary case.** Six games out of an eight-game
  window is a rest day; the threshold for "fully available" is 75% of the
  window, so he takes no haircut at all.
- **It switches itself off when there is nothing to measure.** The window's
  length is read off the busiest player in the batch, so in the preseason, in
  opening week and over the All-Star break it is zero and the check does not
  run. It cannot bench a league on the first morning of a season.
- **It does not bench a returning player permanently.** The floor is 0.15, not
  zero, so one game back begins rebuilding the window immediately.

A player priced this way still shows what drove it on the status page — *played
0 of the last 8* — rather than only the number it produced.

### Who gets dropped, and what the app will not weigh

The drop is chosen on **this week's points and nothing else**: what each
droppable player is worth over the days remaining, after the games cap and the
slot price. When several tie — and on a Saturday half a bench ties at exactly
zero — the order is: a man on no NBA team first, then the least likely to suit
up, then the lowest projection.

A player on **IR** is never the drop when the active roster is full, because
dropping him frees an IR slot rather than the active one that is scarce. A
player ESPN has **locked** — his game has tipped off — is never dropped either,
because the write would be rejected.

Being in **today's starting lineup is not a protection**, and used to be. The
reasoning was "his game may already be under way and a drop cannot be undone",
and neither half holds: the run fires at 09:00 and the earliest tip-off is seven
hours later, ESPN's own lock is what catches a game that has started, and a
proposal expires after six hours — before tip-off. Meanwhile the lineup plan has
just promoted your best available men into starting slots, so blocking starters
removed exactly the players most worth comparing. In the test fixture it made
the app give away a player worth 30 a game to protect one worth 5.

It was never what kept a good starter safe either. The surplus already prices
what losing his starts costs, so a man worth starting has a high surplus and is
not the cheapest drop — Toumani Camara, who was starting, priced at **+29.8**
against **+21.1** for a bench player, the most expensive of the three rather
than the cheapest, with no protection needed to say so. Lifting the block took
the droppable pool in the redraft league from 5 players of 15 to all 15, and
changed the actual choice not at all.

The one real cost is the slot he leaves empty, and the app refills it by
re-planning the lineup straight after the swap. That repair is gated on
`autonomy_lineup`, so with that switched **off** the old protection comes back —
nothing would fix the hole, and an empty starting slot all night is worse than a
suboptimal drop.

A man on **no NBA team** — ESPN `proTeamId` 0 — is always droppable, including
in a keeper league. Nothing else catches this: he carries no injury
designation, so his availability reads as healthy, and ESPN keeps projecting
him for sixty-odd games off a line written while he still had a team. Jaden Ivey
and Cam Thomas sat on the dynasty roster for a season that way, ranked 20th and
23rd of 27 by a value they could not produce, and the keeper gate protected them
the whole time.

**What the app does not weigh is asset value.** It has no rest-of-season term,
so "which of these two is the better player to keep" is a question the
arithmetic never asks. Ownership share, draft position and ESPN's outlook are
all read and carried, and are deliberately used by **nothing** in the drop
decision — converting "the league likes him" into fantasy points would mean
inventing an exchange rate between ownership share and scoring.

They go to the AI reviewer instead, which is the layer that can reason in those
terms, and it does. Asked to approve dropping Ryan Rollins it approved, but
added: *"Rollins (58% owned, solid outlook) will likely be claimed off waivers
quickly, so if Sengun gets re-injured you won't easily get him back."* That is
the asset judgment the points model is structurally unable to make, and the
caveat on the card is where to look for it.

### Getting a healthy player off IR

ESPN takes away a player's IR eligibility the moment he is healthy, but it does
not move him — he stays in the IR slot, where he scores for nobody. If your
active roster is full there is no legal slot for him to come back to, and the
lineup layer is not allowed to drop anybody, so on its own it can only report
the problem and put him back every morning.

So that is a separate decision, and it looks like a **drop with nothing coming
in**. The card is headed *Activate off IR* and shows two names: the player
coming back, and the one being given away to make space for him. No acquisition
is spent — he is already yours, nobody is being picked up — and the move does
not count against `addrop_max_moves`, because a roster that cannot field a
player it owns is not churn.

It is proposed only when he is worth more than the cheapest player you may
drop, measured over the rest of the week. Every protection that applies to an
ordinary drop applies here: `never_drop`, a man starting today, a player picked
up earlier in the same run, and the keeper gate. Someone else sitting on IR is
never the drop — that frees an IR slot, not the active one he needs.

If the reviewer blocks the drop, the run offers it the next-cheapest man
instead, up to three candidates. That matters more than it sounds: the first
time this ran, the reviewer blocked dropping a centre who was listed day-to-day
and due back the same day — a good call — and without the retry that one veto
would have left the returnee on IR for another day.

When he is worth *less* than anyone droppable, nothing is proposed and the run's
notes say so by name. That state is permanent until you act: he will hold an IR
slot he cannot play from until you either drop him yourself or he gets injured
again. The app will not give away a player you own just to tidy up a slot.

The gain on the card is for **this week only**. Nothing about tomorrow frees a
roster spot, so if the activation is worth +40 points this week it is worth
about that again next week, and the week after. Worth remembering when you are
weighing it against losing a player permanently.

> This was missing for the app's first two weeks, and it cost real points.
> Alperen Sengun was healthy, no longer IR-eligible, and sat in an IR slot in
> **both** leagues for a week — including a 42-point, 33-minute game that
> counted for neither. He was the second-most valuable player on one of the two
> rosters. The lineup notes had been saying so every morning.

### Several swaps in one run

One run can offer up to `addrop_max_moves` swaps — three by default. Each
arrives as its own notification with its own **Approve** button, and you can
take any of them, in any order, or none. There is no "approve all": a drop is
irreversible, so every one of them is a separate question.

The list runs **best first**, and each entry after the first is priced as if the
ones above it go through. That is not a presentation choice. Who should go out
depends on who is on your roster, so the "second-best swap" against your roster
as it stands today is usually the same pickup paired with the same man going out
— three notifications of which exactly one could ever be approved. Instead the
app works out the best swap, then re-prices against the roster *that* swap would
leave behind, and so on.

The consequence is that the numbers on the lower cards assume company, and they
say so: *"Priced as the second move of this run, assuming the swap above it is
approved."* Approving them out of order is fine — nothing breaks, you just get a
slightly different gain than the card quoted. Approving only the bottom one is
also fine, and is the case where the quoted number is least accurate.

Two things cap the real total below `addrop_max_moves`:

- **Your league's acquisition limit.** The app counts the swaps it has already
  offered this run against your remaining acquisitions for the matchup period,
  so it will not hand you four cards in a week that had two left.
- **Running out of worthwhile moves**, which is the usual reason. Only a player
  who can actually get into your starting lineup earns anything, and each
  pickup raises the bar for the next one — after two acquisitions the good slots
  are held by the acquisitions. The status page's notes for the run say where
  the list stopped and why.

A swap the reviewer blocks does **not** count against `addrop_max_moves`. The
option limits how many swaps you are *asked about*, and a vetoed swap is not a
swap — if it counted, a run whose three best candidates were all rightly refused
would stop with nothing to show you while a fourth the reviewer would have
approved sat unexamined. So the app keeps looking past a veto.

What stops it instead is the review budget: **one run shows the reviewer at most
five candidates per league.** Each review costs an API request and a few
seconds, so a league where everything deserves refusing must not walk the whole
free-agent pool to arrive at the same empty list. When a run ends this way the
notes say so — *"stopped after 5 candidate(s): the reviewer blocked 5 of them,
and 5 is the most one run will ask it about"* — which is worth telling apart
from "there was nothing to find", because the two call for opposite responses
from you.

**Five blocked out of five is a normal outcome, not a fault.** It is the
reviewer doing the thing it was added to do.

Nobody the app picks up in a run is offered as a drop later in the same run.

### The add/drop review

Everything above prices the rest of the current scoring week and nothing else.
That is deliberate and it is what makes "how many points does this gain" a
question with an answer — but it means a player who will not suit up again
before Sunday is worth exactly zero to it, whether he is out for the season or
out until Friday. Zero is the cheapest thing on your roster, so he is the first
one it offers to give away. This happened on a live roster: a first-overall
rookie sitting on IR with a short-term injury, proposed as the drop on two runs
in a row.

Put an Anthropic API key in `anthropic_api_key` and every proposed swap goes to
Claude before it reaches you. It is shown both players' projections, their games
left, how much of ESPN disagrees with the valuation (the share of leagues
rostering each of them, and where each was drafted), ESPN's own injury reporting
including the beat reporters' words, your current matchup score, and the
model's full reasoning. Then it is asked one question: does the statistical case
hold up against what you know that these numbers cannot encode.

**In a keeper or dynasty league it is also shown each player's age, NBA draft
year and draft slot**, and told what to do with them. Ownership share is the
single most useful number it gets and it answers this particular question
backwards: most leagues are redraft leagues, so a nineteen-year-old lottery
pick is held in very few of them *because* he is not producing yet — and to
anything that can only see ownership, that reads as "replaceable". The
reviewer now treats a high pick in his first or second season as a hold by
default, on the grounds that a cold start is the ordinary beginning of a
career and a roster spot is a cheap price for the years it takes to find out.
It cuts both ways: a journeyman in his tenth season who is hot this fortnight
is not a dynasty asset either, and the reviewer will give up points this week
to take a prospect over him.

Age and draft slot come from ESPN's public NBA athlete record — a different
API from the fantasy one, no cookie, cached for a week — and only for the two
players in a swap, in a keeper league. Your redraft league is never shown
them: next season does not count there, so a player's age is not a fact about
his value, and putting it in front of a reviewer who has been told that is an
invitation to weigh it anyway. Nothing in the optimizer reads any of it; how
old a player is has no bearing on who should start tonight.

It can only **block** a swap. It never picks a player, never proposes a move and
never ranks the pool, so a rejection is always checkable against the numbers it
was shown and an approval adds no claim of its own. When it blocks something it
says why, in its own words, on the status page under that run's notes.

Whatever it says is **appended** to the move's rationale rather than replacing
it, so the computed numbers stay on the card and stay first. Open *Show
details* on a proposed swap and the reviewer's reading of it is the last thing
there, under `Reviewer's read:`, with a `Reviewer's caveat:` after that when it
had a reservation it wanted on the record anyway. A card with neither line is a
card no reviewer saw — because no key is set, or because the swap was written
without review.

Leave the key empty and nothing changes: swaps are proposed exactly as they were
before. Fill it in and a swap the reviewer could not be reached about is **not**
shown — a timed-out HTTP request is not permission to make an irreversible,
publicly attributed move unexamined. Those two cases read differently in the
notes, so a week of API outages does not look like a week of good judgment.

Every swap in a run is reviewed separately, and the two kinds of refusal behave
differently. A swap the reviewer **judges** badly is dropped and the run carries
on looking for others — neither of its two players is put forward again that
run, since the verdict is prose and there is no telling which of them it
objected to. A reviewer that **cannot be reached** stops the search entirely:
every remaining swap would be withheld for the same non-reason, so there is
nothing to be gained by asking again.

Cost is a handful of requests per run, billed to your own Anthropic account.
`ai_judge_model` overrides the model if you want a different speed/judgment
trade.

### After a swap goes through

A pickup who sits on your bench is worth nothing. The lineup for the day was
already written earlier in the run, against a roster that did not contain him —
so the moment an add/drop actually lands, the roster is re-read from ESPN, the
lineup is re-optimized against it, and the new one is written. You get two
notifications in order: the swap, then the lineup change that followed from it.

This happens straight away rather than on the next scheduled run, because the
next run can be up to a day later and tonight's games are not.

Three things mean the roster did not really change, and none of them rebalance:

- a **waiver claim**, which is pending until ESPN processes it overnight — he is
  not yours yet and the drop has not happened either, so the lineup already
  standing is the right one for the roster you actually have. It gets rebalanced
  on the run after the claim clears;
- **shadow mode**, where the swap never left the add-on;
- a write ESPN refused.

It respects `autonomy_lineup`. Approving a swap says who should be on your
roster, not who should be in your starting five — if you have lineup autonomy
off, the log says what it would have done and your lineup is left alone.

If the roster cannot be re-read, or no valid lineup can be computed afterwards,
you get a notification saying so. That case is worth looking at by hand: the
lineup currently set is one for a roster that no longer exists.

## Configuring your leagues

Open each league on `fantasy.espn.com` in a desktop browser, click through to
**your own team**, and look at the URL:

```
https://fantasy.espn.com/basketball/team?leagueId=123456789&teamId=4
                                                  ^^^^^^^^^        ^
                                                  league_id        team_id
```

One `leagues` entry per team. In YAML mode the Configuration tab looks like:

```yaml
leagues:
  - league_id: 123456789
    team_id: 4
    label: Dynasty
    keeper: true
  - league_id: 987654321
    team_id: 7
    label: Work league
```

`label` is optional and is only used in notification text. Set it anyway if you
manage more than one team — a prompt that reads *"drop Smith"* is unactionable
when two rosters are in play, whereas *"Dynasty: drop Smith"* is not.

`keeper` says the league keeps players between seasons, and defaults to `false`.
It is asked here rather than read from ESPN because ESPN's own keeper flag
describes a draft mechanic and reads identically in a dynasty league and a
redraft one — only you know which roster you are building for next year.

It changes one decision. In a redraft league a player out for the season is a
free roster spot, so he is the obvious drop. In a keeper league he is an asset,
and the app will not propose dropping him however little he does for you this
week; it goes after your genuinely weakest players instead — the bottom quarter
of the roster by per-game value — and says which ones those were on the approval
card. The default is `false` because the two mistakes are not equally bad:
treating a keeper league as redraft proposes a drop you can look at and reject,
while treating a redraft league as keeper quietly protects dead weight all
season and never mentions it.

**Each league is optimized on its own.** Category weights, the games-played
budget and the roster are league-local; nothing is pooled across leagues except
the ESPN cookie and the notification channel. A league whose roster fetch fails
is skipped for that run and the others still go ahead.

**Make sure `team_id` is the team you own, in that league.** The app verifies
ownership against your `SWID` before every write and refuses to proceed if it
doesn't match, because ESPN will otherwise honour an edit to a leaguemate's
roster with a cheerful `200 EXECUTED` and attribute it to you in the public
activity feed. For the same reason, listing one league twice is rejected
outright rather than deduplicated: one of the two `team_id` values would be a
team you don't own, and the app will not guess which.

## Extracting the `espn_s2` and `SWID` cookies

Private leagues require a logged-in session. ESPN has no API tokens, so the app
reuses your browser's session cookies.

> **Read this first.** These two cookies are equivalent to being logged into
> your ESPN account. Home Assistant stores app options in **plaintext** on disk
> and **includes them in backups**. Before you paste them in, turn on backup
> encryption: **Settings → System → Backups → ⋮ → Encryption**. Don't post your
> backups, your `.storage` folder, or full debug logs anywhere public. If a
> cookie leaks, log out of ESPN everywhere to invalidate it.

### Chrome / Edge / Brave

1. Log in at `fantasy.espn.com` and open your league.
2. Press <kbd>F12</kbd> to open DevTools.
3. Go to **Application** → in the left sidebar, **Storage → Cookies** →
   `https://fantasy.espn.com`.
4. Find the row named **`espn_s2`** and copy its **Value**. It's a long
   percent-encoded string (~300 characters, containing `%2F` etc.). Copy it
   exactly, with no leading or trailing spaces, and do not URL-decode it.
5. Find the row named **`SWID`** and copy its value. It looks like
   `{1A2B3C4D-5E6F-7890-ABCD-EF1234567890}` — **include the curly braces**.

### Firefox

1. <kbd>F12</kbd> → **Storage** tab → **Cookies** → `https://fantasy.espn.com`.
2. Copy the `espn_s2` and `SWID` values as above. Double-click a value to select
   the whole thing.

### Safari

1. Enable **Develop** menu: **Safari → Settings → Advanced → Show features for
   web developers**.
2. **Develop → Show Web Inspector** → **Storage** → **Cookies**.
3. Copy `espn_s2` and `SWID`.

These cookies expire after roughly a year, and sooner if you explicitly log out
of ESPN. When they expire the app will notify you that re-authentication is
needed; repeat the steps above and update the two options.

## Finding your `mobile_app_*` notification target

The Home Assistant companion app registers one notify action per device.

1. Make sure the companion app is installed and logged in on the phone.
2. Go to **Developer tools → Actions** (older versions: **Services**).
3. Type `notify.` in the **Action** picker and look at the list — you'll see
   entries like `notify.mobile_app_ians_iphone`.
4. Enter the part **after** `notify.` into `ha_notify_device`, e.g.
   `mobile_app_ians_iphone`.

Test it before relying on it: in **Developer tools → Actions**, pick your
`notify.mobile_app_…` action, switch to YAML mode and run

```yaml
action: notify.mobile_app_ians_iphone
data:
  title: Autopilot test
  message: If you can read this, the notify target is correct.
```

If no notification arrives, the slug is wrong or notifications are disabled for
the companion app on that device.

## Finding your Home Assistant user ID

Approval taps are checked against this ID so that only you can approve a move.

1. Go to **Settings → People** and click your own user.
2. Look at the browser's address bar:

   ```
   https://homeassistant.local:8123/config/person/edit/a1b2c3d4e5f67890abcdef1234567890
                                                       ^ this is your user ID
   ```

3. Copy that 32-character hex string into `ha_owner_user_id`.

Alternative: **Developer tools → Template** and render

```jinja
{{ user_id }}
```

while logged in as yourself.

Note this is the **user** ID, not the **person** entity id — it's hex, not
something like `person.ian`.

## The status page

Each league's panel ends with the week's games budget, and it takes **two**
numbers because one cannot answer the question:

```
Ahead by 149 · 30 left · 33 playable
```

**Left** is budget — your cap minus what you have already spent. **Playable**
is opportunity — the games your roster can still start between now and Sunday,
each day capped at the number of starting slots, because a night when twenty
of your players have games still only has eleven seats.

Which number is smaller is the whole thing. More playable than left means the
cap binds and the app will sit your cheapest players on the busiest nights —
normal, and nothing to do about it. **Fewer playable than left** means part of
your allowance will go unused, which is the one worth acting on, so it says so
in red:

```
Ahead by 20 · only 12 playable of 30 left
```

A spend counter on its own cannot tell you which you are in. Ten of forty used
looks alarming on a Wednesday and is perfectly healthy when thirty-three are
still playable — and the row above already tells you the spend, so the footer
is for what happens next.

Tapping **Approve** or **Reject** posts the decision and the page reloads
itself, so the card leaves the queue on its own — there is nothing to refresh
by hand. What takes the time is the work behind it: the write goes to ESPN, and
an accepted add/drop then re-reads your roster and re-plans the lineup, which is
several round trips and can run to fifteen seconds.

While that is happening the card dims, its buttons go flat and the one you
tapped says **Working…** with a spinner. Every other decision on the page is
disabled until the reload lands, deliberately: a second tap mid-flight replaces
the first navigation, so you would end up looking at one decision's result with
no sign of the other, and both would already have been sent.

The card is **not** removed on the tap, and that is deliberate too. Removing it
would claim the move went through, and that claim can be wrong — the approval
can be refused, or ESPN can reject the write and the proposal ends `failed`
with an error worth reading. "Working" is true of every outcome; the reload
tells you which one it was. If JavaScript is off, everything behaves exactly as
it did before: the form posts, the page reloads, you just do not get the
spinner.

Open the add-on and you get three views.

**Overview** is the one it starts on: this week's score for each league, then
anything waiting on you, then what the recent runs did. Everything is in
league columns — score at the top, approvals under it, runs under those — so a
column reads top to bottom as one league's story.

**Tapping a score** opens that league's matchup: both lineups slot by slot,
each player's opponent, tip-off time and points for the day, and the day's
subtotal for each side. A dash in the points column means ESPN has published
nothing for that player that day — he has not tipped off, or is not playing. A
`0.0` means he played and scored nothing.

**While a game is being played**, the tip-off time is replaced by where the
game actually is — `@NYK · Q2 1:16 · 25-20`, his team's score first — and the
minutes he has played appear under his points, as `17m`. A number without
minutes beside it does not say much: 12.0 in six minutes and 12.0 in
thirty-six are the same cell and opposite facts. The same line says `Half`,
`End Q3`, `OT 2:11` or `Final`. Both the lineup editor and the matchup sheet
show this; on a phone, where two rosters share the width, the matchup sheet
drops the NBA score and keeps the clock.

The minutes come off the same ESPN row as the points and cost nothing extra.
The quarter and the score come from ESPN's public NBA scoreboard, which needs
no cookie; it is read at most once every 25 seconds however many times the
page is refreshed, and if it cannot be read the tip-off times stay as they
were and nothing else on the page changes.

Under the score card is the week, one chip per day, each showing what both
sides scored that day. Tap one to see that day's lineups. The arrows beside
the week number go back through **previous matchups** — a different opponent
each week, with its own final score and its own day-by-day — and stop at the
week being played, because ESPN's schedule carries every future fixture as a
real row with 0.0–0.0 on it and there is nothing to see there. A finished week
says `FINAL` and *Won by* or *Lost by* rather than *Ahead* or *Behind*.

Under each league's approval column is a dropdown of **the swaps it did not
put to you** — add/drop moves the app found, weighed and withheld, with both
players, why, and the reviewer's own words behind a *Show details* control.
Two things land there:

* *Reviewer said no* — the review gate judged the swap and blocked it;
* *Review unavailable* — the reviewer could not be reached, so the swap was
  withheld rather than shown. A degraded run rather than a verdict, and
  coloured differently for that reason.

Swaps **you** rejected and ones that expired unanswered are not here. They
were your decisions, and the run log has them.

It is closed by default and is not rendered at all for a league that withheld
nothing, so a quiet week costs you nothing. That is the point of it: "Nothing
waiting" on its own cannot tell a quiet week from one where the reviewer
turned down six swaps a day, and those call for opposite responses.

Runs from before 2026-10-26 did not record withheld swaps as rows — the only
account of them is the line the run wrote in its own notes — so those lines
are read back and listed too. A recovered entry has the two names and the
verdict but no headshots and no links, because that is all the note kept.

**Team** is your roster, and the one place in this app where *you* move
players rather than the optimizer. Drag a player by the handle on the left
onto another player to swap their slots, or tap the slot pill and pick one.
Nothing is sent to ESPN until you press **Save lineup**; the bar at the bottom
counts what you have changed.

A few things the page will not let you do, because ESPN would reject the whole
write and take the rest of the lineup down with it:

* move a player whose game has already started — his handle is greyed out and
  his slot pill is disabled;
* put a player in a slot he is not eligible for — the menu only offers slots
  he can take, and a drag onto an illegal row turns red;
* put two players in one slot — a swap is a swap, so the counts cannot change.

If ESPN refuses a save anyway, the reason appears in its own words above the
roster and nothing has been changed. The roster you are then looking at is
re-read from ESPN, not the form you posted — so what you see is what ESPN has.

Only the Home Assistant user in `ha_owner_user_id` can save a lineup or
approve a swap, which is the same check the notification buttons use.

**Player names open his card.** Not ESPN's — this app's own, rendered over
whatever page you were on, so reading up on a player does not cost you the
page with the Approve button on it. It shows:

* his season and trailing 7/15/30-day averages, with **fantasy points per
  game** as the first column;
* a **game log** of every game he has played, each with the fixture and what
  he scored in your league's scoring;
* **recent news** — Rotowire's note on each game or injury, with ESPN's "Spin"
  on it, which is the half of a start/sit this app does not work out for
  itself.

The numbers are ESPN's own applied totals under your league's scoring rules,
not recomputed here, so the card can be held up against ESPN's and agree with
it to the last decimal place.

It is a real page as well as a dialog (`player?league=…&id=…`), so a
middle-click opens it in a tab and it still works with JavaScript off. A name
whose league is not recorded — a run journaled before that column existed —
falls back to his page on espn.com, since a card is league-scoped and *"who
has him"* is half of what it answers.

This exists because **ESPN's own card has no URL**. It is client state: in
ESPN's pages a player's name is an `<a>` with no `href`, and the address bar
does not move when the card opens. `playercard`, `player/card` and `player`
all render "Page not found", and the old `games.espn.com/fba/playercard`
redirect drops the id on the way. The two endpoints behind it are
`kona_playercard` on the league (which returns the aggregate splits **and an
empty game log** unless the request carries
`filterStatsForTopScoringPeriodIds`) and the public, cookie-free
`site.api.espn.com/apis/fantasy/v3/games/fba/news/players`.

Lineups you set by hand are written through the same path the scheduled runs
use, so they are journalled the same way. The next scheduled run will
re-optimize and may move players back; if you want a change to stick, turn
`autonomy_lineup` off.

## How a run works

At each time in `run_times`, the app works through your `leagues` one at a time.
For each one:

1. It pulls that team's roster plus projections.
2. It computes an optimal lineup and a list of candidate moves.
3. Moves allowed by your autonomy settings are applied directly (unless
   `shadow_mode` is on).
4. Anything else becomes a notification with **Approve** / **Reject** buttons,
   naming the league, and is listed on the status page until it is decided.

### ESPN can accept a lineup move and silently not make it

A transaction can come back `200` with one of its items quietly dropped. The
case that taught us this: a player ESPN has queued for IR in a later period
carries `injuryStatus: FUTURE_TO_IR` on his **roster entry** (not on the
player record, where the status is the medical one). Moving him to IR is
accepted and discarded at the period we write to, and refused with a 409 at
the period ESPN reports as current.

That matters beyond the one move. If the discarded item was supposed to free a
starting slot, the move that fills the slot overflows it and ESPN rejects the
**entire** transaction, so one bad item costs the day's whole lineup. The app
now refuses to plan an IR move unless the entry reads `NORMAL`.

Do not "fix" this by re-reading the roster after a write and comparing: ESPN's
read API lagged a confirmed write by more than a minute in testing, so that
check reports failures that did not happen.

### `BE` in `lineupSlotCounts` is not a cap on the bench

ESPN sends `rosterSettings.lineupSlotCounts` with a `BE` entry, and it is
tempting to read it as "this many players may sit". It is not. `BE` is roster
size minus the starting slots -- a 10-starter league with a 13-man roster sends
`BE: 3` -- and ESPN will happily accept a lineup with far more than that on the
bench. You can bench **every player you own** and field nobody; ESPN takes the
write without complaint.

Reading it as a cap is actively dangerous in a league with a games-played cap,
because it can make the only legal lineup unreachable:

| 2026-11-15, Chairman's | |
| --- | --- |
| Roster | 13 |
| Players with a game | 11 |
| `BE` as sent | 3 |
| Games left under the cap | 7 |

Eleven players needed somewhere to stand and only three could sit, so eight
had to start against a seven-game budget. The optimizer had priced the eighth
man *below* `lambda` and wanted him benched; it had nowhere to put him. The
owner benched him by hand in the ESPN app and the roster read back with four on
`BE` and `PG` empty -- which is to say ESPN never had a problem with it.

Going over is expensive. ESPN does not block the start; it counts the games,
flags `limitExceeded`, and drops the overflow from your score. Measured across
matchup period 3 of 2026-27:

| Over the cap by | Points dropped |
| --- | --- |
| 1 | 64.5 |
| 4 | 186.5 |
| 6 | 224.0 |
| 7 | 258.0 |

Note the first row: **one game over cost 64.5 points**, so ESPN is not dropping
your cheapest game. Treat the cap as a hard constraint, not something to
trade off against expected value.

Use `ids.effective_slot_capacity`, never raw `lineupSlotCounts`, anywhere a
slot capacity is enforced. It sizes `BE` at the active roster and leaves `IR`
untouched -- IR *is* a real cap, on its size and on ESPN's injury-designation
eligibility.

### A 409 from ESPN does not mean the roster is untouched

The companion to the section below, and it bites the other way round. A `200`
can mean nothing happened; a `409` can mean something did.

ESPN validates a lineup transaction as a whole, and on its way to rejecting
one it may **fix the roster first**. The case that found this was an IR
ejection. A player parked on IR whose designation improves -- `OUT` to
`DAY_TO_DAY` -- no longer qualifies for the slot, and ESPN does not move him
when the designation changes. It moves him the next time anything touches the
roster, into the first open seat, and that happens *during* the transaction
that is about to be refused.

On 2026-11-30 in Dynassty that seat was the one the packet had just freed.
Zach Edey went from IR into UTIL, Cam Whitmore's intended seat; the write came
back `Too many players in the UTIL slot (maximum 4)`.

The damage was in the retry, not the refusal. The stepwise fallback re-planned
from the roster read *before* the write, where Edey was still on IR, so:

- every item it sent for him carried `fromLineupSlotId: IR`, which no longer
  matched what ESPN held, and ESPN discards a mismatched item with a `200`
  rather than an error;
- the step planner ordered the batch believing a UTIL seat was about to open,
  and when it did not, stopped with *no safe order exists*.

Keyonte George had already been moved out of G and Brayden Burries never
arrived, so the G slot stood empty. Today's sweeps were at 15:15, 15:45, 16:15
and 18:15 -- the error's own promise that "the next sweep will re-solve it"
was six hours from being true, against a 16:00 tip.

So: **after any refusal, re-read before retrying.** This is the same rule as
the section below, applied to the other status code, and the stepwise writer
re-reads after every step for exactly this reason -- the 409 entry point was
the one place still planning its first step against a snapshot.

One consequence worth keeping in mind when reading a log: a player can leave
IR without the app asking, so an `IR ->` move in a plan is a statement about
where he was at read time and not a promise about where ESPN will have him a
second later.

#### The same refusal reaches add/drop, which runs second

Fixing the retry was not the whole of it. A run writes the lineup first and
considers add/drop afterwards, and the add/drop layer is handed the roster
read at the top of the run plus a flag saying whether the write landed. When
it did, the plan's target is projected onto that snapshot -- `_after_lineup`,
and the reason for it is a 2026-10-28 incident in this same file. When it did
not, the old code left the snapshot alone, on the reasoning that a write which
failed changed nothing.

That reasoning is what this whole section disproves. On 2026-11-30 the
Dynassty write was refused *and* Edey was ejected from IR in the course of
refusing it. Add/drop then counted 23 of 24 active spots -- he was still on IR
in the snapshot -- and an open active spot is the one condition under which the
app offers a pickup with **nothing going out**: an open seat costs nothing, so
it beats every real drop. The card went out as "add Cam Whitmore, nobody out".

Five hours and forty-nine minutes later the approval tap reached
`_preflight_add_drop`, which reads the roster fresh, counted ESPN's own 24 of
24, and refused:

    PreflightError: roster is full (24/24 active spots) and no drop was
    paired with this add

The preflight was right, and it is the only thing that stopped an illegal
write. But the pickup was lost, and add/drop is planned once a day, at 09:00 --
so a stale premise cost the whole day.

So: **a refused lineup write means the roster is unknown, not unchanged.**
Add/drop now re-reads it from ESPN before pricing anything, and if that read
fails too it declines the run's swaps outright and says so in the notes. Both
conditions together -- a refused write and an unreadable roster -- describe a
team ESPN is not answering for, and the asymmetry decides it: a day without a
pickup is a cost, and an irreversible drop priced off a roster nobody can read
is not a cost that can be given back.

A general form worth stating, because it has now been learned three times in
three places: **an unpaired add is legal only while the spot it goes into stays
open, and that premise has to be re-checked wherever it is relied on** -- at
the proposal, in the retry, and at the tap.

#### Re-reading was half of it: a seat can be occupied in waiting

The fresh read answers "where is everybody now". It does not answer "where
will everybody be once the lineup catches up", and an unpaired add needs the
second question answered too.

2026-12-03, Chairman's. The 09:34 write was refused on a slot limit. Add/drop
re-read the roster, exactly as the section above now requires, and ESPN's own
count was 11 of 13 -- Towns and Quickley both parked on IR, two genuinely open
spots at that instant. Two unpaired pickups went out, and the reviewer
approved both.

At 09:58 the first was tapped. Scoot Henderson was added, and then the
rebalance that follows every acquisition re-solved the lineup and wrote the
one that had been refused that morning -- `Karl-Anthony Towns IR->C` among
five moves, all verified applied. Three seconds later the second tap reached
the preflight at 13 of 13 and Toumani Camara was lost. The read was not stale;
the spot was occupied **in waiting**, by a man the plan was about to activate,
and the plan got its chance a second later.

So after a refusal the rule is: **a spot counts as taken when either account
has the man off IR** -- ESPN's read or the refused plan's target. That is
`_either_way_active`, and the two-sided shape is deliberate. Trusting only the
read loses Camara. Trusting only the plan brings back Edey, because a plan
that puts a man on IR whom ESPN has already ejected is a plan ESPN refused
once today. Neither account is the truth after a refusal, so the arithmetic
takes the worse of the two.

Only IR matters to this. `active_roster_use` counts bench occupancy, so which
active slot a man sits in does not change the count; whether he sits on IR
does. And the pessimism is bounded on purpose -- a man the refused plan leaves
on IR still leaves his spot open, and the free pickup that permits is still
offered, because add/drop is planned once a day and a spot wrongly called full
is a day lost.

### One recovered man on IR freezes the whole transaction wire

ESPN has a gate in front of acquisitions that has nothing to do with slot
counts, and it is absolute:

    ADD_DROP (409): No adds allowed until ineligible player in IL/IR slot
    is moved.    type=TRAN_ROSTER_ADD_IR_VIOLATION

An IR slot accepts exactly one designation: **Out**. The moment ESPN moves a
player off that -- to Active, Day-To-Day, anything -- while he is still
sitting on IR, the team cannot acquire anybody at all until he is moved.

2026-12-06, Chairman's. Immanuel Quickley recovered (ESPN's own status read
`ACTIVE`) while parked on IR, and all 13 active spots were taken. The lineup
layer did the right thing: it cannot seat him without a drop, and dropping is
not its job, so it reported him `ir_stranded`. Add/drop did half the right
thing: it tried to activate him, and the reviewer blocked every man cheap
enough to drop for him. Then it carried on and offered an ordinary swap, the
reviewer approved that, and the tap came back as a 409 traceback.

The shape of the mistake is worth naming, because it is not the slot
arithmetic this file spends so long on. The roster was not full in the way
`active_roster_use` measures -- the swap was paired, it vacated an active
spot, the count came out fine. A reader given "roster is full" would have gone
looking in the wrong place. **This is a second, independent precondition on
every add**, so it gets its own refusal with its own wording.

Both layers now know it:

* `_consider_addrops` stops before the pool read while such a player is on IR
  and says what unblocks the roster. There is no point reading free agents,
  projecting them and paying for a review to produce a card that cannot be
  tapped.
* `_preflight_add_drop` refuses an add and names him, so a proposal approved
  before the block appeared fails with a sentence instead of a stack trace.

Three things stay deliberately unblocked, because they are the way out:

* a **bare drop** -- ESPN gates adds, not drops;
* an **IR activation**, which carries a drop and no add;
* the **lineup write**, which seats him by itself the moment there is room.

The predicate is `ids.blocks_adds`, and it reads the player's *injury status*
rather than `RosterEntry.ir_eligible`. That field is false for three different
reasons -- not Out, IR missing from his eligible slots, or an entry injury of
`FUTURE_TO_IR`/`FUTURE_FROM_IR` -- and only the first is a violation. A player
ESPN has itself pinned to IR with a queued activation reads `ir_eligible`
false while sitting there perfectly legally, and refusing that team's pickups
over him would be the check inventing a block ESPN does not apply.

#### Who leaves is not the same question as who sits tonight

`surplus` is what a player adds over the days **left in this matchup period**.
It is the right number for benching somebody and the wrong number for releasing
him, and the planner used it for both.

On 2026-12-11 it offered to drop **Walker Kessler** -- 36.0 a game, 95% owned
-- to seat Luka Doncic. Utah had finished its week, so Kessler's surplus was
`+0.0`, and every bench body with a Saturday game scored higher than him. The
roster's best available player was, by that reading, its cheapest man. Dallas
had finished too, so the activation he was paying for was worth `+0.0` as
well: a permanent loss for no gain at all.

The error is structural, not a bad threshold. A quantity measured over the rest
of the week stops discriminating as the week runs out, and it reaches zero
information on the last day -- which is exactly when a returnee is most likely
to be stranded. The ranking was at its worst precisely when it got used.

So `solve/outlook.release_value` prices the **keep** decision instead:

```
release_value = per_game x p_play
```

Neither term shrinks with the horizon. `p_play` scales the points rather than
ordering ahead of them, which was the old key's other half -- a 0.90 against a
0.91 used to settle the question before quality was consulted at all.

One wrinkle, and it is the one that would otherwise have given away Luka. With
**no games left**, `p_play` is not low, it is *vacuous*: it answers "will he
suit up on the days that remain", and there are none, so ESPN reports `0.00`.
Multiplied in, that says a player is worthless to keep because his team has
finished playing -- the same mistake as surplus, reached by a different road.
So `games_left=0` drops the factor entirely and the player is ranked on quality
alone, which is the only thing a permanent decision should care about.

On the live roster the order came out worst-first as: da Silva 23.5, Oubre
26.6, Vassell 27.3, Scoot 28.2, Rollins 28.8, Joe 33.1, Dybantsa 35.6, **Kessler
36.0**, Quickley 37.6 ... Towns 51.0, Doncic 63.6.

### Can we afford the man we are about to drop?

`solve/addrop.py` used to say this could not be answered:

> we have our own roster to project but not the opponent's. That rules out any
> "this one is already decided" test, which would need exactly the number we do
> not have.

The first clause was true and the conclusion was not. `EspnRead.roster` has
always taken a `team_id`, so the opponent's roster prices through the same
pipeline ours does; what was missing was the request. `solve/outlook.py` makes
it -- one extra ESPN read per run -- and projects **both** sides to the end of
the period, day by day against the daily starting-slot cap:

```
Matchup: 547-446 vs I Will Lose One Day, and projecting the rest of both
rosters it finishes 975-854 (+121). Losing him costs 23 of that, leaving
+97, which is close with 836 still to be scored.
```

The opponent is priced through `build_projections` and the league's own value
model, **not** off ESPN's season averages, because the two disagree by more
than the margins being judged. On 2026-12-07 the engine made a week 876-846
that season averages made 925-975 -- the same matchup, opposite favourites.

The planner then walks the release order worst-first and takes the first man
the matchup can afford, where the cost is the **net**: the returnee plays the
remaining days too, so when he has more of them left than the man going out the
swap adds points rather than spending them. If nothing is affordable it
declines and says so, rather than reaching for whoever is cheapest this week --
because that man is cheap this week precisely because he has no games left,
which is a fact about the NBA calendar and not about how good he is.

A failed opponent read returns `None`, and `None` means *no opinion*: the
affordability gate is skipped entirely. A read that did not happen must never
be able to look like a comfortable lead.

### "He stays parked" was never the free option

`plan_ir_activation` used to answer one question: is the returnee worth more
than the cheapest man we would drop to seat him? When the answer was no it
declined, with a note saying he stays parked and that giving him away is a
call for the owner.

Both halves of that are wrong. Parking him is not free -- ESPN refuses every
acquisition the team makes while he holds the slot -- and "a call for the
owner" was never put to the owner, it went into the run notes.

So the comparison no longer decides *whether* to act. Unfreezing the roster is
not optional; the comparison decides only **who leaves**:

* returnee worth more than the cheapest drop → seat him, as before
  (`REASON_IR`);
* returnee worth less → drop *him*, a plain drop flagged as the IR move it is
  (`REASON_UNBLOCK`), costing the team nothing it wanted to keep;
* nobody droppable at all, him included → nothing to offer, and the user is
  told directly.

**A spent horizon is not worthlessness.** `surplus` is measured over what is
left of the matchup period, so on its last day every player whose NBA team has
finished reads +0.0 however good he is. On 2026-12-06 Quickley read 40.3 per
game and +0.0 because Toronto was done for the week, and the cheapest
droppable man read 15.3 and +0.0 -- a tie on the only number the gate looked
at, and breaking it in the returnee's disfavour would have given away the
better player to keep the worse one. Ties break on per-game quality, the same
tie-break `_pair_key` uses on a swap's drop side.

#### A veto is not a decision when the roster cannot transact

The reviewer refused all three candidates on 2026-12-06, and each refusal was
defensible: a 44%-owned asset in a career year is not worth losing for one
returnee's minutes. The trouble is that nobody had asked it that question.
What was actually at stake was every transaction the team would make for the
rest of the week, and the prompt did not say so.

Two things follow, and the app now does both.

**Tell the reviewer the stakes.** The IR-activation prompt already explained
that the returnee holds a slot he cannot score from. It now also says that
ESPN refuses every acquisition while he sits there, and that the drop should
be weighed against the week's transactions rather than against the points on
the line below.

**Then escalate, because a veto is not a plan.** If the reviewer still refuses
every candidate, the cheapest refused drop is re-offered to the user as a
question -- reason `REASON_UNBLOCK`, titled "ROSTER FROZEN -- drop to
unblock?" -- carrying the reviewer's objection verbatim. The user is the only
party here who can weigh a mediocre drop against a team that cannot pick
anybody up, and before this change nobody asked him: the condition was
recorded in the run notes, which is to say on a page nobody was looking at,
and the next thing that happened was a 409 on a pickup he had approved two
days later.

Such a card never auto-executes, however `autonomy_add_drop` is set. Autonomy
decides who approves a move the reviewer *passed*; it cannot promote one the
reviewer vetoed, or the escalation would be the app overruling its own safety
check and calling it a question.

When there is no candidate at all -- every droppable man on `never_drop`,
locked by a started game, or in a slot this run just filled -- there is
nothing to approve, so the user gets a plain notification instead. It
distinguishes two cases that want opposite responses: a roster with room, from
which the next lineup write seats him unaided and the user should do nothing,
and a full one, which needs a move in ESPN's own app.

### An empty starting slot is not always a hole

The write layer raises when a silently-dropped item leaves a starting slot
empty, because on 2026-11-11 that cost a whole game night: `George IR->SG` was
discarded, the `Rollins SG->BE` paired with it was not, and SG scored a
guaranteed zero while the write reported success.

The alarm measured occupancy against the **league's slot table**, and that
cannot tell a hole from a choice. A slot the solver deliberately left empty is
ordinary on a thin slate: if the only eligible bodies are a man who is Out and
a man whose team is not playing, the slot scores zero whoever sits in it, so
there is nothing to fill it with and nothing to raise an alarm about. (It costs
nothing against the weekly cap either way -- `solve/budget.py` prices a start
at `p_play`, so a man who is Out is a free seat as well as an empty one.)

It cried wolf twice:

- **2026-11-25, Dynassty.** `Jalen Smith F->IR` was refused three times, the
  fallback benched him, and F stood empty -- because lambda was 30.43 and every
  F-eligible candidate priced below it.
- **2026-12-02, Chairman's.** `Towns C->IR` came back `200` and was discarded,
  and G stood empty -- the only G-eligible men being Immanuel Quickley, Out on
  IR, and Keyonte George, who had no game.

Both were correct lineups reported as failed writes, with a traceback and a
push notification. The alarm also fires *before* the refused-IR branch, so it
threw away the one recovery that case has: Towns stayed in a scoring slot
rather than being benched out of it. That cost nothing on 2026-12-02 -- he was
Out, and an empty C scores the same zero -- but the recovery is not there for
that case. It is there for 2026-11-11, where the man ESPN would not move was
holding a slot the rest of the plan was waiting on.

So the alarm now measures against **the solver's target**: a starting slot is a
problem when the target asked for somebody there and ESPN did not put him
there. Specifically not against the stepwise path's `goal`, which looks like
the better answer and is not -- `goal` is rewritten as refusals arrive
(`goal[pid] = here`, "leave him where ESPN insists"), so measured against it
intent can never disagree with the roster and the alarm cannot fire at all.

The target is also right on its own terms for the benching fallback. When ESPN
will not take a player on IR, the stepwise path benches him and the slot he came
out of stands empty -- the target put him on IR, so it asks for nobody there,
and no alarm is due.

#### A slot limit *during* the retry is the same message again

Re-reading on the way into the stepwise path was not enough. The loop itself
treated any refusal from ESPN as fatal, and a slot limit is the one refusal it
must not.

`plan_lineup_steps` orders the moves so that **every step only ever fills a
slot the roster ESPN just reported shows as empty**. That is the whole
guarantee of the stepwise path. So a step that overflows a slot cannot mean the
plan miscounted -- it means the roster moved between the read and the write,
and an IR ejection is the known way that happens. Clearing two ineligible
players off IR therefore takes two refusals, not one.

**2026-12-03, Chairman's.** Karl-Anthony Towns and Immanuel Quickley were both
parked on IR, both improved to `DAY_TO_DAY`, so neither still qualified. The
plan asked for `Towns IR->C; Quickley IR->BE; Bey SF->BE; George BE->G`. ESPN
put an ejected man into G -- empty, and the seat the step was filling with
Keyonte George -- and refused with `Too many players in the G slot (maximum 1)`:

    ESPN refused lineup step 1 (...) after applying 0 move(s).
    The lineup is part-applied: nothing was written

Nothing was written at all. On a three-game slate, two players who had a game
that night stayed on the bench while five slots held players who did not.

So a slot limit at a step now re-reads and re-plans, like the 409 on the way
in. Two conditions bound it: a budget of two such re-plans per write, and the
roster must actually have changed -- a refusal ESPN raises without touching
anything is a disagreement re-reading cannot settle, and is still reported.

### A 200 from ESPN does not mean the lineup changed

This was the cause of the `Too many players in the SG slot (maximum 1)`
refusals that broke the morning lineup on 10 and 11 November, and it took two
days to find because ESPN reports it as success.

**ESPN will accept a lineup transaction, return HTTP 200, and silently not
perform one of the items.** Caught live on 11 November: the app sent
`Murphy SG->IR`, got a 200, and ESPN recorded the item as `SG -> SG` -- a
same-slot no-op. Murphy never left SG. The next write, `George UTIL->SG`, was
then refused with `Too many players in the SG slot (maximum 1)` -- which was
arithmetically correct the whole time. ESPN was counting two players in a
one-deep slot because there *were* two. The fiction was ours: we believed a
vacate that had never happened.

Three things make this hard to catch from the outside, all verified live:

* **The transaction record lies too.** `Jackson IR->BE; Murphy BE->IR` came
  back 200 with *both* items recorded as real moves, and a roster read seconds
  later had Murphy back on the bench. So `mTransactions2` will report
  `EXECUTED` for a move that did not take effect. Only the roster is
  authoritative.
* **Silence is not reserved for nonsense.** An ineligible player (`Cam
  Thomas`, ACTIVE) drew an explicit 409 naming the reason. Murphy -- `OUT`,
  with `ir_eligible` true, into an IR slot with room to spare -- was dropped
  without a word, four times. So there is no error text to match on.
* **Nothing about the request predicts it.** The same `BE->IR` item for the
  same player succeeded in the other league in the same minute, and
  `SG->BE` for him went through first try. Why ESPN refuses a particular IR
  placement is still unknown.

So the app no longer trusts the status code. Every lineup write is followed by
a **roster read-back**, and any item whose player is not in the slot that was
asked for is reported as refused, by name and by where he actually is. The
stepwise retry re-plans from that read-back rather than from what it assumed
its last write did -- which is the whole fix, because planning step two
against a fiction is what produced the 409.

When the refused item was a move *to IR* and the player is still in a starting
slot, the app aims him at the **bench** instead. The solver wanted him off the
floor; ESPN will not take him on IR; the bench is reachable and frees the slot
the rest of the plan is waiting on. Live, `SG->IR` was refused four times and
`SG->BE` went through immediately, letting the other two moves land behind it.
A refusal with no fallback -- a fill ESPN simply will not do -- is abandoned,
and the moves that depended on it are reported as unreachable rather than sent
and rejected.

**Both IR directions do this, and the flag that reveals it only appears
afterwards.** The roster *entry* carries a transaction status separate from the
player's medical one:

| entry `injuryStatus` | what ESPN silently refuses |
| --- | --- |
| `FUTURE_TO_IR` | moving him **onto** IR |
| `FUTURE_FROM_IR` | moving him **off** IR |
| `NORMAL` | nothing -- moves are honored |

ESPN sets the flag *in response to* the discarded request: it queues the move
for a later scoring period instead of performing it now. So the flag blocks
every attempt after the first and cannot block the first, which is why the
read-back is needed as well as the flag. The app refuses to plan an IR
placement for a `FUTURE_TO_IR` entry, and pins a `FUTURE_FROM_IR` player to IR
as lineup-locked -- ESPN will not move him this period, so the optimizer must
not build a lineup around a vacancy that will never appear.

The `FUTURE_FROM_IR` case is the more dangerous of the two, because the item it
drops is a *fill*. On 11 November the rebalance after an IR activation sent
`George IR->SG; Rollins SG->BE`; ESPN applied the vacate and dropped the fill,
so **the SG slot stood empty through a game night** and the write reported
success. A starting slot left empty is not a suboptimal lineup, it is a
forfeited one, so any refusal that leaves one now raises rather than warns.

Underneath that sits the step planner, which orders the moves so every
transaction only ever fills a slot that is *already empty* by the roster ESPN
itself just reported. That was built on 10 November, when the cause was still
unknown, to remove the question rather than answer it; it stands because it
also makes each step individually verifiable. A rotation -- A wants B's slot
and B wants A's, with nowhere to stage through -- has no safe serialization,
so it is sent whole; ESPN accepts those.

Two related things changed with it. Every lineup write logs its items, by name
and slot, *before* it is sent -- a refused transaction leaves no record on
ESPN's side at all, so without that line the only evidence of a failure is the
slot ESPN objected to. And the roster read names the scoring period the app is
about to write to, instead of letting ESPN pick: ESPN's read and write sides do
not change period at the same moment, and during that window an unqualified
read describes yesterday's lineup.

### Going over the cap does not stop the lineup

Nothing prevents ESPN accepting a lineup that crosses the cap mid-week, so
being over it is a normal state, not a contradiction. When it happens the app
prices further starts at **zero** and keeps fielding the best available
lineup, rather than refusing to start anyone.

That is deliberate. A game already spent cannot be won back by benching
someone. If ESPN still counts the over-cap game, benching a playable player
simply throws his points away; if ESPN discards it, benching and starting are
worth the same. Starting is therefore never worse and usually better. The
evidence points at the first case: ESPN's official total for a week matches the
plain sum of every starter's score, including starts past the cap.

What this does *not* do is choose which days to spend a scarce cap on. That
rationing happens while the budget is still live, and it will matter most in
the two NBA Cup weeks, where the cap falls to 23 and 11.

### The weekly games cap is not a fixed number

ESPN sends the cap as a **rate per game day**, not a weekly total, and it
assigns no scoring period at all to a date with no NBA games. So the real cap
for a matchup period is:

```
cap = round(limitValue x game days in that matchup period)
```

The app reads this fresh from ESPN every run. It is *not* a constant, and
assuming it was cost real points: matchup period 3 of 2026-27 (Nov 2-8)
contained election day, so the cap was **38**, not 44 — while the app planned
against 44 and the team finished the week at 39/38, over the limit.

Across the first eight matchup periods of 2026-27:

| weeks | game days | 10-starter cap | 11-starter cap |
|---|---|---|---|
| Oct 26 - Nov 1, Nov 9 - 22 | 7 | 40 | 44 |
| Oct 20 - 25, Nov 2 - 8, Nov 23 - 29 | 6 | 34 | 38 |
| Nov 30 - Dec 6 | 4 | 23 | 25 |
| Dec 7 - 13 | 2 | 11 | 13 |

Those last two are the **NBA Cup knockout stage**, which ESPN excludes from
fantasy scoring — no scoring period for Dec 4, 5, 8 or 11, with the grid
resuming on the 12th. During those weeks your budget genuinely collapses, and
a planner that believed 44 would spend most of it on games that do not count.

The status page and the scoreboard panel both print this week's real cap, so
`30 left` means 30 against *this* week's number.

### Tip-off lineup sweeps

The 09:00 run cannot see news that breaks after it, and the earliest tip-off is
seven hours later. On 2026-11-04 ESPN's feed called Trey Murphy III `PROBABLE`
at 09:00 and `OUT` the next morning; he spent the evening in Dynassty's `F`
slot scoring nothing while Bobby Portis (24.5) and Ziaire Williams (23.5), both
`F`-eligible with games, sat on the bench. That is **24.5 points** in a matchup
currently decided by fewer.

So the app now looks again. After the daily run (and at startup) it reads
today's tip-off times for the NBA teams you have a player on, and schedules a
**lineup-only** re-check 45 minutes before each distinct tip. Tips within 20
minutes of each other share one sweep, so a full slate costs a handful of
passes rather than one per game.

A sweep re-reads the roster and the injury feed, re-runs the same lineup
optimizer through the same games-cap pricing, and writes only if the answer
changed. It never looks at the waiver pool, never calls the reviewer, and never
asks you to approve anything — so it is cheap, it cannot spam you, and
re-running it is always safe. ESPN's own lock keeps it off anyone whose game
has already started.

**You hear from it only when it moves someone:**

```
Autopilot: lineup changed before tip-off
Dynassty:
Trey Murphy III: F -> BE
Bobby Portis: BE -> F
```

Most sweeps change nothing and say nothing. Sweep runs appear in the database
with `runs.kind = 'sweep'`, which also keeps them from being mistaken for the
day's run by the startup catch-up below.

Measured before it was built. Across every completed scoring period of 2026-27,
counting days a starter recorded zero while his NBA team played:

| league | days with a DNP in a starting slot | days a legal sub existed | recoverable |
|---|---|---|---|
| Chairman's | 3 | 0 | 0.0 |
| Dynassty | 3 | 2 | 45.0 |

Chairman's scores zero on that table because its scratches were unfillable —
on 2026-11-04 the only other `F`-eligible players were already starting and the
two bench players with games were guards. Whether a scratch is recoverable at
all is a question only the optimizer can answer, which is why a sweep re-plans
rather than patching the empty slot.

### If the app was not running when a run time came round

The scheduler keeps its jobs in memory, so a fire that lands while the add-on
is stopped is not replayed when it comes back -- a reboot across 09:00 would
otherwise cost you the whole day with no error anywhere. This happens more than
you would think: Home Assistant reboots the host by itself to commit OS
updates, at whatever time the update lands.

So at startup the app looks at the run times that have already gone by **today**
and at when the last run began. If a time passed and no run started after it,
it runs once, immediately, and says so:

```
the 09:00 run never happened -- nothing was running at the time;
doing it now, 23 minute(s) late
```

Two deliberate limits:

* **Only today.** A box that boots at 14:00 does not replay yesterday's 09:00.
  That plan is for a scoring period that has closed, and acting on it is worse
  than skipping it.
* **Only within six hours.** The earliest NBA tip-off is seven hours after a
  09:00 run, so a later catch-up would be seating players ESPN is about to lock.
  Past the window it waits for tomorrow.

Restarting the add-on repeatedly -- a deploy, say -- does not re-run anything,
because the day's run is already on record.

A league that errors out is logged and skipped; the remaining leagues still run,
and you get a notification naming the league and the error -- see below for why
that matters more than it sounds.

### Catching up only helps if the app is running to catch up

All of the above assumes the add-on came back. On 2026-12-09 it did not, and
the catch-up machinery never got a chance to fire.

The host rebooted together with its router. The supervisor starts add-ons as
soon as the host is up, which on a router reboot is well before WAN and DNS
are, so the very first ESPN read of the new process failed with a name
resolution error. `startup_checks` treated that the same way it treats a wrong
league id -- `ok = False` -- `main` exited with status 1, the watchdog retried
into the same not-yet-ready network, and the supervisor gave up. The next
morning the add-on was still stopped, the panel said only *"the app needs to be
started"*, and the 09:00 run had not happened. Nothing had notified anybody,
because the thing that would have done the notifying was the process that had
exited.

The bug was conflating two failures that deserve opposite answers:

* **A league we cannot reach** is a reason to *retry*. It is also the single
  most likely failure at boot, and the least informative, because at boot the
  network is the thing least likely to be ready.
* **A league we must not write to** -- a team the `SWID` does not own, an
  expired cookie, an indeterminate write from last time -- is a reason to
  *stop*, and still is.

So an unreachable league no longer prevents scheduling. It logs a warning
naming the leagues involved, and the scheduled run and the catch-up check both
re-read ESPN from scratch:

```
league 85600446 unreachable: Name or service not known
starting anyway: 1 of 2 league(s) were unreachable at boot ([85600446]).
A cold start races the network, so the first read of the process is the
one most likely to fail.
```

Two consequences worth stating plainly.

**The ownership check is skipped for a league that was unreachable at boot.**
That is safe, not an oversight: it is defence in depth, not the guard.
`EspnWrite._require_ownership` re-reads which teams the `SWID` owns and raises
`PreflightError` before *every* lineup write, add/drop and cancel, so a league
that slipped past the boot loop still cannot be written to by mistake.

**A permanently broken league is now a running add-on rather than a dead one**,
which is only an improvement if you find out. The add-on log holds about a
hundred lines, so an error written only there is an error nobody sees -- by the
morning after, three missed runs had already scrolled past. `run_once`
therefore notifies when a league fails, on the shared `autopilot-problem` tag
so that a league broken for a week replaces its own notice instead of stacking
seven of them.

Results are written to the status UI and to SQLite at `/data/autopilot.db`,
which is private to the app and included in backups. Every run row and journal
row records which league it belonged to.

## How it scores a player

Projections come from ESPN's own season projection blended with what the
player has actually been doing, and are then dotted against your league's
`scoringItems`. The blend is `games / (games + 2.5)`, where `games` is how
many are in his last-fifteen-days split — so four games of real evidence
counts for 62% of the mean and one game counts for 29%, capped at 75%.

That 2.5 is measured. Over the 2023–2026 seasons, for every player with a
projection and enough season left to score against, the blend of (projection,
first N games) that best predicted his next twenty games was fitted at nine
values of N on about 1,300 players each; the implied prior strength came out
between 2.2 and 2.7 games every time. It used to be all-or-nothing at ten
games, which meant the model could see nothing of a season until its third
week — and on 2026-10-28, game four, that started a player averaging 7.8
points on 7.5 minutes a night over one averaging 44.6. Two things your leagues pay for are **not** in what
ESPN projects, and the app fills them in itself:

- **Offensive and defensive rebounds.** Both of your leagues score `OREB` at
  1.5 and `DREB` at 1.0 and put no value on total rebounds. ESPN projects only
  the total. The app splits it, using each player's own offensive-rebound share
  from his actual stats where he has any and a league-average 25% otherwise.
- **Double-doubles.** Worth 4.0, 8.0 and 15.0 in your leagues, and ESPN
  projects none of them. The app estimates the rate from the player's projected
  line, then shifts toward his own observed rate as games accumulate — a third
  of the way after three games, two thirds after twenty.

Before this was found, both gaps silently resolved to zero, so every rebound in
both leagues was worth nothing and rebounders were priced at a fraction of what
they returned. Replaying the first week of the season against the real box
scores, the fix is worth roughly **30–55 fantasy points a week per league**.

If a league scores *both* total rebounds and the offensive/defensive split, the
app refuses to value it rather than paying twice for the same rebound.

## Why a playable man gets benched

Both your leagues cap **games played per matchup period** — 44 in the dynasty
league, 40 in the other — and the dynasty roster can generate far more than
that, so some nights a player with a game sits on purpose. The app prices one
game off the cap as a number (`lambda`, in the run notes) and starts nobody
worth less than it.

That price is computed from the startable games left in the week, and the word
doing the work is **startable**. A night on which 25 of your players have games
still has only 11 starting slots, so 14 of those games cannot be played at any
price. Counting them anyway makes the cap look scarcer than it is, which is
exactly the wrong direction: the app then benches men it could have started for
free.

This was wrong until 2026-11-02. The dynasty roster was producing 91 candidate
games of which 57 were startable, and the price came out at **25.72** when the
true answer was **0.00** — the cap was not binding at all that week, 42.3
expected games against a cap of 44. You could see it in the lineup: two of
eleven starting slots held men with **no game that night** while Ace Bailey, VJ
Edgecombe, Payton Pritchard and nine others sat on the bench with games. The
week before it left ten of eleven slots idle on the Tuesday and nine on the
Sunday — and both leagues still finished *under* the cap they were being
rationed against, 43 of 44 and 38 of 40.

Each day is now capped at its starting-slot count. When the cap genuinely is
binding you will still see playable men benched, and the note will say so with
the price; when it is not, every slot gets filled.

There was a second and larger half to the same symptom: **how many games the
app thought you had already spent.** ESPN fills its per-period counter as games
finish, so on the first day of a week it is empty — which means zero. The app
read "empty" as "missing" and rebuilt the number from a season-total delta
instead, and on 2026-11-02 that delta said **23 of 44 games already gone**
before a ball had been thrown, against a baseline left over from an earlier
week. With 21 games "remaining" instead of 44 the cap bound hard and the
rationing above was arithmetically correct — on numbers that were wrong.

An empty counter on a week's first day now reads as zero. And the season-delta
fallback is bounded by what the days have had room for — days elapsed times
starting slots, which a start cannot exceed however the week has gone — so a
baseline from the wrong week is refused rather than believed.

The run log now carries the whole picture on one line, so this is visible
rather than inferable:

```
games cap: 44 cap, 0 used, 7 day(s) left, 57 startable player-game(s)
           of 91 scheduled, lambda 0.00, utilization 1.04
```

Position eligibility is deliberately not modelled, so the ceiling is a slight
over-count. That is the safe direction. Over-counting prices the cap too high
and wastes points; under-counting prices it too low and **forfeits games
outright** — ESPN voids whole days once you pass the cap, and three teams in
your dynasty league threw away 141, 137.5 and 40.5 points that way in one week.

## When his role has changed

A projection assumes a job. ESPN wrote Nikola Jovic's assuming 24.6 minutes a
night; he is playing 13.2. The projection is not a noisy estimate of his
current role — it is an accurate estimate of a role he no longer has, and
averaging it into the mean adds a known error rather than information.

So the app compares the minutes a player is **actually** getting against the
minutes ESPN projected him for, and when they have come apart it believes the
recent games more. Specifically: past a 3-minute deadband the weight on his
recent form rises toward 0.90, reaching it at a 12-minute divergence, and the
window it reads switches from the last 15 days to the last 7 when the shorter
one shows the role is still moving.

Minutes rather than points, deliberately. Points move because the player
changed or because the ball bounced; minutes move because somebody decided. On
**1,588 player-days** from this season, fitted within player, fantasy points run
**+1.33 per extra minute** with an R² of 0.255 — minutes alone explain a quarter
of a player's night-to-night variation, and the relationship is linear from −12
to +10 minutes with no flattening at either end.

Three guards, each of which cost accuracy when it was missing:

- **Only players ESPN lists ACTIVE.** A hurt man's minutes collapse is an
  availability fact and the play-probability model already prices it. Jaren
  Jackson Jr's last-7 window was a single 10-minute game he left injured; read
  as a demotion it moved his value from 34.3 to 16.0 against an actual 30.7.
- **At least three games in the window.** The same point from the other side.
- **A deadband**, because every recent window wobbles a minute or two against
  every projection, and players inside it were already being projected almost
  exactly right.

Measured against what players actually scored over the following three games,
across 31 player-seasons on both rosters: mean absolute error **4.45 → 4.09**
and RMSE **5.59 → 5.50**. On the 13 players the rule moves, MAE **4.14 → 3.30**.
Both metrics had to improve — an earlier version cut MAE and *raised* RMSE,
trading typical accuracy for occasional large misses, which is the wrong trade
for a rule that benches people.

You will see this on the status page in a lineup move's reasoning, after the
form line: *"last-7 34.0 from 3 games, 78% of the mean — role expanded: ESPN
projects 30.7 minutes a night, he is playing 37.0 over the last 7 days"*.

### Who else is missing tonight

The rule above cannot see a role change that has not happened yet, and the
clearest case on your own roster is Anfernee Simons: his recent minutes are
*below* his projection, so it shrinks him — while his actual production runs far
above both, because LeBron James and Joel Embiid have been sitting and the
minutes they vacate land on him. No backward-looking window contains tonight's
absence.

So the app also reads, in one request per run, every player on every NBA team
your rosters touch, with his injury status and his season minutes. When a
starter-sized hole is missing from a player's rotation — 20+ minutes a man, 24+
in total — that is stated on the swap card and in the reviewer's brief:
*"Team-mates missing: Paolo Banchero (34 min/g, out), Jalen Suggs (33 min/g,
out), Anthony Black (28 min/g, out) — 95 minutes ruled out against his own 35.3
minutes a night."*

**It is reported, not priced**, and the reason is honest. Fitting "minutes
vacated by absent team-mates" against "minutes our man actually gained", on 246
team-days reconstructed from this season's box scores, gave a slope of **+0.014**
— indistinguishable from nothing — with buckets running −0.018, +0.003, +0.020,
+0.126 in no order at all. That is not evidence the mechanism is absent; it is
evidence this measurement cannot see it, for three structural reasons: "recorded
no minutes" bundles injured with rested with did-not-play; the archive only
holds players rostered in your two leagues, so most vacated minutes land on
players it cannot see; and position is everything — a backup centre absorbs
nearly all of a starting centre's minutes and a guard absorbs none, so averaged
over positions the effect cancels.

Rather than invent a coefficient and quietly move every projection with it, the
app states the fact and leaves the judgment to the layer that can reason about
position: the AI reviewer, which can say "Simons is a guard and Embiid is a
centre, but LeBron out means the ball-handling minutes have to go somewhere".
That is the kind of thing the arithmetic cannot do and a large part of why the
reviewer exists.

## Who he is playing

A projection is nudged up or down by the team the player faces that day. Two
numbers per NBA team: an overall multiplier, and an extra adjustment that
applies only to centre-eligible players.

Both were measured against **131,986 player-games** across five seasons of
ESPN's own per-game actuals. The write-up is in
[`docs/opponent-defence.md`](docs/opponent-defence.md); the short version:

- **Team defence is real.** Split a season's games into odd and even days, fit
  each half separately, and the two halves agree at a reliability of
  **0.75–0.90**. Last season predicts this season at **r ≈ 0.43–0.61**, which
  is what makes the number usable in October before the current season has any
  games in it.
- **Splitting it by all five positions is mostly noise** — reliability 0.25.
  The signal lives on one axis: *centres*. Rim protection is a structural team
  property. "Soft against shooting guards specifically" is not.
- **It is small.** The spread is about ±3.5%, up to ±9% on a centre at the
  extremes. Out of sample it is worth roughly **+1.2 fantasy points a week**,
  nearly all of it on the ~17% of days where it actually reorders the lineup.
  The rebound fix above was worth 30–55 a week; this is 25–45 times smaller.

So it is wired in because it is almost free once the archive exists, not
because it will decide a matchup. A player whose opponent cannot be resolved,
or whose team is not in the fitted table, gets exactly 1.0 — no adjustment in
either direction.

The fit is cached in the database for a week and refreshed from a **public**
ESPN endpoint that needs no cookie, so a dead `espn_s2` cannot take this with
it. If the fit cannot be obtained at all the run proceeds without any opponent
adjustment, which is what the app did before this existed.

What it deliberately does **not** do is notice that a player had a big game
against this opponent a fortnight ago. One game against one team is a single
observation against a per-game error of about 10 fantasy points, and the
apparent effect is almost always "this team is bad at guarding his position"
rather than anything about him. The first is measurable over hundreds of games
and is what the table above holds. The second is folklore.

## What it believed, and what happened

Every run writes one row per player to a `forecasts` table: the projection it
used, the availability it assumed, and whether it started him.

Nothing reads this yet. It is recorded because the numbers cannot be recovered
later — ESPN overwrites its season projection as the season moves, so the only
chance to capture what a lineup was set on is the morning it is set. The
actuals keep indefinitely: ESPN will replay any past day's lineups and box
scores on request. So "what happened" can be reconstructed whenever you like,
and "what did we think would happen" cannot.

This is what makes the model checkable against results rather than against
itself. The rebound bug above was found exactly this way, by hand, before the
table existed.

## Troubleshooting

**App won't start, log says a required option is not set.** One of the required
options is empty. Open the Configuration tab and fill it in. The default
`leagues` entry ships as `league_id: 0, team_id: 0` as a placeholder and is
rejected on purpose — replace both numbers with your own.

**App won't start, log says a league is configured twice.** You have two
`leagues` entries with the same `league_id`. Delete the one whose `team_id`
isn't your team. See *Configuring your leagues* above for why this isn't
silently merged.

**`401` or `403` from ESPN.** The cookies are wrong or expired. Re-extract both
`espn_s2` and `SWID`. The most common mistakes are omitting the braces around
`SWID`, URL-decoding `espn_s2`, or copying from a browser profile that isn't
logged in.

**Approval taps do nothing.** `ha_owner_user_id` doesn't match the user tapping.
Confirm it with the `{{ user_id }}` template above while logged in as yourself.

**Nothing happens at the scheduled time.** Check `timezone` is the IANA name
(`America/Los_Angeles`, not `PST`) and that `run_times` entries are 24-hour
`HH:MM`.

**It says it did something but ESPN is unchanged.** `shadow_mode` is still on.
That's the point of shadow mode — turn it off to go live.

**Swaps stopped being proposed after I added an API key.** Look at the run notes
on the status page. A swap withheld because the reviewer *could not be reached*
says so and quotes the error — an invalid key reads as `401`, an unknown model
name as `404`. That is the fail-closed path working: the key being present is
what tells the app swaps must be reviewed, so an unreachable reviewer blocks
rather than waves them through. Clear `anthropic_api_key` to go back to
unreviewed proposals.

**I approved an add and he is still on my bench.** Either the acquisition was a
waiver claim, which does not take effect until ESPN processes it overnight, or
`autonomy_lineup` is off, in which case the log says what it would have started
him over. Both cases sort themselves out on the next run — the first
automatically, the second once you move him or turn lineup autonomy on.

**I only ever get one add/drop suggestion.** That is usually the correct answer
rather than a setting: only a player who can get into your starting lineup gains
you anything, and each pickup raises the bar for the next one. Check the run's
notes on the status page — they say where the list stopped, whether it was the
pool, the acquisition limit, or the reviewer. `addrop_max_moves` is the ceiling,
not a target.

**I got no add/drop suggestions at all, and the notes say the reviewer blocked
every one.** Working as intended. The arithmetic proposes on this week's points
alone, which makes a star having a quiet week look like the cheapest man on your
roster to give away; the reviewer is the part that knows who he is. A run where
all five candidates were refused is a run where the app wanted to make five bad
trades and was stopped. Read the verdicts on the status page — if you disagree
with one, add that player to `never_drop` so neither layer raises him again.

**I got three suggestions and approved the last one, and the gain was smaller
than the card said.** Expected, and the card says so. Each entry after the first
is priced as if the ones above it go through; taking only the bottom one prices
it against a roster that includes the players the other two would have replaced.
Nothing is broken — the swap is still a gain, just a different one.

To get more detail, set `log_level` to `debug` and check the app's **Log** tab.
Cookie values stay redacted at every log level.
