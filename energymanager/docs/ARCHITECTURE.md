# EnergyManager architecture

This is the single maintained architecture and implementation specification. Update
this same file as requirements and implementation evolve across releases and chats;
do not create a new handoff document for each version. Renamed from
`architecture/Architecture_Proposal.md` on 1 November 2026 to reflect its maintained role.
The active application is `energymanager/`; its version is recorded in config.yaml and
the changelog. Technical content last reviewed: 2 November 2026.
Accepted changes awaiting implementation are explicitly labelled below; they must not
be mistaken for behavior already shipped in the application.

Repository-wide chat and coding rules live in the root [AGENTS.md](../../AGENTS.md).
It directs chats to this architecture, the ongoing backlog and the required coding
skill, and records the user's permission and conversational preferences.
From the remainder of V4.5, each release stream has paired architecture and
implementation chats, registered in [WORK_STATE.md](WORK_STATE.md). Architecture
discussion may continue while authorized implementation tasks proceed. Later decisions
are labelled pending and do not silently amend a task already in progress.

Confirmed user decisions take precedence over engineering proposals. This document
records the resulting behavior and technical contracts; [DECISIONS.md](DECISIONS.md)
retains the decision context. [BACKLOG.md](BACKLOG.md) records ideas
that require separate implementation authorization. Original draft wording remains
available in [Git history](https://github.com/Nxt-1/EnergyManager/blob/9d8a6944c20472df5b7b30b04cf14dcabea195c3/energymanager/docs/architecture/Architecture_Proposal.md)
and the preserved local architecture records.

Development capacities, tariffs and efficiencies are **synthetic provisional
parameters** unless explicitly verified for the installation. PV geometry and correction
tables were recovered from the original installation configuration. Verification weather
and measurements are labelled synthetic fixtures or public references. Do not substitute
these for installation evidence or fabricate the missing historical native archive.

## Scope and component boundaries

Schedule EV and ESS jointly over the full seven-day horizon with intervals no longer
than five minutes. Keep forecasting/input collection, explicit requirements, one bounded
MILP planning process, independent fast control, validated publication and persistence
as separate responsibilities. Full solves must not block live summaries or protective
control. One accepted shared plan supplies both resources' intended trajectories and
permission scope. Live ESS balancing and EV power modulation adapt execution to current
loads and production; the schedule is not a rigid instruction to reproduce forecast powers.
Ordinary execution differences do not make its original calculation invalid. See the
snapshot-planning contract below, implemented in4.4.4.

Release4.5.0 implements the first profile-management milestone of ARCH-005, integrated
with the current4.4.17 system. Scheduling suggestions are a subsequent milestone. These loads remain
in the existing household forecast until explicit scheduling/background separation is
implemented and verified. DHW, general appliance recognition (ARCH-006), learned driving,
advanced forecasting and a standing ESS reserve for unforeseen peaks remain deferred.
ARCH-009 is implemented as a dedicated visual EV schedule page.

### Shared PostgreSQL storage (ARCH-029, V5 foundation)

In the PostgreSQL topology, Home Assistant Recorder and EnergyManager have separate
write owners and schemas in one database. Recorder retains the selected original
entity states, their source timestamps and units. The application archives its
validated observations, derived household and appliance capture data, and execution
events. A repeat read of the same validated observation does not create a second
measurement record. Decision evidence retains the exact frozen inputs and result
with digest, format and producer versions. Accepting a decision and assigning the
recoverable accepted-decision reference are one transaction. Recovery still requires
fresh inputs and compatible authorization.

The versioned `energy_analysis` interface exposes selected Recorder entities and
separate forecast, decision and execution records. An allowlist selects Recorder
series. The query function resolves Recorder tables at execution, allowing Recorder
to migrate its own schema without dependent application views. It returns the
original source ID, time, state and unit, including unavailable states. Forecast and
decision IDs and explicit time intervals support analysis joins. See the
[isolated setup and verification procedure](RUNBOOK.md#shared-postgresql-fixture-arch-029).

History, energy estimates, forecast learning, appliance capture, incident history,
plan recovery and Diagnostics use the selected storage backend. Graphs and export
read on independent connections. In PostgreSQL mode, daily grid totals use the
original cumulative counter state at local midnight from Recorder. Diagnostics scans a repeatable-read
snapshot in its worker and exports the application planning dataset. The separate
SQL analysis interface provides the selected original Recorder series. Control
event writes use a bounded, retrying worker. The runtime reports rejected writes and
archive backlog failures. A database outage with an exhausted in-memory backlog or
an interrupted process can leave a gap in application event history.

Existing SQLite remains the default until a separate cutover. Installation
retention configuration, existing history migration and the V5 release remain
deployment and integration work.

### V5 joint planning and activation

V5 is the ordinary EV, ESS and appliance planner. It uses one primary score
with the agreed energy and inventory economics, charging continuity, time to
required service and battery care. Goal, source, peak and device permissions
remain hard constraints. The established manual charging and guarded approval
workflows retain their own triggers. A V5 timeout does not select those routes.

The timed EV model accounts for the forecast acknowledgement clocks, current
ramp, partial intervals and measured progress. A feasible continuation seed
can be retained independently before the primary search completes. Preparation,
solves, audit and admission share one 120-second request deadline.

Only a checked candidate whose archive acknowledgement was received in time
can be activated. The activation record and recovery reference commit together.
Late or unconfirmed candidates are diagnostic evidence. Recovery checks the
generation, input validity and actual device state before dispatch.

See [V5 verification](VERIFICATION.md#v5-joint-planner-and-ess-acceptance).


### V5 live Home Assistant subscriptions

Pushed updates are the default for live HA inputs across EnergyManager. Use one
backend subscription to the configured entities. Establish a complete initial
state, apply entity changes to a shared validated cache, and rebuild it on
reconnect. Forecast work and historical queries run independently of this feed.
Native HA display, app display, control, diagnostics, counters and appliance
capture use the push path appropriate to their inputs. An explicit current-state
read can still initialize, resynchronize or verify a specific operation.

The user confirmed that each decision requires its own evidence. P1 alone
establishes actual grid import and measured billing peaks. Use its direct import
and imported energy so far for immediate quarter protection, even while derived
household demand is uncertain. Credit extra charging headroom from an actuator
change only once fresh P1 evidence shows it. Existing permissions, source and
actuator limits still apply. Combine grid, EV, ESS and PV readings for household
estimation only when their measurement times make the result usable. Exclude
unreliable combinations from planning and learning.

Input availability follows the current HA subscription state. A valid reading
remains usable while HA reports it as available, including an unchanged value
of zero. Missing, removed, unknown, unavailable or invalid readings count as
absent for the decisions that require them. Use a connection-level heartbeat
to detect silent disconnects. Input availability needs no per-entity counters
or expiry timers. Each action still needs its own evidence.

When an ESS action loses a required input, its fallback is a 0 W setpoint.
Send it when the command path is available. On complete connection loss, revoke
command authority from the old cache and treat the physical ESS response as
unknown until observed. The inverter's local fallback remains to be verified
for the configured setpoint. Resume from a newly validated subscription state.
Interpret 0 W here as the ESS AC power target. Verify the actuator mapping can
express ESS idle. A Victron grid target of 0 W requests zero grid exchange,
which can cause the battery to supply household load.

Proposed execution contract:

- Keep device timestamps and the app's receipt times separately. Validate known
  actuator transitions and independently arriving meter updates against the evidence
  each action requires.
- Trigger fast control on relevant input and accepted-plan changes, with timers for
  phase and ramp deadlines, quarter rollover and health checks. The ESS can dispatch
  while an EV command is pending. A structural change such as EV reconnection can
  request a new solve. Ordinary power changes inform the next planning snapshot.
- Store the canonical measurements once under ARCH-029 and keep exact decision
  inputs and meaningful execution events. Sample-and-hold consumers such as appliance
  capture retain durations and mark gaps. History and forecast work stay off the
  control path.

Verify delayed and out-of-order meter/inverter updates, a quiet healthy stream,
required-input loss with a working command path, complete disconnect and reconnect,
and slow EV writes. Measure HA event receipt to ESS command and command to measured
ESS response separately.

### V5 ESS dispatch during planned idle

The accepted plan specifies ESS charge, discharge or idle intent and the allowed
energy sources and destinations. Honor planned idle during ordinary household
import. If no plan is usable, default to ESS idle. The fast controller can override
idle for a qualifying quarter-hour peak
using the evidence in the [v5 live input contract](#v5-live-home-assistant-subscriptions-pending).
Limit the intervention to the remaining quarter's need and the available physical
power and energy. Account for actual battery use in subsequent control and plans.
Peak intervention authority and a standing reserve for unplanned peaks are separate
decisions. Evaluate a reserve against a baseline that has the same protection and
uses ESS stock available at the instant of the event (ARCH-008).

For ordinary dispatch, convert the plan's average power and interval duration
to an energy target. Let the controller vary instantaneous power within that
interval, subject to the energy allocation, intended purpose, live power and
battery limits, source permissions and the quarter import budget. Keep real
elapsed battery use in the accounting. Routine household support can finish
below its allocation if the expected demand is absent. Catch-up cannot create
an unplanned export or grid charge. Material shortfalls that affect required
work inform the next planning decision.

An allowance for household support is an upper bound. Explicit actions such
as a reserve refill or export to create PV headroom have a delivery target
and a time window. Keep measured delivered energy separate from pending
commands. Recheck the actuator when the remaining allowance is due to run
out, even if HA reports no further changes. Account for response delay at
exhaustion and at the interval boundary. Preserve actual energy already spent
at plan handover. A replacement plan allocates only its remaining period.
Keep instantaneous limits and the P1 quarter budget authoritative throughout.

After reserve use, replenish the measured deficit to the automatic minimum.
Allow up to three hours from reserve use for expected surplus PV. Replanning
does not restart that window. Use grid power at the earliest feasible opportunity
for the deficit that PV cannot cover within the window. Give due refill priority
over the ordinary weighted schedule. Move flexible work, including required EV
charging, to free earlier import headroom even if this worsens the weighted
score, provided all required deadlines, source permissions, physical limits
and the authorized peak remain satisfied. Refill can continue beyond three
hours when those constraints limit delivery.

Protect against unexpected excess above the quarter's intended peak. If the
accepted plan legitimately schedules a higher quarter, include that planned
outcome in the protection target for that quarter. Reserve discharge can address
an unexpected increase above it. An ordinary replan responding to the deviation
does not itself grant a higher peak.

Reduce controllable loads, including EV charging, where their permissions and
physical limits allow it. Use peak reserve for the remaining need. The ESS can
bridge the measured response delay when waiting for the load reduction would
put the quarter at risk.

Proposed timing rule: compare the P1 energy already imported plus projected
remaining imports with the quarter's energy budget. Wait through a brief
excursion while a later response can still recover the projected excess. Act
once the excess is reasonably persistent or another measurement-and-response
cycle would leave too little time or deliverable power. Include the inverter's
available power, remaining battery energy and response delay. Count measured
EV and ESS response as delivered and account for pending action delay in the
projection. Retest on new P1 readings and release the reserve when justified.

For the timing check, start with a provisional 2 kW of sustained AC output per
available Victron unit. Apply any lower known inverter, battery or shared system
limit. Count only additional power beyond the ESS output already included in
the projection. This estimate determines when to act. Actual dispatch remains
subject to the installed power limits and measured response.

The v5 reserve design distinguishes the automatic operating minimum from the true
lower discharge limit. Configure, store and display both as state-of-charge
percentages. Use the configured ESS capacity to convert them to kWh where the
planner or controller needs an energy quantity. These limits govern actions.
A valid measured state of charge remains valid below either limit. Preserve it
as the initial stock for the planner and controller. At or below the true lower
limit, allow recovery charging and block battery discharge. At or below the
automatic minimum, clear any ordinary discharge request at the ESS actuator.
Discharge between the two limits requires an active quarter-hour peak protection
decision supported by P1. Clear that discharge request when its justification
ends. Use the idle target unless an authorized charging action is active. The
controller enforces both limits in its commands even when the inverter also has
its own lower limit. Check measurement availability, type, units and the battery's
possible measurement range separately from dispatch authority.

Verify a previous discharge request is cleared as SoC reaches the automatic
minimum, a P1 peak override can use the reserve, and that override clears when
the peak threat ends or the true lower limit is reached. For installation
acceptance, verify the command mapping and measured response.

### Appliance profiles (ARCH-005;4.5.0)

The standalone and managed native HA dashboards have an Appliances page. Supported
program identities are dishwasher Eco and optional Heavy, and washing-machine whites
60 C, darks 40 C, darks 30 C and coloured 40 C. Heavy remains optional; an empty profile
is not fabricated. Mazak has editable provisional flat averages: Program 2,500 W,
Light 3,500 W, Production 7,000 W. There is no learned Mazak cycle or assumed duration.

The user confirmed arming the next cycle, reviewing before saving, configurable idle
completion and profile management before scheduling suggestions. Each machine maps to
its own dedicated HA power sensor (W/kW) on the Appliances page. No entity is assumed.
HA power-entity discovery uses the existing authenticated, read-only settings discovery.
Sensor mapping, threshold, idle timeout and Mazak averages persist immediately in the
existing SQLite store, separately from restart-required installation JSON. Saving them
cannot operate a machine or change EV/ESS authority. Global profile-library revisions
reject stale edits/selections from another view. Demo/configured libraries are isolated;
demo cannot collect live profiles.

Record next cycle snapshots the selected machine, program, sensor, settings and optional
load/options notes. Only explicitly armed machines are polled. The backend records at
five-second polling cadence after each read, independently of browser lifetime and the
planner. It first observes idle at/below the threshold, then starts when power rises
above it. The provisional defaults are 10 W and 15 idle minutes, configurable per
machine (1–120 idle minutes); actual standby levels and quiet phases need installation
validation. Renewed activity resets the idle timer. Failed/invalid reads and polling
gaps over 15 seconds cannot count as idle or continuous coverage. HA's available
unchanged readings remain valid; report timestamps are not new device-freshness gates.
The sensor's own resolution/update cadence limits recorded detail; no sub-sample peaks
are claimed. Finish now is an explicit alternative; there is no automatic machine start.

Idle completion retains the full tail for review and suggests trimming at the beginning
of the final idle period. Review shows the original power graph with gaps and the
selected trim range, duration, measured energy, time-weighted mean and interval peak.
Statistics use left-held measured power only across valid adjacent samples no more than
15 seconds apart. Partial coverage is labelled and cannot be selected as a reusable
profile. User confirmation establishes that the chosen range is a complete cycle;
energy alone cannot establish completion. A 24-hour arm/capture cap bounds sessions.
Service interruption keeps raw evidence for inspection but disallows selecting the
interrupted run. An armed restart requires new idle evidence before detecting a start.

#### Recorder readiness feedback — V45-A003 (implemented in4.6.7; 9 November)

The user wants clearer positive feedback that a manually armed recorder has observed
idle and is ready to detect the machine starting. Use one clear status location directly
beneath Record next cycle in the expanded appliance card; do not duplicate this indicator
on the collapsed card. Identify the armed program and show its latest measured power.
Update automatically from the active capture: waiting for idle, confirmed ready to record
with an explicit cue that the user can start the machine, and recording once capture
starts. Before a valid reading or when measurements/status are unavailable, show that
explicitly and do not retain a misleading Ready indication or treat missing power as zero.

Use the existing backend status, idle_seen, last_power_w and observation evidence, with
the existing threshold, polling, gap/restart and freshness contracts. This is a feedback
change, not a new idle dwell time, arming/start policy or hardware command. Bosch's
automatic feedback-driven capture behavior remains separate. Keep the display concise
and combine text/icon cues with colour where helpful.

Completion criteria: both dashboards visibly progress from waiting through confirmed
idle to recording without opening program groups/Details; display the active capture's
power and program; handle read failures, missing/stale status, recovery and restart
without false readiness. Preserve input/trim drafts and existing recorder transitions.
Verify with deterministic local/fake readings. On 9 November the user explicitly
authorized this implementation handoff only once the V4.6 EV implementation finishes.
At authorization, the registered EV implementation chat was working on EV-A008;
regression/release checks were still in progress. Do not dispatch V45-A003 before
that task's confirmed completion. Reconcile its released main changes and version
order before implementing this follow-up. See WORK_STATE.md for the completion watch.
EV-A008 completion was confirmed on 9 November by its implementation chat's completed
release report:4.6.6/068307cbc1319aaff0fa80d4e24c68a342a084b5, with CI and image
publication successful. Release4.6.7 incorporates that complete release before this UI change.

Both dashboards render one text/icon status immediately after the manual arm button,
inside the expanded recording form. It identifies the capture's actual program from
the library, independently of the selector or an unsaved name draft. The arm response
shows Waiting for idle / Power unavailable until a valid read. Confirmed idle shows
Ready to record / Idle detected — start the machine and actual watts (including0W);
running captures show Recording. Finished/interrupted captures leave this live indicator;
their existing review evidence remains in the library. Bosch automatic capture is excluded.

Feedback uses status, idle_seen, last_power_w, error and last_at, with backend now and
the published maximum_gap_seconds (15s). Advance age by monotonic browser time, including
status-request latency. Failed/missing/old status, sampler failure, missing/failed power,
invalid times or observations older than that gap withdraw Ready and label unavailable;
missing power is never shown as0W. A local one-second display tick prevents a hung status
request from leaving Ready indefinitely; API polling remains five seconds. Current
available unchanged HA reads stay valid regardless of HA change/report timestamps.
Restart's existing cleared idle_seen/last_at requires fresh idle confirmation. No idle
dwell, threshold, recorder transition, persistence schema or hardware policy is added.

The feedback renderer updates only indicator text/state. Input/name/notes and the
active review/trim form remain intact while existing library polling continues. The static armed acknowledgement is removed; recovered
status/sampler errors clear their own acknowledgement without erasing unrelated errors.
Older same-revision profile responses cannot replace a newer post-arm snapshot. Verified
with local synthetic reads/status faults and recorder restart; installation unverified.

The existing database adds indexed appliance_recordings and appliance_samples tables.
UTC timestamps/raw W, source, program, settings, quality failures and load notes survive
restart. Review/save stores immutable selected bounds/statistics on that recording.
From4.5.3 each program has an explicit included set of complete reviewed recordings.
Saving a new cycle adds it to that set; add/remove actions retain all original evidence.
An old selected recording upgrades as the sole contributor; older unselected recordings
are not silently included. The legacy selected ID remains a compatibility marker;
members are the averaging contract. Selection and saving its recording are transactional.
Equal-weight means align each trimmed start to elapsed zero, retain real durations and
count zero only after a confirmed complete cycle ends. No phases are stretched or
averaged across missing data. Mean energy equals the arithmetic mean of measured
cycle energies. The graph extends to the longest cycle; show mean cycle duration
separately. Build sparse sample-held curves in a ten-second bounded read-only SQLite
worker, outside control, and reject a result if its library revision changed.
GET /api/profiles/{machine}/{program} returns the derived curve and statistics; library
polls return lightweight membership/energy/duration summaries without loading raw samples.
The library lists the latest 100 nondiscarded recordings and separately returns included
profiles even if older; their contributor controls remain available when inspecting the
average. From4.5.5 explicit confirmed deletion permanently removes a recording and its samples; otherwise raw evidence is retained. Discard hides unfinished/unselected
captures without deleting evidence. Saved cycles can be inspected and reselected.

The existing same-origin/ingress boundary protects GET /api/profiles,
POST /api/profiles/{configure,arm}, GET /api/profile-recordings/{id} and recording
POST actions finish/preview/accept/select/discard. New frontend assets use the existing
versioned bundle. Unexpected recorder termination is exposed in profile status.
Save/select responses return the resulting library revision. The initiating view advances
only forms matching the successful previous revision; it retains other drafts and never
uses an ordinary poll to bypass another view's revision conflict. Failed SQLite writes
cannot update in-memory settings or leave selection ahead of persisted recording evidence.

From4.5.3 power curves are thinner on Overview, Planning, task details and Appliances;
SoC widths are unchanged. Recording reviews reuse the shared timestamp/W cursor and
mouse drag, wheel zoom, two-finger pan and pinch navigation. Profile windows are bounded
to their capture, with a one-second minimum or the whole shorter capture. Start/end
handles shade their selected interior, synchronize with the numeric seconds on every
move, support keyboard arrows and cannot cross. Text entry must be valid before updating
the graph/preview; changing bounds clears the complete-cycle confirmation. Show selection
and Full recording restore useful windows. Preview responses cannot overwrite newer
bounds or another recording. From4.5.4 saved recordings also expose editable trim fields
and handles.44px labelled HTML Start/End grips sit above the inspection tooltip;
SVG boundary lines retain wide drag targets and inspection overlays cannot intercept them.
POST /api/profile-recordings/{id}/revise validates explicit review, complete coverage
and library revision, then creates a new saved recording with copied original samples,
revised bounds/statistics, capture_id and trimmed_from provenance. This is one SQLite
transaction with membership replacement; a failure cannot leave copied evidence or
selection ahead of committed data. Every previous recording/statistic remains immutable.
At most one trim revision per physical capture contributes to an average. Selecting an
older version restores it in place of the current one, rather than duplicating the
capture's weight. Success opens the new version at its returned library revision so a
second edit cannot reuse the previous form's revision. No new machine run is started.

#### Recording-list and trim cleanup (ARCH-018;4.5.8)

Implemented in4.5.8; verified offline, live unverified. The user selected foldable
program groups for a compact recording list that scales
to many runs. Program headers retain their summary while collapsed.
Show one entry per physical recording. Only one recording may be expanded at a time;
opening another collapses the previous entry. Expanding exposes its graph and trimming
controls in place. Deletion and technical details may remain directly visible;
moving them into a secondary menu is not required.

Preserve the original Start/End slider functionality in the expanded recording:
draggable graph handles, linked numeric start/end fields in seconds, selected-range
shading, keyboard operation, bounds/non-crossing constraints and the existing chart
zoom/pan and selection/full-recording controls. The mockup's separate simplified range
inputs are illustrative, not a replacement for the working graph handles. Verify both
directions of synchronization between the graph handles and numeric fields after the
editor moves into the recording entry.

Saving a trim updates that recording's current selected bounds and statistics in place,
using the same recording identity. It must not create another recording or trim version.
This supersedes the historical4.5.4–4.5.7 version-creation behavior described above.
Library revisions still advance to protect stale edits; saves create no recording/version.
Revising a saved selection preserves its inclusion/exclusion; the explicit Add/Remove
actions manage participation. First review still saves and adds the cycle to its average.
Keep original captured samples available for adjusting the selection. Maintain atomic
average membership/statistics updates, stale-edit protection and accepted-plan evidence;
editing a library selection does not rewrite previously frozen planning evidence.

Consolidate existing trim duplicates into one recording per physical capture, retaining
the latest saved trim rather than preferring the currently included older trim. Latest
means trim-save time, not the shared capture timestamp. Preserve the original raw capture
and whether that physical capture contributes to the average; if included, use the retained
latest trim exactly once. Identify related entries by capture provenance, not matching
dates or notes. Previously frozen planning evidence remains unchanged.

The migration runs transactionally per mode before the recorder starts. Keep the original
capture ID where it survives, otherwise the first surviving copy; rank saved trims by
saved_at (insertion order only breaks ties/missing save times), never armed/started_at.
Retain one raw sample set/union, reject contradictory same-time raw readings and roll back
on failure. Historical IDs resolve through persisted aliases to the retained recording;
deleting that capture removes its samples, membership and aliases. Do not touch archived
planning decisions. Repeating startup is idempotent. There is no100-row truncation of the
recording library, so older records and included contributors stay accessible. Program
headers retain summaries while folded, and the single original graph/form is moved into
the chosen entry without recreating it during ordinary interacting polls. Existing handle
hit areas, shading, cursor, keyboard, bounds and zoom/pan remain in ProfileChart.

A contributor selection signature covers IDs, saved selection/statistics and save times.
Queued M2 runs detect in-place changes even when contributor IDs are unchanged and replan
with the updated profile. Already accepted plan evidence and an executing run's frozen
curve remain unchanged. No generic appliance/program CRUD or broader chart comparisons.

The user explicitly authorized this separate implementation handoff on 8 November 2026.
Completion criteria: compact
foldable program groups in both dashboard flows; exclusive in-place recording expansion;
unchanged graph-handle/numeric-field interaction; trim saves retain identity and do not
increase recording/version counts; existing duplicate captures consolidate to their latest
trim without lost raw measurements or duplicate average weight. Verify stale edits and
atomic persistence/membership changes, including after restart, using offline fixtures.
This follow-up is separate from the authorized M2 implementation and does not amend it.

The original ARCH-005 scheduling direction remains: earliest start/latest completion,
recommendation plus alternatives, manual appliance start/programming, and fixed
user-confirmed commitments. Before that milestone, resolve removal from background
learning, existing mixed history, unplanned runs, load variants/representative profiles,
peak permissions and Mazak timing/interruptibility/mode transitions. No such scheduling,
background subtraction, general appliance recognition or hardware control is added by
this milestone. Installation sensor identities, program status/energy entities and
appropriate threshold/timeout values are still unverified. No live HA/database access,
measurements, hardware operation, notifications or deployment occurred.

### Pending V4.5 direction — user-managed appliance library (V45-A001)

Agreed on 1 November 2026; not implemented or authorized for implementation. Replace
the fixed appliance/program catalogue with a user-managed library. Support additional
appliances and their programs without appliance-name-specific code. Operating behavior
determines planning support: the initial scheduling behavior is a manually started,
uninterrupted program cycle, using its reviewed power profile and an earliest-start /
latest-finish window. The user starts a manual appliance directly or sets its delayed
start; a confirmed manually arranged run becomes a fixed commitment, as in ARCH-005.
On 2 November the user selected a dedicated Bosch dishwasher integration through HA
as an additional pending direction. This supersedes the manual-only assumption for
that dishwasher; its agreed scheduling/commitment policy is recorded under V45-A002
below.

The agreed configuration model has three levels:
- Appliance: a user-defined name and an operating behavior chosen from predefined
  options. The specific behavior options and their required configuration are still
  to be agreed; manual delayed-start restrictions have not been selected.
- Program: a name and several recorded profiles, using the existing explicit
  membership/averaging contract. There is no separate variants model; materially
  different cycles can be separate programs.
- Planned run: the selected program plus inputs required by its operating behavior,
  such as readiness times. Directly controlled appliances may need fewer user inputs;
  their exact requirements and control support remain to be defined. This direction
  does not authorize implementing direct control.

Define these options and behavior-dependent requirements before designing the UI/UX.

Adding a library item does not establish remote control or scheduling support for every
kind of equipment. Recording profiles may serve other equipment before its operating
behavior is supported. Variable-duration/multi-mode Mazak work, thermal storage and
modulated/interruptible charging require their own explicit behavior; they must not be
treated as ordinary uninterrupted cycles merely because they appear in a library.

The existing appliances/programs and recordings must be preserved when introducing
the editable library. The user chose permanent recording deletion after confirmation,
including its stored samples; there is no recoverable archive. Deletion is separate
from removing a recording's contribution to an average, which retains the recording.
Deleting an included recording also removes its contribution from the program average.
Remaining editing fields, program/appliance removal and dependent-data handling remain to
be decided. The user identified missing saved-recording removal and program management
as current gaps.
This direction does not resolve the scheduling/background-accounting questions above.
See [DECISIONS.md](DECISIONS.md) and the V4.5 coordination record in
[WORK_STATE.md](WORK_STATE.md).

#### UI program creation and renaming — 8 November 2026 (V45-A001-P1; implemented4.6.2, offline verified)

The user wants to add programs from the UI for the washing machine and similar
appliances with manually maintained program lists. Bosch dishwasher programs remain
supplied by its known HA catalogue; do not expose manual program creation for Bosch.
Use the already agreed program model: a user-defined name with multiple reviewed
recordings, without a variants model or an invented power/duration estimate.

Authorized small delivery scope: an Add program action inside the expanded washing-
machine card, a name-only creation form, persistent program identity/name, immediate
availability in Record next cycle and the existing foldable program groups. New
programs initially have no recordings/profile. Preserve existing program identities,
recordings and averaging/trim behavior.

The user confirmed that this package includes renaming programs. Allow renaming both
existing and newly created washing-machine programs. Rename the display name while
retaining stable program identity, recording links, selected average members and raw
captures. The updated name appears consistently in selectors, program groups and
recording review; do not rewrite previously frozen planning evidence. Bosch's HA
catalogue remains outside these manual create/rename controls. Reject empty names and
ambiguous duplicate names within the same appliance; routine name-validation details
are implementation choices.

Completion criteria for V45-A001-P1: create and rename through both dashboard flows;
new programs are immediately available for recording; existing IDs/recordings/averages
survive migration and rename; names and new programs persist across reload/restart.
Verify stale-edit protection, invalid/duplicate names and that these metadata actions
do not send appliance commands. Preserve the original trim interaction and foldable
groups from4.5.8. This is separate from adding appliances, program removal/dependent-
data policy or washing-machine scheduling/control. On 8 November the user explicitly
authorized implementation and requested a start 1 hour and 11 minutes later. A one-time
task targeted the registered implementation chat at19:33:57 Europe/Brussels that day;
see WORK_STATE.md for its schedule identifier. Reconcile current main and release
ordering before selecting a release version; do not assume a4.5.x patch is appropriate
if a newer stream has already reached main.

P1 implementation contract: the effective washing-machine catalogue retains the four
legacy IDs and overlays a mode-isolated manual_programs.washing_machine map in the
existing profile settings. The first metadata edit persists the effective legacy names
alongside new opaque program_UUID identities. Existing recording/sample rows, average
membership, source signatures and archived planning evidence are not rewritten. There
is no provisional power/duration/profile for a new program. Bosch remains HA-supplied.

POST /api/profiles/program-create and program-rename require same-origin JSON and the
current library revision, and accept only washing_machine. Names use Unicode NFKC,
collapsed/trimmed whitespace,1–80 printable characters and case-folded duplicate checks
within this appliance (excluding the same ID when renaming). Persist settings atomically
before advancing in-memory state. Metadata actions do not send appliance commands.

Both dashboards share Add/Rename controls in the expanded washer card (inline from
4.6.5/P2 below, superseding P1's separate fold-outs). Creation selects the new identity
for Record next cycle; selectors, foldable groups and an open review heading update
without replacing its chart/trim draft. Opening a name editor snapshots the current
revision; edited drafts retain that conflict guard across ordinary catalogue polling.
Older in-flight profile polls cannot replace a newer metadata catalogue. Existing graph
handles, linked fields, exclusive inline review and same-ID trim saves are retained.
Program removal, appliance CRUD and washing-machine control/scheduling remain outside P1.
The one-time start fired8November and its automation was deleted after dispatch. Release
4.6.2 incorporates main4.6.1; the task's V4.5 label does not roll back newer releases.

#### Inline program actions — V45-A001-P2 (implemented in4.6.5; 9 November)

The user approved the selector-adjacent Add/Rename preview and confirmed that the
name field replaces the selector while editing. Place Add and Rename icons beside
the washing-machine recording program selector. Rename targets that selection and
prefills its current name. Add opens an empty name field. Only one inline editor
appears, with Save/Cancel icons; creation selects the new program automatically.
Cancel retains the original program/name and makes no metadata change. Replace the
two separate management fold-outs and their duplicate program selector with these
controls. Keep concise labels, accessible action names and usable touch targets.

Preserve P1's existing metadata APIs, validation, stable identities, recording/average
links and stale-edit handling. Retain name drafts on validation/conflict errors and
do not reset recording notes or an existing recording trim draft when saving names.
Bosch remains outside manual Add/Rename. The approved preview is
`program-selector-actions.html` in this chat's visualization directory.

Completion criteria: both dashboards support Add/selected-program Rename, Save and
Cancel in the approved location; the newly created program becomes selected; name
editing never arms a recording or sends an appliance command. Verify keyboard
Save/Cancel, narrow layouts, validation/conflict handling and preservation of current
recording/review state. This is a separate UI follow-up to implemented P1. On 9 November
the user explicitly authorized the implementation handoff: "yes, hand it over".
Release4.6.5 incorporates main4.6.4 before this UI follow-up. Both dashboards use the
shared selector/name row with44px labelled Add/Rename/Save/Cancel icon targets. Only
the active control is enabled: editing disables the hidden selector and Record next
cycle, and routes submission exclusively to P1's metadata endpoint. Enter saves and
Escape cancels; focus returns to the selector after success/cancel. Save errors keep
the typed name, original identity/revision, recording notes and open review/trim state.
Same-view successful profile edits advance compatible revision guards as in P1;
another view's edits remain conflicts. No preview example data enters the application.
Verified with deterministic local fixtures; installation behavior remains unverified.

#### Pending Appliances UI direction — agreed 2 November 2026

Keep most, potentially all, appliances on one shared Appliances page. Use two stages:
- On opening the page, show relatively large cards, one per appliance, with an icon
  and the most relevant information and controls for that appliance. Keep this view
  concise and avoid exposing all settings/history on the overview.
- Clicking an appliance card enlarges that original card in place to reveal its full
  information and controls on the same Appliances page. The user explicitly chose
  this instead of navigation to a new page or a popup dialog. Embedded controls must
  remain usable without unintentionally expanding/collapsing the card. At most one
  card may be expanded: expanding another collapses the previously expanded card.
  Exact expanded layout and collapse interaction remain open.

The user selected an on-card program selector for the Bosch dishwasher, using the
space that would otherwise display the program name. Default to Eco for a new run;
preserve an explicit program choice and reflect the actual queued/running program.
An ordinary refresh or reopening the page must not reset that choice to Eco. Other
card fields/actions and the detailed expanded layout remain under discussion.

The user approved the initial card/expansion design preview and selected three Bosch
finish-deadline choices on the card: Tomorrow 12:00 (noon), Tomorrow 18:00 and a custom
time icon opening a small date/time popup. These set the latest finish, not the start.
Tomorrow means the next installation-local calendar date at the selected wall time,
not a fixed elapsed-hours offset. Custom values remain visible after choosing them.
Selecting a deadline does not itself mark the dishwasher Ready. The small date/time
popup is distinct from appliance details, which still expand in the original card.
For custom selection, show a directly clickable calendar with dates selectable from
today through seven days ahead, beside a time-picker wheel. Use installation-local
calendar dates. Show only those dates in a compact rolling selection; do not display
a full month with other dates disabled, blank padding cells or month navigation.
The user clarified that the seven-day limit is intended to simplify the visible
calendar. The current time-wheel design may remain, although it differs from the
user's original mental image. Replace the separate date/time entry fields and nested
native picker flow shown in the earlier preview. Preserve the selected deadline on
the card. The user approved the corrected compact rolling-date picker preview on
2 November 2026, with the existing time wheel retained.
No default finish-deadline preset has been selected by the user.

The shared page/card layout accommodates the appliance's supported behavior,
including the dedicated Bosch integration. This is agreed UI direction, not an
implemented redesign or application-code authorization.

#### Appliance connectivity investigation — 1 November 2026 (V45-Q006)

User-reported equipment: Miele WSD 663 WCS TwinDos, whose app connectivity has not
worked for years; Bosch SMS6ZCW08E Serie 6, connected to its app/internet with fine
delayed-start options. Neither appliance's HA integration or commands were tested.
Research establishes potential integration paths, not installation control capability:

- Bosch's [model support page](https://www.bosch-home.co.uk/customer-service/SMS6ZCW08E/36)
  lists Home Connect remote monitoring/control and Remote Start. HA's official
  [Home Connect integration](https://www.home-assistant.io/integrations/home_connect/)
  uses the cloud API and supports program selection/start, relative start-delay options
  for dishwashers and remote-control/start availability sensors. Actual exposed options,
  authorization/door behavior and appliance revision remain to be checked.
- HA's official [Miele integration](https://www.home-assistant.io/integrations/miele/)
  uses the manufacturer API and requires the appliance connected to the Miele account/
  CloudService. Start, program and status support depends on model/API capabilities.
  The [WSD663 Belgian manual](https://media.miele.com/downloads/46/46/01_96106053F20B1EEDBCF8D9EBCEA74646.pdf)
  documents MobileStart/remote control, app or WPS pairing, network reset, and delayed
  start from 30 minutes to 24 hours: half-hour steps below 10 hours, hourly above.
  Its remote/SmartGrid windows can auto-start at the latest start time without an
  external signal; this needs explicit accounting if that mode is used.
- Miele's [network requirements](https://www.miele.com/de/com/systemvoraussetzungen-6743.htm)
  specify 2.4 GHz; its [WPA2 support guidance](https://www.miele.nl/support/customer-assistance/app-848/alle/apparaat_niet_verbonden-93659538699)
  identifies WPA3/mixed WPA2+WPA3 as a possible connection failure. No cause has been
  established for this installation. Determine the failure stage/error before changes.
- The unofficial [MieleRESTServer](https://github.com/akappner/MieleRESTServer)
  offers local provisioning/control and reports WSD663 basic information and remote
  start compatibility. It requires working local networking and preparation of the
  program on the machine; it does not remotely configure programs. This is a possible
  workaround, community-reported and unverified here, not an adopted dependency.

Potential EnergyManager use through HA still requires agreed requirements and an
authorized implementation. Public documentation research does not authorize live
HA access, pairing, appliance/network changes or hardware operation.

#### Bosch HA capability handoff — 2 November 2026 (pending V45-A002)

The user supplied the Bosch support chat's findings and selected a dedicated
dishwasher implementation direction. This is design discussion, not authorization
to write application code or operate the dishwasher. The generic library direction
has not been explicitly withdrawn. Recording reviewed program power profiles is
the next stated focus; exact recording/control scope remains to be agreed.

- Built-in Home Connect is connected through Bosch's cloud API. The user confirmed
  HA can turn on the dishwasher from off. Other controls/delayed start are assumed
  usable for design; actual program start, delayed execution and precision were
  not verified in the supplied handoff.
- Selected/active program controls expose Intensive 70 C, Auto 2, Eco 50 C,
  Pre-rinse, Night wash, Speed 60 C and Machine care. Eco 50 C was selected.
- `number.kitchen_dishwasher_start_in_relative` exposes 0–86,400 seconds, step 1.
  This is an entity setting range, not evidence of one-second execution precision.
- Exposed readings include remote-control/start permissions, door, operation state,
  finish time and progress. Reported operation options include ready, delayedstart,
  run, finished and error. At inspection permissions were on, door open, state ready;
  finish/progress were unavailable. Permissions alone do not establish loaded/ready
  status or the ability to start with an open door.
- Extra dry, Half load and Vario speed+ switches are exposed. The user uses Eco
  roughly 90% of the time, otherwise most likely Intensive, and almost never these
  modifiers. Keep modifiers available to enable, but do not adjust the planning
  profile or introduce modifier-dependent profiles for them in this scope. If desired
  later, the user will add profiles for specific program/modifier combinations.
  The agreed absence of a separate variants model still applies. Recording inclusion
  for unusual modified cycles and future combination mapping remain to be defined.
- HA's appliance power switch is not a consumption measurement. Planning will use
  reviewed measured power profiles; a dedicated power-measurement source is still
  required for recordings. The user confirms a Refoss measures the dishwasher among
  several kitchen appliances. Its dedicated dishwasher HA power entity still needs
  mapping; no entity ID or measurement cadence/quality has been supplied.

Agreed recording behavior for V45-A002: automatically capture dishwasher runs using
Bosch program/operation feedback and Refoss power measurements, including runs
started at the panel or through the Bosch app. Explicit per-cycle arming is not
required for this integration. Track actual program execution rather than treating
power-on or delayed-start waiting as the cycle. Retain review before contribution
to a program average and the existing coverage/completeness requirements; automatic
capture does not establish that an interrupted or partly observed cycle is usable.
Exact state-transition/restart handling remains an implementation detail to specify
within the agreed contract. This uses dedicated appliance feedback and does not
authorize the separately deferred general load-recognition work in ARCH-006.

Agreed scheduling handoff for V45-A002: the user loads the dishwasher, selects the
program and sets a latest end date/time, then confirms it ready for management.
From that handoff the manager may start immediately or choose a later start at its
discretion to meet the deadline. There is no additional user-entered earliest-start
restriction for this workflow; the handoff time is the earliest authorized start.
This specifies future application permission, not agent permission to operate the
installation. While waiting, the manager may revise the planned start without
further user confirmation, keeping the selected program and latest finish constraint.
Once started, the dishwasher runs uninterrupted; scheduling does not pause or move
the running cycle. This supersedes fixed-start commitments for this automatically
managed Bosch workflow only.

Opening the door while a managed run is waiting retains the queued run and blocks
starting. The user confirmed automatic resumption of planned operation when the door
closes and remote-start permission is available again, without another Ready action.
The selected program/deadline remain attached to the queued run and the user can
explicitly cancel it. This concerns a run waiting to start, not automatic resumption
of a physically interrupted running cycle.

For the unlikely case of a manual program change at the panel or in the Bosch app
while queued, the user accepted adopting the newly selected program and recalculating
the start against the existing finish deadline, without another Ready confirmation.
Do not restore the old program over the user's choice. Modifier controls retain the
agreed base-profile estimation policy.

For a program without a usable reviewed recording, the user selected Start now and
record as the initial workflow. Optimized scheduling becomes available once at least
one complete usable recording has been reviewed and included in that program's
profile. Do not require provisional manually entered duration/consumption estimates.
This also applies if a program loses its last usable profile or a manually selected
program has no usable profile; do not invent a curve or reuse a different program's
measurements. Automatic capture remains available for normal panel/app-started runs.

The user considers exact dishwasher timing generally noncritical, but wants actual
per-program duration learned from the recordings. Use a learned duration estimate
without an added scheduling safety margin; do not add a buffer or choose a longer
duration solely as uncertainty protection. Keep actual cycle timings as evidence and
improve estimates as usable recordings accumulate. The entered latest finish still
constrains planned estimated completion; this is not permission to knowingly plan late
for a cheaper start when an on-time plan is feasible. Actual completion remains an
estimate and may vary. The impossible-deadline fallback below remains applicable.

The user selected EnergyManager-held timing: retain the planned start in EnergyManager
and issue Start through HA at the chosen time. Do not program the dishwasher's native
delay as the managed-run timer. The user accepts waiting if the controller is unavailable
at the planned time; starting through a controller outage is not a requirement. On
recovery, retained work must be reconciled with actual appliance state before any start
command, under the same readiness and control permissions. Existing user/app-set delays
still need an explicit reconciliation policy.

For a deadline that cannot be met even with immediate start, show a UI warning when
the deadline is entered, giving the earliest expected finish and explaining that the
dishwasher will start as soon as possible. The user confirmed that leaving the deadline
unchanged and confirming Ready authorizes this fallback; there is no extra countdown
or confirmation. Do not silently treat the deadline as achievable. This fallback does
not establish permission to bypass unavailable
remote start, an open door, appliance faults or existing control/peak permissions.

#### Agreed Bosch delivery milestones — 2 November 2026

The user approved this split for V45-A002. M1 was explicitly authorized in the registered implementation chat on 2 November and is implemented in4.5.5, verified offline only. M2 was separately authorized on7 November2026; its implementation contract is below.

**V45-A002-M1 — appliance cards and profile collection.** Deliver the shared appliance
card overview/one-card expansion and Bosch program/status feedback, automatic Refoss
run recordings and review/permanent-deletion controls. The user also agreed to include
manually initiated program/modifier controls and Start now and record in M1. Preserve
existing washing-machine
recording, Mazak settings and stored profiles. The generic appliance/program management
direction V45-A001 is not withdrawn or automatically added in full to this milestone.

Completion criteria for M1:
- Both supported dashboards show the shared cards and in-place expansion. Existing
  programs, notes, sensor settings, recordings and average membership survive migration.
- Configure/map the Bosch program/status sources and dedicated Refoss power entity;
  represent absent or unavailable inputs explicitly. Preserve the reported HA program
  identities instead of assuming legacy Heavy and Intensive are interchangeable.
- Provide explicit manual program/modifier controls and Start now and record. Program
  selection uses HA's selected-program control and must not implicitly start a cycle;
  the active-program control must not be mistaken for a harmless selection. Eco is a
  new-run UI default, not an instruction to overwrite a device/user choice on load.
  Rendering, polling and recording alone must not send appliance commands. Explicit
  command handling respects application mode/authority, appliance state, closed-door
  and available remote-control/start permissions as relevant. A command response is
  not proof of a running cycle; use feedback and expose command failures accurately.
- Capture actual program runs automatically, including panel/app starts; distinguish
  waiting/off/finished/error and retain incomplete/interrupted evidence without treating
  it as a complete usable profile. Browser closure does not stop capture.
- Reviewed complete recordings retain working graph inspection/trim, duration/energy
  statistics and explicit average membership. Deletion after confirmation removes the
  selected recording's stored data and contribution without stale average references.
- Verify with deterministic fake/local HA state and power traces, persistence/restart
  cases and compact/expanded card interactions. No live installation verification is
  implied by offline results; follow the existing release/runbook checks when authorized.

M1 does not add a managed start timer, automatic program/modifier commands or joint
planning/background-forecast changes. Scheduling handoff/deadline controls belong to
M2; the complete approved UI preview is the target across both milestones, not evidence
that M1 includes working optimized scheduling. Actual entity IDs must be mapped during
configuration; do not invent them from the capability labels. The user starts the
registered implementation chat to authorize the task. Agent live HA access, appliance
operation and deployment still require their own authorization.

**M1 implementation contract (4.5.5; offline verified, live unverified).** The existing
Appliances component supplies both dashboards with three cards (Bosch dishwasher,
washing machine and Mazak). One original card expands in place; embedded controls do
not toggle it. No Ready/deadline/scheduled-start actions are provided in M1.

The Bosch mapping form stores explicit entity IDs immediately in the mode-isolated
profile SQLite settings, under the existing library revision guard. No installation
IDs are supplied by defaults. Map selected-program and active-program selects separately,
operation sensor and the dedicated dishwasher W/kW meter. Additional mappings cover
appliance power switch, remote-control/start binary sensors, door binary/sensor,
read-only native-delay number in seconds, finish/progress sensors and the three modifier
switches. Optional absent/unavailable feedback remains explicit. Available HA selected
program options and actual active program identities are persisted as distinct program
keys alongside the legacy catalogue. Heavy is not remapped to Intensive, and old curves,
notes, settings and average membership are unchanged. Eco is only an initial UI fallback
when an actual/explicit choice is absent. An unapplied UI choice is stored locally per mode/mapped selected-program entity and restored only while actual selection is unchanged; running feedback takes priority. Rendering and polling send no appliance writes.

A backend worker reads Bosch feedback and its dedicated meter together at the existing
nominal five-second cadence. Idle/delayed-start waiting does not start a capture. A
transition from ready/inactive/finished/delayedstart to run, observed within15seconds,
starts a candidate complete capture using the reported active program. A run first seen
already underway, a changed program during execution or a restart creates/retains
interrupted evidence. Missing operation feedback interrupts usability; missing/invalid
power is stored as a gap. Quiet measured phases do not trigger idle completion for Bosch.
Only finished feedback completes its automatic capture; error, pause, inactive or other
non-run transitions retain interrupted review evidence. The existing24hour cap still
applies. Restart finalizes an open recording as interrupted and never reconstructs the
missing cycle. Stopping a Bosch recording manually ends collection, not the appliance,
and marks it incomplete. Finishing/discarding/deleting collection cannot recapture that
same continuously observed run. Automatic captures retain modifier feedback at start;
the user reviews whether a run represents its base program. No modifier energy correction
or automatic average inclusion is added.

Manual actions perform fresh mapped reads, require configured mode and enabled application
hardware authority, and recheck its generation/mappings immediately before a single HA
write. Selection uses select.select_option on selected-program only. Start now and record
uses that service on active-program only after actual selected-program feedback matches,
power-on/idle state, a closed door, remote-control/start permissions, an available dedicated
meter, and confirmed zero native delay in seconds. Running, delayed, unavailable or unknown
operation states cannot start. M1 never clears/programs the native delay or powers on implicitly.
Power on is its own explicit switch.turn_on action from confirmed off with remote-control
permission. Modifier on/off actions are explicit and require powered-on idle state and
remote-control permission. Accepted HA requests remain pending until matching feedback;
a30second lack of confirmation and failed/unknown requests remain visible. There are no
automatic retries/replays, start timers or automatic program/modifier/power commands.

POST /api/profiles/bosch-configure and /api/profiles/bosch-command use the existing
same-origin JSON/ingress boundary. POST /api/profile-recordings/{id}/delete requires
confirmed=true and the current library revision. One SQLite transaction removes exactly
that row, its samples and its average membership/selected reference; failure leaves both
persisted and in-memory state unchanged. Other trim revisions have independent copied
samples and survive deletion, retaining their opaque capture provenance. Removing from
an average still retains evidence. In-flight reads cannot resurrect deleted samples;
concurrent average derivations are rejected if the library revision changes. Washing
machine/manual capture and Mazak settings retain their existing behavior. No planner,
background-demand accounting or physical installation validation is included.

V45-Q017 — fixed in4.5.6 (7 November2026; offline verification). A successful HA
read of active-program state unknown retains a valid bounded list of startable program
options, independently of the absent current program. State remains null: it is never
copied from selected-program or treated as execution feedback. Genuinely unavailable
entities, failed reads and malformed active-program capabilities have no usable options;
a missing requested option still blocks Start. Selected-program must be known and match
as before, with the same operation/power, door, remote permissions, zero native delay,
meter, configured-mode and hardware-generation guards. No automatic retry or live
installation operation is added. The reported4.5.5 failure was reproduced locally before
the fix; the user authorized this scoped M1 repair in V4.5 architecture. Source contract:
[HA Home Connect program select](https://github.com/home-assistant/core/blob/dev/homeassistant/components/home_connect/select.py)
maintains its options independently of current program value.

**V45-A002-M2 — managed scheduling.** Add the agreed Ready/finish-time workflow,
joint start optimization alongside EV/ESS and execution through HA at the selected
time. Include correct separation of dishwasher demand from background forecasts and
existing mixed history, representation of already-running/manual cycles, and the
agreed timing/replanning/intervention rules. Its authorized scope and completion criteria are recorded below. M2 depends on M1's capture/
profile contract and requires a usable reviewed profile per scheduled program.

For a dishwasher deadline that conflicts with the permitted quarter-hour peak, the
user wants to decide for the particular situation. Present a later finish within the
current allowance and an on-time option with its required peak increase, plus estimated
cost consequences where available. Allow changing the deadline or cancelling the run.
A standing preference for lateness or a higher peak has not been selected. Higher
proposed peaks continue through explicit approval. The user accepted showing the
alternatives on the appliance card, sending a notice through the configured phone
channel and keeping the run queued while the conflict remains unresolved. Resume
after the user chooses an alternative, or if the original request becomes feasible
within its deadline and existing permissions. Notification delivery itself does not
authorize a higher peak or a later finish.

For M2, use a measured constant for the default household background forecast.
Calculate it from representative household observations after subtracting matched
Refoss dishwasher draw. Refresh the estimate periodically and use one level across
each issued planning horizon. Add dishwasher program demand separately for scheduled
and observed runs. The existing time-of-day learner is a comparison candidate if
evaluation on separate measured data shows an improvement. The user accepted a rolling
seven-day averaging window. Refresh cadence, coverage requirements and transition from
mixed history still need final specification.
The forecasting change is pending. See [FORECASTING.md](FORECASTING.md) for the
current learner.

Use valid measured background readings in the agreed rolling seven-day window.
Refresh on the existing 30-minute forecast cycle is proposed. Older readings are
eligible where retained evidence establishes the dishwasher
contribution or an idle period. A full new week of collection is not required. Data
coverage and initial-estimate eligibility still need definition.

#### M2 implementation scope — authorized 7 November 2026

The user reviewed the work-package summary and explicitly authorized its handoff to
the registered V4.5 implementation chat on 7 November 2026. The following scope is
the authorized M2 contract. Subsequent energy-profile visualization discussion is a
separate follow-up and requires an explicit amendment to enter this implementation.

- Calculate and persist the measured constant background estimate over the agreed
  rolling seven days. Use the existing 30-minute forecast refresh as the initial
  engineering default. Reuse retained observations with adequate evidence of the
  dishwasher contribution, account for gaps and report insufficient coverage. Define
  and document coverage checks using the actual sampling contracts. A fresh week of
  measurements is unnecessary when usable historical evidence exists.
- Keep household/background and explicit dishwasher accounting consistent across
  historical estimation, forecast corrections, planning and actual execution. Preserve
  raw evidence and recorded forecast provenance. Missing dishwasher measurements or
  running-profile estimates must remain explicit rather than becoming zero demand.
- Add the reviewed program curve to joint EV/ESS planning with a movable start before
  execution and an uninterrupted cycle afterward. Preserve the curve's energy when
  mapping it to planning intervals. Use measured duration without added padding and
  the existing source, quarter-hour peak and approval contracts. Freeze profile and
  forecast evidence with each accepted plan and reconcile actual/manual runs.
- Deliver the approved Ready/deadline card controls, two tomorrow presets and compact
  rolling-date/time-wheel picker. Keep the selected program, account for manual
  changes and door reopening, and implement the agreed impossible-deadline warning
  and per-conflict approval/notification/queued-wait behavior.
- Persist readiness and queued work. Execute through fresh HA feedback and existing
  command guards at the planned start, with EnergyManager holding the timer. Reconcile
  actual operation on recovery before sending commands. Respect the existing native-
  delay guard when accepting management of a run with an appliance-set timer.
- Verify normal scheduled starts, replanning, manual starts, missing profiles/data,
  restart/ambiguous command outcomes, pending approvals and complete energy accounting
  with deterministic local/fake endpoints. Verify both dashboard flows and the existing
  release checks. Record live installation validation separately when authorized.

Completion requires an accepted joint plan and guarded execution for a reviewed Eco
profile, with that run counted once in load/energy projections, all agreed user choices
persisted and the critical offline regressions passing. Implementation must reconcile
the concurrently maintained EV requirements and release order before integration.

**M2 implementation contract (4.5.7; offline verified, live unverified).** The shared
Bosch card supplies persistent Ready/deadline/edit/cancel controls and per-run audited
conflict choices. No deadline is committed by default. The eight rolling local dates
and hour/minute wheels respect the installation timezone; nonexistent local times block
saving and repeated times require an occurrence. Door reopening retains readiness;
selected-program changes use the new reviewed profile against the same deadline.
Alternatives are counterfactuals, never authority. Unresolved requests remain queued
with retry/deduplicated notices through the configured phone path. An independently
valid standby-only EV/ESS plan may remain active while a queued request awaits a choice.

Joint binary start choices integrate the complete measured step curve over partial
planning intervals, with mean duration used only for estimated finish. Frozen plans
retain contributor/curve evidence. Selected-run quarter limits and24hour ESS support
cannot use another possible start as evidence. Source, loss and economic comparisons
remain independently audited. Outside the complete curve add retained measured standby
once; the curve replaces standby during its support. Observed running timing is fixed.
A first-seen-running cycle without a known start, missing profile or already overlong
run leaves remaining demand explicitly unknown and blocks new planning.

Execution requires the exact current admitted queued plan, fresh validated measurements/
forecast/appliance feedback, enabled authority and all existing idle/on, door, remote,
meter and zero-native-delay guards. Recheck generation/mappings immediately before the
single HA write. Persist starting intent before submission; ambiguous outcomes never
replay. Actual run/finished feedback is authoritative. Startup shared-plan recovery waits
for fresh appliance reconciliation and rejects incompatible run/profile contexts. There
are no automatic program/modifier/power-on commands or native timer programming.

The default measured-constant-7d-v1 background refreshes every30minutes. Store raw house
and separately matched house-minus-dishwasher evidence, including standby subtraction;
actual house/grid control retains total physical power. Older mixed samples qualify only
with retained same-entity dedicated readings bracketing them within15seconds. Deduplicate
equal retained traces; exclude ambiguous evidence. Join eligible five-minute samples at
most315seconds apart (300second persistence cadence plus15second read/scheduling tolerance).
Report supported duration, gaps, source and seven-day coverage; the one-hour/13-bin
bootstrap is not proof of representativeness. Meter changes invalidate mixed forecasts.
Bias corrections use matched background; missing readings are gaps rather than zero.
Unmapped installations use an explicitly unseparated household constant. The earlier
time-of-day learner remains comparison code, not the issued default.

V45-Q019 — M2 contract clarification (7 November 2026): use measured mean cycle
duration for the estimated finish/deadline check, without padding. The equal-weight
real-elapsed average curve still extends to the longest included recording; map its
complete tail for energy, source and peak accounting. Do not truncate at the mean
duration or stretch the curve to it. Estimated completion is not a guaranteed end or
an instruction to mark the appliance finished: observed Bosch state remains authoritative.

The implementation's initial coverage rule is an engineering eligibility threshold:
at least one covered hour and 13 distinct five-minute household observations within
the rolling seven days, using matched dedicated-meter observations or explicit retained
idle evidence. Count only actually supported intervals, never bridge gaps beyond the
five-minute sampling contract. Meter matching uses observations within 15 seconds;
available unchanged HA values remain valid under the existing reader contract. Missing
meter data alone is not idle/zero evidence. Document idle/standby accounting, covered
duration and gaps; meeting this minimum does not establish that a full week was observed
or that the estimate has been validated as representative of the installation.

## Confirmed installation and GUI requirements

- Use separate P1 import/export sensors:
  `sensor.p1_dongle_momentary_active_import` and
  `sensor.p1_dongle_momentary_active_export`.
- `sensor.p1_dongle_current_quarter_average_demand` reports kW using a fixed full-quarter
  denominator. The user confirmed it resets near zero and builds up. Convert it using
  0.25 h; do not expose a quarter-measurement-type choice.
- There is no dedicated uncontrolled-house sensor. Derive household demand from the
  mapped powers. Use go-e APIv2 Connect's existing phase-selector readback without an
  additional phase-count sensor or phase-information choice.
- Preserve the original forecast source, installed PV planes and applicable correction
  factors. Use [FORECASTING.md](FORECASTING.md) for their exact recovered values.
  Never invent replacement installation settings.
- Keep daily readiness with EV settings. Morning minima require charge by a deadline;
  they assume no driving. With these alone, the planned EV SoC stays level or rises.
  Explicit journeys withdraw estimated travel energy; fresh measurements inform live
  control and the next planning snapshot.
- Keep Overview and Planning inspired by the original first two dashboard pages:
  concise live summaries, actual/planned power and SoC, time navigation, grouped sessions,
  seven-day planning, goals/progress and inspectable reasons/approvals. ESS is blue;
  EV is green. Keep implementation details outside the main household flow.
- From4.4.7, Overview shows Goals · next24hours, including only deadlines strictly
  after now and at most24 elapsed hours ahead, in chronological order. An empty window
  states that no goals are due. The forecast cost/energy-assets card appears only on
  Planning. Planning retains all current goals together by deadline, including morning
  requirements interleaved with journeys. This supersedes4.4.5's removal of Overview goals.
  Trip summaries show driving energy (`distance_km * consumption_kwh_per_100km / 100`)
  in kWh separately from the departure target, which includes the arrival reserve.
  EV agenda/details use the same estimate. Only the earliest upcoming goal has a current
  charge/target bar, explicitly labelled with both kWh quantities and capped at100%.
  Hide that bar when EV energy/input health is unknown, stale or settling. Later/past
  goals retain forecast SoC/readiness without a current-charge bar. Display order and
  these estimates do not change scheduling priority, withdrawals or charging authority.
- Use typed settings and HA-style searchable entity/phone selectors. Highlight missing,
  placeholder, unavailable or incompatible required values immediately. Remove long
  explanatory entity subtitles and nonexistent house/phase sensor mappings.
- HA connects automatically through Supervisor. Keep connection-address options,
  notification webhooks and the Commissioning tab out of the normal GUI. Phone notices
  use the optional selected HA notify entity or mobile-app action.
- The master Overview hardware switch applies immediately and persists its requested
  state separately from installation JSON. Saving installation settings still requires
  restart. The control and migration boundaries below remain mandatory.

## Built-in installation forecasting

Configured mode uses the recovered Open-Meteo KNMI seamless source, HA zone.home location,
exact four-plane installation and original empirical front/rear corrections. The shed
retains its physical model without an empirical factor. AC/DC routing matches V3.
The original35-day median load predictor consumes persisted5min measured background
samples, with a recent3h median during learning. No prepared forecast endpoint is required.
See [FORECASTING.md](FORECASTING.md) for numerical parameters, source provenance and failure behavior.
Weather HTTP runs independently from fresh measurements and fast control; no missing
weather is replaced by zero, extrapolation or a demonstration forecast. A configured
startup has no demonstration journeys. Existing user goals are preserved.

## Inputs and requirements

Each immutable snapshot contains observed EV/ESS energy and source ledger, connection,
AC powers, separate DC PV, current-quarter imported energy, actual monthly peak, issued
forecast revision, policy, capabilities, goal revisions and explicit permissions. SHA256
covers canonical serialized inputs. SQLite retains every decision and event without
automatic deletion. Exported decision JSON can be replayed with `--fixture ... --solve`.

The configured application uses the confirmed P1/go-e installation. House demand is
reconstructed as `grid_import - grid_export + PV_AC + ESS_AC_output - EV`. ESS means
its AC bus boundary; DC solar is not counted twice. The P1 demand sensor builds from
zero and is converted from W/kW to quarter import kWh using a fixed0.25h denominator.
The go-e phase selector supplies forced-mode readback; no additional phase sensor is
required. Auto/unavailable is unknown and pauses EV while fresh ESS balancing continues.
The guarded EV protocol enforces stop-first phase changes with60s continuously
confirmed stop and6A restart; ordinary same-phase restarts retain30s settling.
Readback is not physical contactor telemetry. There is no added phase cooldown or
minimum charging block. Meter/controller clock alignment remains a commissioning check.

Settings exposes only these sensor mappings, with no source/type selectors or computed
house/phase-count inputs. Daily readiness is in the EV group. Older JSON is interpreted
with the same setup immediately; retired source choices are ignored. Missing/generated
P1 mappings receive the known defaults, while custom mappings and unrelated values are
preserved. The file is unchanged until explicit save creates a backup and removes the
retired choices. Starter templates omit the unused house and phase-count mappings.

The horizon is168 elapsed hours in UTC, with local recurring deadlines and billing
months. Five-minute boundaries are split at goals, departures, returns, publication hold
and an initial15-second phase-preparation window. Partial intervals never exceed300s.
Daily readiness is50% at07:00 local, configurable, suppressed during known away periods.
It is not a persistent floor. A trip targets `min(capacity,(km+reserve_km)*kWh_per_km)`
and withdraws only the journey energy at departure. The configurable arrival reserve
starts at 30 km; it is desired remaining energy, not an extra withdrawal. Manual SoC goals withdraw nothing.
Overlapping goals constrain the same battery trajectory. Unknown return remains away;
external or physically unachievable travel leaves dependent EV state unknown until a
measured reconnection. No external charging is fabricated. Priority then deadline order
locks best-effort outcomes only after proven hard infeasibility. Timeout is distinct.

## Frontend units and journey dates

### Subscribed EV calendars (ARCH-003,4.3.0)

Settings accepts up to20 uniquely identified, labelled public HTTPS/webcal iCalendar
links. Saving keeps the existing backup/conflict checks and requires configured-mode
restart to apply. Subscriptions fetch at startup, every four hours and on explicit EV
page Sync. Network reads and calendar parsing run separately from planning/control;
downloads are limited to2MB/20seconds, three redirects,5,000 source events and1,000
upcoming occurrences per feed. Redirect targets and resolved addresses must stay public
HTTPS; no HA credentials are sent. Subscription URLs are not exposed in state/events.

Expand timed events from four hours ago through90days ahead, including recurrence,
exceptions, cancellations, UTC/TZID and installation-local floating times. Skip all-day
items with a visible count because they have no departure time. Repetitions more frequent
than daily are unsupported and fail the refresh. Invalid feeds retain their last-good
snapshot and expose a warning; valid empty feeds remove their managed journeys.
The supplied referee feed was checked read-only; personal events/URL are not fixtures.

Every imported occurrence is a managed explicit trip with **provisional50km total**,
departure at calendar start and return four elapsed hours later, ignoring event duration
for this first release. The user confirmed these placeholders. Label/location and
placeholder provenance appear in EV agenda/details. Existing consumption/reserve,
availability, withdrawal, peak approval and joint-planning rules apply. Stable source+
UID/recurrence identity prevents duplication; changed journey data increments its goal
revision and clears permissions. Exact UID/start/location duplicates across feeds are
planned once. Manual goals remain separate. Edit/remove imported events at the source
or remove the subscription; normal goal APIs cannot overwrite managed journeys.

Persist successful snapshots for restart/outage continuity, retain failed sources'
last-good items and display last sync/error/staleness (after eight hours). Removed or
changed-URL sources cannot resurrect old cached journeys. Demo mode never fetches
configured calendars. The EV schedule still displays168hours; longer imported events
remain available for subsequent planning windows. No automatic driving history is learned.

### EV trip calendar editing (ARCH-022; V4.7 implementation)

Confirmed13November2026: enabling the new trip system supersedes the old per-feed
routing checkbox. All configured referee feeds generate calculated outward/return
drives, including feeds with routing unchecked. The checkbox applies only to the legacy
system. Ordinary selected Google context calendars remain strictly read-only.

V4.7 implementation status (13 November 2026): the scoped local-drive, direct
Google synchronization, recurrence/referee and own-calendar package is implemented
for4.7.0 with local verification complete; remote CI/publication is recorded separately. The later
12 November assignment supersedes chronological design-only/unassigned wording below.
No installation account, billing, proxy or hardware verification is claimed.


Confirmed 10 November 2026: improve creation, deletion and adjustment of EV trips
through a dedicated EV trips calendar. Allow edits in both Google Calendar and
EnergyManager with bidirectional synchronization. Explore only calendars visible in
Google Calendar; provider compatibility and write permissions remain unestablished.
Each event represents one actual drive, with outward and return as separate events.
Event start/end represent departure and expected arrival. EnergyManager automatically
creates outward and return drive events from referee appointments, calculating both
ends from routing. Keep the existing arrival target of 60 minutes before match start;
the pending return default is departure 2.5 elapsed hours after match start, superseding
the shipped two-hour default only when this scope is implemented. The user can move,
shorten or lengthen either generated drive event. If the source match changes time
or location, regenerate its drives even if manually adjusted and inform the user that
this happened. If the match disappears, ask whether to remove its drives; retain them
and their planning requirements unless the user confirms removal. Routine route-only
refreshes preserve manually overridden departure and arrival times. Notify the user
when calculated drive duration exceeds the manually allotted event duration by more
than 10 minutes; exactly 10 minutes does not trigger this warning. The warning does
not automatically change the event times. Deliver manual-duration warnings and
match-change notices through the existing EnergyManager phone notification destination
and an in-app notice. Send the duration warning once per trip and keep it visible
in-app while applicable; editing the trip again allows a new warning if the threshold
is exceeded. Routine refreshes do not repeatedly notify for that same edit. Repetition
of match-change notices and pending-confirmation presentation remain open.
Manually created drives support any user-selected origin and destination, including
drives between two places away from home; do not assume every leg starts or ends at
home. Suggest the previous drive's destination as origin, falling back to home;
the user can override this suggestion.

Confirmed 11 November: normal trip creation takes place in EnergyManager's HA
interface, with place search for both endpoints rather than requiring full typed
addresses. Google Calendar also supports adjustment and deletion. Direct creation
there remains an advanced option requiring the complete event syntax. Use the built-in
event Location as destination and a readable From: line in the event description for
the origin. HA writes that line automatically from the selected origin; direct creation
in Google Calendar requires the user to supply it. Exact parsing/serialization details
remain to be specified. Moving a drive manually changes only that drive. Leave other drives
untouched even if this creates overlaps or an inconsistent location sequence; the
user accepts responsibility for that manual adjustment. Changing a drive's destination
in Google Calendar also preserves its event times. Recalculate distance and required
energy for the new destination and apply the existing more-than-10-minute duration
warning rule; do not automatically resize or move the event.

Confirmed 12 November invalid endpoints: if a Google Calendar event has a missing or
unrecognizable origin/destination, mark it as needing correction without inventing a
route. For an existing trip, retain its last valid planning data until corrected.
A new event without valid endpoints has no invented planning route or energy estimate.
Send one notification to the existing phone destination per invalid edit, alongside
the in-app correction status; repeated synchronization of that edit must not resend it.

Deleting an automatically generated referee drive keeps it deleted while its match
remains in the source calendar; ordinary synchronization must not recreate it. Provide
an always-available Regenerate action per match, including when its drives have been
deleted. Explicit regeneration restores missing drives and regenerates/updates that
match's trips. A later source-match time or location change automatically regenerates
both drives, including deliberately deleted ones, and notifies the user under the
match-change policy. Deletion suppression applies only while that source match is
unchanged; it does not prevent this automatic regeneration.

Confirmed 11 November conflict policy: resolve competing HA/Google Calendar edits
automatically, without asking the user to select a version. Prefer a manual edit over
an automatic system adjustment when distinguishable; when both edits are manual,
the most recent wins. The explicit source-match time/location change policy remains
an exception: regenerate both drives and notify, even after manual edits or deletion.
Technical detection, ordering and fallback details remain to be specified.

Confirmed 11 November recurrence: support creating recurring drives in the HA
interface. For edits and deletion offer This drive and This and following drives;
leave past occurrences unchanged. This refines the earlier entire-series deletion
request: no separate action to delete past drives is needed. Initial recurrence
supports every N weeks on selected weekdays, with an optional end date.

Confirmed 11 November HA trip timing: offer Depart at (calculate arrival), Arrive by
(calculate departure), and fixed start and end times supplied by the user. Fixed times
remain user-controlled and use the agreed duration-warning policy. Manually moving
or resizing a drive in Google Calendar switches that occurrence to fixed times;
the user can restore Depart at or Arrive by in HA.

Confirmed 12 November event titles: default to Drive to [city], with destination
city filled automatically. For distance-only drives without a destination, use
Drive · [distance] km. An optional custom-title field was proposed but not confirmed.

Confirmed 12 November distance entry: the HA trip form supports an optional distance
in km, both to override automatic route distance and to describe a drive without a
location or a round trip whose origin/destination are identical. An entered nonzero
distance must not collapse to zero merely because endpoints coincide. Without locations,
assume departure from home and return home; entered start/end define the away period.
Distance-only drives require both start and end times; there is no route from which to
calculate the missing time.
This explicit distance-only mode is valid, unlike a malformed routed event with missing
endpoints. Do not invent a route duration or a calculated-duration warning where no
route is known. The Google Calendar representation of distance-only mode and overrides
must be defined alongside From: serialization. A manually entered distance stays
fixed during ordinary automatic route refreshes until the user explicitly chooses
Use calculated distance. This does not change the agreed source-match regeneration
exception for referee drives.

Confirmed 11 November referee endpoints: generated referee drives always default
to home -> match and match -> home. Do not infer chaining or merge trips based on
other scheduled destinations. This is separate from the origin suggestion for manually
created drives. The user combines trips manually by changing endpoints or deleting
and creating/replacing drives.

Confirmed 11 November synchronization outage behavior: if Google Calendar is
temporarily unavailable, continue planning from the last synchronized trips and allow
local HA edits. Show a visible synchronization status with pending changes, then
synchronize after connectivity returns under the agreed conflict policies. A failed
calendar read is not evidence that trips or source matches were deleted.

Confirmed 11 November calendar setup: the user creates the dedicated EV trips
calendar in Google Calendar and selects it in EnergyManager. EnergyManager does not
need to create that calendar during setup.

Confirmed 11 November reverse-drive action: offer Add reverse drive, creating a
separate event with origin and destination swapped. Initially place it immediately
after the original drive, with an option to place it immediately before instead.
Initially copy the original drive's event duration; a separate reverse-route duration
calculation is not required to place the event. The user can then move it or edit its
times; no ongoing timing link is specified. For a recurring drive, also offer creation
of a recurring reverse series using the same recurrence schedule, rather than only a
single reverse occurrence. After creation, outward and reverse drives/series are
independent: editing or deleting one does not change the other. The source-match
regeneration rules for automatically generated referee trips remain separate.

Confirmed 11 November home identity: use the existing HA Home location as the
home reference for trip endpoints, with a Home shortcut in the trip editor.

Confirmed 11 November planned availability: after a drive ends away from home,
assume the car remains away and unavailable for home charging until a later drive
returns it home. Actual observed plug-in at the configured home charger overrides
that inferred absence; a missing planned return must not prevent home charging when
the car is actually plugged in. Existing measurement, charger, permission and control
safety gates still apply; this does not authorize hardware actions during development.

Confirmed 11 November publication horizon: create calendar drives for all known
referee matches, independently of the seven-day charging-planning horizon. Do not
impose the proposed 90-day calendar publication cap. For distant matches, publish
provisional departure/arrival times using estimated travel duration. Restrict ongoing
traffic-based route refreshes to the next seven days; do not repeatedly update distant
events with traffic estimates. No provisional-travel-time note is needed in the
calendar event. Refine automatic times within that window while
preserving manual timing overrides under the agreed rules. The initial distant-trip
estimate method and bounded handling of unending source recurrence remain technical
questions; all known matches does not specify infinite recurrence expansion.

Confirmed 11 November normal-operation notifications: ordinary automatic traffic
time updates and successful routine synchronization are silent. Do not notify merely
because normal system operation occurred. Retain the explicitly agreed source-match
change notices and duration warnings. Temporary calendar connection outages appear
in sync status without a phone notification. Send a phone notification when user action
is needed, such as reauthorizing calendar access.

Confirmed 12 November migration scope: do not implement copying existing manual
trips into the dedicated Google calendar for this initial integration. The user reports
no manual trips at present, not a guarantee that none will exist at connection time.
This does not authorize deleting or overwriting any existing manual trips.

Confirmed 12 November referee planning ownership: when the new generated calendar
drives are enabled, they replace the current referee-import trip entries in charging
planning. The referee calendar remains the source for generation, not an additional
set of energy withdrawals/away periods. Count each journey once; do not plan both
the legacy imported round trip and the new drive events for the same match.

Use EnergyManager's own FullCalendar Standard view as confirmed below. The reviewed
combined calendar/detail editor is a reasonable starting layout; not every illustrative
control is a product requirement. Remaining technical integration contracts are listed
in the consolidated scope below. Release and implementation are unassigned;
no application changes, provider access or external calendar writes are authorized.

Confirmed 12 November storage ownership: EnergyManager's local database is the
primary trip store, not merely an outage cache. Google Calendar is a synchronized
visualization and editing frontend: changes, deletions and supported direct creations
flow both ways under the agreed validation/conflict policies. Primary local storage
does not mean silently overwriting manual Google edits. Planning and local trip
management remain independent of Google connectivity. Retain local trip records for
possible future statistics; statistics functionality and a historical retention/deletion
policy are not authorized or settled by this choice. Disconnecting synchronization
must not delete local trips. Leave already published Google events untouched on
disconnection. Keep disconnect handling simple; the user expects reliable operation
and wants an alert so a lost connection does not go unnoticed. Show disconnection in
the existing in-app sync status/alert; retain the agreed phone policy for user-action
failures rather than notifying for every transient outage. An intentional disconnect
is not an unexpected failure. Calendar switching remains an unresolved setup detail.

12 November UI clarification supersedes the form-first framing: the primary workspace
must show ordinary non-car calendar appointments together with drives, allowing drives
to be positioned around appointments by dragging and resizing start/end. Keep the form
for editing trip details; selecting times in a separate form is not a sufficient primary
workflow. No automatic Drive there/Drive home appointment action was confirmed.
The earlier embed-first/fallback discussion is superseded by the final own-view choice
below. Ordinary-calendar visibility is required and those appointments are read-only;
this is architecture scope, not application implementation authorization.

Targeted public-documentation check: Google's embed help and official embedded-calendar
redesign announcement describe viewing/navigation/sharing, but establish no documented
inline event drag/resize editing interface. This is insufficient to promise that feature;
absence of documentation is not a tested proof that every authenticated embed forbids it.
No private Google session or live calendar was accessed. A custom HA calendar using an
existing library is a feasible fallback: FullCalendar documents dragging, resizing and
touch support, with Standard under MIT. Its public-Google feed plugin is not a private
calendar synchronization solution; use authenticated backend reads and local-trip writes
under the existing direct API design. The user subsequently selected FullCalendar
Standard; the embed findings are historical feasibility evidence.
References: [Google embed update](https://workspaceupdates.googleblog.com/2024/09/update-look-and-feel-embedded-google-calendars.html),
[drag/resize](https://fullcalendar.io/docs/event-dragging-resizing),
[licensing](https://fullcalendar.io/license),
[public Google feed scope](https://fullcalendar.io/docs/google-calendar).

Confirmed default views: week on desktop and day on phones, with a view switcher.

Confirmed 12 November calendar creation gesture: dragging/selecting an empty time
range opens a new-drive detail editor with that range as fixed start/end times. The
user supplies locations or distance before saving; selection alone does not save a
trip. The combined calendar/detail-editor preview was accepted as a reasonable
starting point, not approval of every illustrative control or implementation.

Confirmed 12 November final view choice: build EnergyManager's own calendar view,
replacing the earlier preference for a Google iframe. Let the user select which Google
calendars appear; ordinary appointments are read-only context, while EV drives can be
dragged/resized and opened in EnergyManager's detail form. Keep direct bidirectional
Google synchronization and primary local trip storage. A cross-origin Google iframe
cannot be modified by HA to replace its internal dialogs; no supported Google embed
click/editor override was found. FullCalendar Standard is a candidate rendering and
interaction library selected by the user as the basis for the next mockup and planned
view. Use Standard features; no Premium dependency or purchase is agreed. Exact version
and packaging remain implementation details. This remains design authorization
only; no application implementation has been authorized.

Confirmed integration choice: EnergyManager uses its own direct Google Calendar API
connection with user authorization during setup. Keep normal trip controls in HA;
do not rely on HA's Google calendar entity API for full synchronization. This design
choice does not authorize implementation or live account access.

Confirmed synchronization transport: Google Calendar push notifications are primary,
with periodic incremental synchronization to reconcile missed notifications. Receive
notices at a dedicated public HTTPS webhook through the user's existing domains/DNS
and reverse proxy; exact domain, routing and receiver placement remain to be designed.
Automatically renew expiring notification channels. A notice triggers fetching changes;
it does not itself carry event contents. Fallback cadence remains an engineering detail.
The user reports domains, DNS and a reverse proxy available, not a verified working
webhook. No proxy modification or public endpoint deployment has been authorized here.

#### Consolidated implementation scope and completion criteria — 12 November 2026

Architecture preparation only. Release, implementation chat and application work remain
unassigned/unauthorized. The requirements above are the maintained behavior contract;
the following groups them into reviewable work, not separately authorized phases.

1. Connection and synchronization: direct OAuth connection and selection of the user's
   dedicated writable calendar; durable local trip state and queued edits; push receiver,
   channel renewal and periodic incremental reconciliation; conflict resolution under
   the confirmed manual/automatic/source-match precedence. Restart, duplicate notices,
   missed notices and interrupted writes must not duplicate or resurrect drives.
2. HA trip controls and calendar representation: searchable arbitrary endpoints with Home
   and origin suggestions; departure/arrival/fixed modes; Location destination and From:
   origin; independent reverse drives; weekly recurrence and occurrence/future actions.
   Google edits/deletes update the same trip identity. Preserve unrelated description
   content when maintaining the origin line. Use our own FullCalendar Standard view,
   with selectable read-only appointment calendars and editable EV drives. Week is the
   desktop default and day the phone default, with a switcher. Empty-range selection
   opens an unsaved fixed-time drive in our editor. HA manual drag/resize, like Google
   time edits, preserves the new times as fixed. Support optional km overrides and
   distance-only home round trips with explicit start/end. No Google iframe or extra
   Open in Calendar button is required.
3. Referee generation: two home/match legs per known match; existing 60-minute early
   arrival and new 2.5-hour return default; initial estimates beyond seven days and only
   near-term traffic refresh; per-match Regenerate; source changes override edits and
   deletion suppression, while disappearance requires confirmed removal. Replace the
   legacy planning representation rather than counting both.
4. Planning and feedback: distance/energy per actual drive; away-state continuity until
   planned home return, overridden by observed home plug-in under existing control gates;
   fixed manual timing; invalid endpoint last-good behavior; pending sync and correction
   status; agreed phone/in-app notices and persisted deduplication. Normal operation silent.

Completion evidence required for the eventual authorized implementation:

- Deterministic fake/local calendar, routing, Places and HA fixtures demonstrate creation,
  edits/deletion in both directions, manual conflict precedence, retry/restart idempotence,
  Google-time edits switching to fixed timing, and destination edits retaining times.
- Recurrence exceptions/future splits preserve past occurrences and stable identities;
  reversed series remain independent. Calendar wall times handle installation timezone
  and DST consistently with existing trip-time contracts.
- Match changes regenerate both legs including deleted ones; ordinary refresh does not;
  match disappearance retains drives until confirmed. No duplicate planning withdrawals
  or away periods; existing unrelated/manual requirements survive activation.
- More-than-10-minute warnings, invalid edits and source-change notices follow the agreed
  channels/deduplication; test restart and repeated delivery. No normal-operation alerts.
- Outage/recovery, expired authorization, invalid sync tokens and failed/partial writes
  retain local evidence and pending edits; missing data is not deletion. Webhook notices
  are validated and trigger reconciliation, never direct planning/hardware commands.
- Desktop/mobile calendar and detail form are inspected with synthetic data: calendar
  selection, read-only appointments, drive drag/resize at both ends, fixed-time changes,
  unsaved range selection, explicit save/cancel and field validation. Calendar edits must
  preserve unrelated form drafts and reject stale responses. Detail-editor timing controls
  remain a keyboard alternative to gestures. No private embed test is needed for this design.
- Explicit distance-only drives are valid without locations and require start/end plus
  distance; same-endpoint drives do not collapse nonzero km. Manual km persist until
  Use calculated distance. Missing/invalid endpoints in routed mode retain last-good
  planning data and trigger one correction notice per invalid edit. Round-trip versus
  one-way energy is counted once, using existing consumption/reserve rules.
- Existing meaningful planning/control regressions pass; no new optimizer objective,
  charger recovery policy or live installation operations are included in ARCH-022.

Remaining contracts before coding (engineering details unless behavior changes): durable
trip/source/occurrence identities and deletion markers; origin serialization, escaping and
ambiguous place handling; manual-edit provenance/version ordering and conflict fallback;
recurrence split behavior; endpoint receiver placement, OAuth callback/secrets, webhook
validation, retries and reconciliation cadence; initial distant-route estimation and
bounded treatment of unending source recurrence. Do not invent installation facts.

Remaining user review: behavior tradeoffs genuinely exposed by unresolved contracts;
release assignment and explicit implementation authorization. The combined calendar/
detail-editor concept has been reviewed; no further general UI approval is prerequisite.
Local trips survive disconnection and previously published Google events remain
untouched. Calendar switching remains open; do not silently delete, duplicate or
republish events when switching calendars.
No migration of existing manual trips, inferred trip merging, new paid/live testing,
reverse-proxy deployment or hardware operation is included by this preparation.

#### V4.7 implementation assignment — 12 November 2026

Following the readiness review, the user assigned ARCH-022 to V4.7 and requested a
new implementation chat using GPT-6.1-sol/light (low). This supersedes earlier
unassigned/unauthorized checkpoint wording for the scoped offline implementation.
Implementation identity and progress are maintained in WORK_STATE.md. Live accounts,
paid requests, proxy deployment, HA/database/hardware access remain separately gated.

#### Implementation readiness review — 12 November 2026

Outcome: agreed product behavior is ready for a scoped implementation handoff, but
coding/release assignment and installation access are not authorized by this review.
Reconciled obsolete embed wording and updated completion criteria for the own-calendar
view, distance-only trips, manual km and calendar-created fixed times. The mockup is
interaction evidence reviewed by the user, not a fully tested application or a complete
implementation of recurrence, sync, routing, notifications or persistence.

Technical design must precede the corresponding code: document event schema/round-trip
serialization for origin, explicit distance-only mode, manual km and timing provenance;
local/Google/source occurrence mappings and deletion markers; conflict ordering;
recurrence splitting; source snapshot completeness; per-leg planning/availability and
last-good projection. Stable Google IDs and idempotent writes must prevent loss or
unwanted recreation across restart/retry, not be inferred from titles or matching times.
Calendar background reads must never create EV requirements from ordinary appointments.

All-known finite matches are published without a 90-day cap. Unending recurrences need
a bounded representation/expansion strategy, not an invented finite end date or infinite
paid lookups. If library/provider constraints force a user-visible limit, return that
specific tradeoff to the user. Similarly, resolve a genuine policy conflict rather than
silently weaken manual-edit, last-good, source-deletion or planning safety contracts.

Installation-only prerequisites: exact OAuth client/callback, writable calendar/account,
Places enablement and billing readiness, webhook domain/certificate/proxy destination.
These facts are unknown, not blockers to fake/local implementation. Actual Google writes,
paid requests, HA/database access, proxy deployment and hardware remain separately gated.
Calendar switching is not a requirement to add migration/remote cleanup; preserve trips
and defer any behavior expansion. No statistics feature or destructive archive cleanup.

Suggested engineering sequence within a later authorized package: durable model/schema
and fake provider adapter; single-drive/recurrence planning; bidirectional sync and
referee lifecycle; HA calendar/editor and feedback; combined offline regression and
packaging. This ordering does not create release milestones or authorize partial release.
No application tests were run for this documentation review; Git whitespace checks only.

#### Public-documentation feasibility review — 11 November 2026

Research only; no application changes, account access, paid requests or live testing.
Findings are capability evidence and recommendations, not new confirmed requirements.

- Google Calendar API supports event creation and recurring series, incremental sync,
  and conditional writes using etags. These provide the building blocks for two-way
  synchronization and conflict detection, not an automatic implementation of our policy.
  Use OAuth consent/offline access; the existing Routes API key does not authorize
  calendar access. A selectable writable calendar needs writer/owner access; visibility
  in Google Calendar alone does not imply permission to modify it.
- Google push requires an HTTPS receiver and renewable notification channels. The user
  selected push with periodic reconciliation using their reverse proxy; endpoint reachability
  and configuration remain unverified.
- Follow-up source review of HA release 2026.11.1: the calendar platform exposes
  REST event reads and WebSocket create/delete/update commands, gated by entity features.
  Google's entity advertises and implements create/delete, but not update. Its mapped
  events include iCalendar UID and recurring-instance ID; they omit Google etag,
  updated timestamp and extended properties. Creation returns success without the
  created event identity. Therefore the existing exposed integration is insufficient
  for the agreed full synchronization/conflict requirements. Recommend direct Calendar
  API access rather than delete/recreate emulation or reading HA's private token store.
  The user subsequently confirmed direct Calendar API access. The installed HA
  version has not been inspected.
  Evidence: [Google entity,2026.11.1](https://github.com/home-assistant/core/blob/2026.11.1/homeassistant/components/google/calendar.py),
  [calendar API,2026.11.1](https://github.com/home-assistant/core/blob/2026.11.1/homeassistant/components/calendar/__init__.py),
  [event model,2026.11.1](https://github.com/home-assistant/core/blob/2026.11.1/homeassistant/components/calendar/entity.py).
- Places Autocomplete (New) supports partial place names/addresses and selected place
  IDs, so both endpoint search fields are feasible without full address typing.
  It requires Places API enablement, appropriate credentials, billing and attribution;
  existing Routes configuration alone does not establish readiness. Session tokens and
  minimal detail fields can bound usage. No exact usage cost has been established.
- Google documents an embeddable calendar with visibility restricted to people it is
  shared with; making it public is not inherently required. HA supports iframe/webpage
  embedding. This does not establish reliable Google sign-in in HA Companion webviews
  or blocked-cookie contexts, nor supported inline drag/edit in the standard embed.
  Google's recommended embed dimensions are at least 500 by 500, another phone-layout
  concern. Private browser/mobile behavior and editing remain unverified.
- Historical embed follow-up is superseded by the 12 November own-calendar choice.
  Google iframe testing is no longer an implementation completion criterion. The user
  still does not want a separate Open in Calendar button.

Official references: [Calendar sync](https://developers.google.com/workspace/calendar/api/guides/sync),
[conditional writes](https://developers.google.com/workspace/calendar/api/guides/version-resources),
[recurrence](https://developers.google.com/workspace/calendar/api/guides/recurringevents),
[calendar selection/access](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list),
[OAuth](https://developers.google.com/identity/protocols/oauth2/web-server),
[push](https://developers.google.com/workspace/calendar/api/guides/push),
[HA Google Calendar](https://www.home-assistant.io/integrations/google/),
[Places search](https://developers.google.com/maps/documentation/places/web-service/place-autocomplete),
[Places billing](https://developers.google.com/maps/documentation/places/web-service/usage-and-billing),
[Google embed](https://support.google.com/calendar/answer/41207?hl=en),
[HA webpage dashboard](https://www.home-assistant.io/dashboards/dashboards/).

This pending direction does not replace the shipped import/routing contracts.

#### V4.7 engineering contracts — implementation in progress, 12 November 2026

HA-created trips use random UUID hex identities; direct Google creations use a stable calendar/provider hash; Google event IDs use that identity with
an `em` prefix (Google base32hex-compatible). Provider IDs are never derived from
mutable titles/times. Tombstones retain identities and source revision suppression.
Every local mutation and its pending publication are committed in one SQLite state
transaction. Acknowledgement removes a pending mutation only if its revision still
matches; late responses cannot acknowledge a newer local edit.

Event wire format v1 uses Location as destination and exactly one readable `From: `
line, with its value encoded as a JSON string (Unicode, quotes and newlines round-trip).
Other description lines are retained verbatim. Private extended properties use an
`em_` prefix: schema=1, trip=identity, mode=routed|distance_only,
km=decimal override (absent means calculated), timing=depart|arrive|fixed,
revision=local integer. Distance-only has no route endpoints, requires finite positive
km and explicit start/end, and projects one home-to-home absence. Routed events must
have both endpoints; malformed edits retain their last-good planning projection.
Google manual time changes become fixed, regardless of stale timing metadata.

Conflict order: source time/location regeneration wins, otherwise manual beats
automatic, otherwise later UTC edit timestamp wins. Equal timestamps use Google
before HA as deterministic tie-break; unchanged provider etags are ignored. A pending
local manual edit cannot be lost to an older provider echo. Provider updates use etag
preconditions; on conflict fetch and resolve before retry. Stable IDs make interrupted
inserts discoverable rather than creating duplicates. Explicit disconnect keeps local
records and queue, performs no remote deletion. Calendar switching with existing
binding is rejected pending a separately agreed switching policy.

Weekly recurrence stores a master rule and stable original wall-date occurrence keys
in installation timezone, plus occurrence exceptions/tombstones. This-and-following
splits at the selected original occurrence, retaining prior identities/history. Reverse
series has a new identity and no mutable relationship. Expand only requested view or
planning intervals; finite referee appointments outside those intervals remain known
and publishable. Source refresh records completeness: failure/partial reads never imply
absence. Unbounded source rules retain masters and expand rolling view/planning windows.

Google push only schedules reconciliation after channel ID, resource ID and random
channel-token validation. Reconcile at least every five minutes, renew channels before
expiry, and replace invalid sync tokens with a complete read before inferring deletion.
OAuth secrets/tokens stay server-side in local storage and are excluded from exports;
setup URLs/domains are supplied installation configuration, never inferred.

V4.7 recurrence transport refinement: recurring drives publish a Google weekly master,
with individually mapped provider occurrences for exceptions. Local materialization is
bounded by requested calendar/planning windows; the remote master retains its unending
RRULE rather than acquiring an invented end date. Future edits split masters at the
original local occurrence date and preserve prior occurrence identities. Instance mapping
uses the provider instances API and originalStartTime, never a guessed provider ID.
OAuth uses expiring one-time state and PKCE; the proxy exposes only the exact callback
and validated push paths. Places uses autocomplete session tokens terminated by place
selection; keys stay server-side. The local source snapshot distinguishes complete
all-known finite reads from old 90-day caches and failed reads. Actual home return is
retained as a planning watermark so a later disconnect cannot resurrect old absences.


13 November verification refinements: trip/outbox/provider markers commit atomically.
Arrival routing retains the existing bounded exact-departure check and 60-second
traffic slack; unstable estimates retain last-good planning data. Successful planning
projection has its own revision, so an invalid requested edit does not renew or revoke
unchanged planning quantities. Routine near-term routes refresh every four hours;
failures back off from five minutes to four hours, with explicit refresh or a changed
Maps key allowing an immediate retry. Finite matches have no 90-day publication cap;
unending source recurrences retain their rules and use a rolling 90-day source window.
Local weekly masters publish native Google RRULEs; materialized occurrences use
provider originalStartTime mappings, and future splits retain past records. Skipped
wall-clock occurrences are omitted under recurrence rules rather than moved. Human
date/time entry uses the existing shared picker and explicit repeated-hour selection.
Calendar switching and migration remain outside this release.


#### V4.7 advanced Google editor syntax — 13 November 2026

The normal Google editor cannot edit private extended properties. The supported
readable description marker is `EnergyManager: {"v":1,"mode":"distance_only","km":65,"timing":"fixed"}`.
For routed drives use mode `routed`, optional km override (null means calculated),
Location destination and one JSON-quoted `From: "origin"` line. This reserved marker
round-trips mode/km/timing in the ordinary editor and takes precedence over the private
mirror. New routed events may omit the marker and default to fixed times/no km override.
Unknown/malformed markers need correction and retain last-good planning data. Existing
Google time or destination edits retain their supplied times as fixed; restore automatic
timing in HA. Other description text is retained. Local identity/revision remain private
provider metadata; the description never grants planning or hardware authority.

Native Overview/Planning trip actions carry a short-lived in-memory intent scoped
to the add-on while switching to the EV card, then open that local drive's editor.
No pending edit is applied by navigation. Compact Places search results display
Google Maps attribution next to their provider results.

V4.7 source identity refinement: duplicate subscriptions of the same iCalendar UID
and recurrence occurrence have one canonical referee match and retain all associated
legacy planning IDs for replacement. Independent UIDs stay independent, even at the
same time/place. Feed order is the deterministic source precedence for duplicate UID
copies; complete aggregate reads are needed before inferring source disappearance.
This preserves existing feed duplicate suppression without inferring trip merging.

### Google Maps routing (4.4.0)

Route selected subscribed calendars and manual journeys with a destination. Each calendar
subscription has a routing checkbox in Settings. Disabled subscriptions retain the labelled
legacy 50km/four-hour provisional trips. Manual journeys without a destination retain their
existing kilometre entry. Use predicted traffic within the next seven days, refreshing
daily, when events/locations change and on manual request.

Each routed trip independently uses HA zone.home → venue → HA zone.home, including
multiple events on one day. Do not chain venues. Referee calendars require arrival 60
minutes before event start and departure from the venue two elapsed hours after start;
ignore event end. Manual destination journeys accept desired venue arrival and departure.
Derive home departure, home return and total distance from separate outward/return legs,
using at most three outward traffic checks and one return request. From4.4.3 each
traffic-aware candidate departure includes60seconds of travel-time slack. The last
outward response must be requested at the exact published departure and predict arrival
by the required time. Small duration changes can fit inside this slack; a response
exceeding the final budget still rejects the route. This is a bounded routing allowance,
not a calibrated traffic guarantee or permission to relax the attendance deadline.
Static routing retains its existing two-leg behavior; no transport retries are added.

Saving a nonempty Google Routes API key in Settings activates routing immediately, without
a restart or another global enable switch. Google validates it on the first necessary route
request; saving does not make a separate paid validation probe or guarantee account/billing
readiness. Invalid/denied responses remain unresolved. Blank input preserves a saved key;
replacement applies immediately; explicit clear disables new requests. Other installation
settings, including calendar selection, retain their existing restart requirement. Demo
mode does not initialize a routing worker or use configured credentials.

The key is never returned in settings/state responses or transport errors. Private JSON
configuration and its dated backups contain it under the existing file mechanism. Legacy
maps.enabled values may remain in files but do not gate key-based activation. A credential
generation rejects in-flight results from replaced/cleared keys. Future automatic route
goals are reconciled; an already-underway checked trip retains its away period. Explicit
manual overrides remain usable without a key. The first checked response establishes a
route; a configured key alone is not labelled a validated route.

Requests and local overrides are stored separately from calendar snapshots. Per-event
local destination/distance/timing edits persist through refresh; Return to automatic clears
the overlay. Source cancellation removes its managed request. Routed request APIs reject
approval/authority injection. A lifecycle-managed asynchronous worker runs HTTP outside
planning/control, serializes refreshes and rejects stale request or credential responses.
It uses the fixed Google endpoint, bounded time/response sizes, no redirects or transport
retries. Distances and times retain Google Maps attribution. Existing goals/decision audit
storage is unchanged; no new archive expiry or deletion is introduced in this release.

Routing failures carry fixed categories and allowlisted public messages for missing
credentials/home/destination, invalid/past timing, unsettled traffic, HTTP access/quota/
provider rejection, timeouts, connection failure and malformed/no route responses.
Only a validated numeric HTTP status can accompany them. Never expose raw provider
bodies, addresses, keys or exception text through diagnostics. EV Journey routes shows
the safe reason. Archived journey_route_failed events hold only journey ID, category,
HTTP status and time; obsolete request/credential responses cannot record/adopt failures.
A later successful result clears the displayed failure. Retry/notification/retention
policy is unchanged.

Missing/failed routes contribute no guessed distance or timing. Show persistent EV warnings
and deduplicated alerts to the existing selected HA phone destination. Retry failed delivery
independently. Other valid EV goals continue under ordinary connection, measurement,
charger and permission guards; ESS authority is independent. A pending request without a
checked goal does not revoke unrelated authority or cancel a same-revision calculation.
Changing a previously checked trip invalidates affected work through Application.changed
and request_plan. Unchanged scoped approvals are retained only after checking current
requirements, revisions and permission scope.

Preserve4.3.20 charging continuity and the cancellable worker lifecycle. Its mismatch-
triggered replanning policy is superseded by the snapshot/live-execution decision below.
Route warnings coexist with planning/permission notices. The EV page retains native
history, phase actions and charger activity. No solver objective, evidence threshold or
charger timer changes belong to this release. Temperature compensation remains deferred.

### Native managed Home Assistant dashboard

Dashboard presentation preference confirmed 8 November2026: keep visible text
minimal and prefer clear visual cues over explanatory paragraphs. Preserve concise
values, units and accessible names; put supplementary detail in appropriate native
sensor history or optional detail rather than the normal dashboard/cursor view.
Where a displayed measured value or state has an applicable real HA entity, make
it a keyboard/touch-accessible standard HA more-info/history action for that entity.
Apply this across the dashboard, not only EV readings. Derived/composite values use
their genuine contributing-source history where available; forecasts and controller
requests must not masquerade as measured HA sensors. This is a presentation/source
contract, not authorization to create synthetic HA entities.

Version4.2.0 replaces the optional iframe wrapper with a real HA dashboard strategy,
native sensor history actions and custom planning, EV and settings
cards. The add-on remains the planner, controller and persistent configuration owner.
The sidebar/standalone interface remains available using the same reusable components.

One-time setup installs the small `energymanager-card.js` resource and the strategy
configuration documented in [the dashboard guide](../../energymanager-dashboard/README.md).
The loader discovers the installed add-on through HA's authenticated `supervisor/api`
WebSocket API, creates/renews the standard ingress session and obtains `/api/dashboard`.
That read-only manifest contains bootstrap protocol1, the installed release version,
demo mode and active HA entity mappings, never credentials or unsaved installation values.
No custom integration, additional listening port or weakened ingress boundary is needed;
HA OS/Supervisor and the existing administrator access are required.

The strategy and cards are served from `/frontend/{version}/{asset}`. Relative imports,
templates and styles stay within that release namespace. Stale versions return409;
an already-open card that detects a different backend release requests a reload and
withholds further actions. On HA page reload the installed version supplies the whole
layout and card implementation, so future dashboard changes require no YAML/file copying.
The bootstrap protocol stays stable for UI releases. Personal dashboards are not rewritten;
keep personal additions separate from the generated EnergyManager layout.

The duplicate top sensor strip is removed in4.2.1. Custom live summaries receive HA
state changes directly and use the normal more-info/history dialogs. They use a read-only frontend projection of current HA states,
with unit/numeric/availability checks and the same AC household-balance formula. Source
changes update only live summaries rather than repainting full trajectories. Combined
solar/net-grid/household summaries offer the contributing sensors' histories, without
inventing a measured household entity. HA tiles/dialogs retain their entity units;
EnergyManager's custom power summaries and planning charts retain W.

From4.3.5 the EV tab includes a read-only charger-to-car SVG visualization above the
existing calendar/agenda. It displays battery SoC, independently measured EV power in W,
current controller request in W, validated go-e current setting in A, phase selector
mode and connection/status. Selector code1 means one phase,2 means three phases and0
means automatic; no physical per-phase currents are available or fabricated. A differing
requested phase mode is labelled awaiting readback. Command intent requires a current
revision and recent timestamp and never implies device acknowledgement or delivery.
Hardware control on/off remains explicit. Actual measured power alone drives the cable
animation; reduced-motion preferences disable animation. Active incidents/recovery and
device faults take status priority. Missing/stale readings use unavailable values rather
than zero, and an expandable details section retains raw codes and HA/device frame times.
The browser display never grants control authority. Native HA battery/power/connection
updates replace only this status card, preserving calendar position. Demo uses only its
synthetic observation/command, never installation charger readings. Both native and
standalone layouts retain detail expansion and keyboard focus across refreshes.

From4.3.6 the approved combined layout annotates current limit, measured power,
battery SoC, phase selector and controller request around that drawing. The adjacent
diagnostic list shows connection, charge permission, force setting, car state, charger
status and error with their raw numeric codes. A reason above both explains the overall
state; raw readings and HA/device frame times remain in Charger details. Each status
is colored independently: red for reported errors, green for confirmed OK states,
and the normal theme text color (white in dark HA) for neutral settings/waits/stops.
Unknown and stale device states are explicitly unverified and cannot become green
from cached codes. A historical latched incident can be red while the current charger
error is green None(0). Normal forced stop and car waiting are neutral, not errors.
The data display changes neither control validation nor recovery behavior. The mapped
sensor-history portion of ARCH-014 is implemented in4.3.19 below.

From4.3.19 the Overview EV box includes actual EV charging power in W beside its SoC
and connection display. Overview and the EV visualization share the measured-power
projection: native HA states update immediately; backend-only readings honor input
quality/read freshness. Zero and finite signed power are valid; missing input shows a
dash rather than substituting controller intent or an old observation.

The native EV visualization opens standard HA more-info/history for mapped measured
power, battery SoC, connection, charge permission, car/status/error codes, force,
current setting, phase selector and device status age. Discovery includes only those
configured entity IDs, never credentials or an ESS actuator. Color coding and unverified
readings remain intact; a mapped unavailable entity can still open its history.
History buttons support keyboard/touch, retain focus through refreshes and do not send
charger commands. They are separate from the existing one-time phase controls. Demo,
standalone and unmapped readings explain why no HA history action is offered. Controller
request and internal HA/device-frame timestamps remain explicit EnergyManager data,
with no invented HA sensor. Command/composite history beyond these explanations remains
deferred. No scheduling, charging or recovery behavior changes in this release.

From4.3.4 native and standalone dashboards use optional compact state polling. The
first response projects accepted-plan display fields and at most120 recent samples;
immutable publication/calculation evidence remains in the decision archive. Subsequent
requests name the cached plan ID: the backend explicitly marks an unchanged plan and
the browser reuses that exact object. A new or removed plan is sent explicitly; a cache
identity mismatch is an error. Default /api/state remains complete for existing clients.
Older graph observations continue to come from /api/history, and no records are deleted.

Requests retain a15-second deadline. UI errors name method/endpoint without query
parameters, include detection time and offer Copy error. Denied/unavailable clipboard
access offers a selected read-only field for device copying. Failed state reads back
off2,4,8,16,then30s; explicit refreshes may bypass backoff. No mutation is automatically
replayed or reported as certainly unapplied after timeout. The installed loader retains
its authenticated ingress renewal; versioned card code supplies the new behavior without
reinstalling it. Successful state reads clear the connection warning (after an active
text selection ends); initial API failure does not destroy the dashboard or saved data.
Actual installation network/server causes cannot be inferred from a browser timeout.

The card explicitly enables text selection despite HA's parent user-select:none rule.
Active text selection, held pointers and the manual-copy field pause automatic DOM
replacement while state polling continues. Graph, live-value and resize callbacks honor
that pause; source-history actions ignore selection gestures. Once selection is cleared,
the normal polling cycle resumes rendering. Native release-mismatch detection also
checks compact query URLs and still requires an explicit dashboard reload.

The five live boxes also show today's energy in kWh: separate grid import/export,
AC/DC solar, household demand, EV charging and ESS AC charge/discharge. From4.5.2,
grid import/export use the selected P1 cumulative energy counters, not power integration.
Two Settings mappings, measurements.grid_import_kwh/grid_export_kwh, accept Wh/kWh
and start empty on upgrade. They are required only for the corresponding daily total,
not for planning/control. Use the combined Cumulative Active Import/Export counters,
not individual tariff registers or a daily-reset utility meter. Read them independently
every30s; unchanged available states remain valid. HA recorder's initial state at local
midnight supplies each baseline through its authenticated read-only history API.
Persist that baseline and last counter per timezone/date/entity across app restarts.
Missing midnight history/current readings, invalid units/values, or detected counter
decreases/reset metadata changes withhold only the affected total, with an explicit
reason and no power/first-read fallback. Other-direction and power-archive outages do
not erase a valid counter difference. A detected reset stays unavailable for that day;
a new local day/mapping has its own baseline. Demo does not read configured counters.
The meter/HA update resolution bounds midnight accuracy; an unreported reset entirely
between reads cannot be established from two cumulative values alone.
First-available day-end estimates use these meter subtotals; unknown channels remain
unknown independently. Older integrated fallback grid estimates are withheld without
rewriting their evidence; fixed midnight forecasts remain planned power calculations.

Other boxes remain integrations of existing validated recorded powers, not battery
energy changes. Integration uses the installation-local midnight (including
23/25-hour days), holds each power only until the next read or its input-read watchdog,
deduplicates cached snapshots and excludes missing/invalid or other-mode data. Missing
coverage is labelled partial; no coverage is unavailable. Summaries refresh every30s.
An expression index on measurement timestamps covers legacy events too; range reads
use a separate read-only SQLite connection in a worker, outside the control event loop.
Creating this index can take time on the first startup with a large existing archive.

Compact rows use alternating/direct current symbols for AC/DC solar. From4.4.14 grid
import and ESS AC charge use a right arrow (→); grid export and ESS AC discharge use a
left arrow (←), consistently in shared native and standalone live summaries.
From4.3.3 every recorded subtotal is followed by a fixed expected end-of-day total.
An independent task captures the accepted pre-midnight plan at the installation-local
midnight, integrating that entire23/25-hour day with continuous coverage and a fresh
forecast. Persist one immutable baseline per local date, timezone and demo/configured
mode; subsequent plans, input faults and restarts do not overwrite it. The tooltip
states the actual capture time and whether this is a midnight or first available
estimate. On later startup without an eligible midnight plan, the first reconciled
valid plan plus the recorded subtotal supplies the fallback at its actual capture time.
Missing actual coverage is never backfilled and its partial status remains explicit.
An unavailable plan/forecast/subtotal or uncovered remainder cannot create a fallback.
The fast state API supplies the saved baseline independently of archive integration.
Recorded subtotals refresh every30s and on local-day/mode changes, outside the browser's
live-state request. Coalesced backend reads cache30s and use a five-second scan budget;
read failures retain the last same-day subtotal with its as-of time in the tooltip.
ESS AC output includes DC passthrough after converter efficiency, matching observed
converter power rather than battery-inventory change. Connection status uses accessible
plug/slashed-plug/unknown symbols. The sensor/history chooser is retained.

Power and battery SoC graphs share a time cursor: hover inspects, click/touch pins,
arrows move, Shift+arrow moves one minute, Home/End select window edges and Escape clears.
Numeric W/% values follow displayed lines; interpolation is marked approximately and
missing values remain blank without extrapolation or bridging gaps. Cursor timestamps
include the UTC offset to distinguish repeated local hours. Both charts and session
tracks use58px left/16px right insets, redrawn on resize. The power plot is360px high.
The time bar includes the plan update moment; normal provenance/history-detail text is
in collapsed diagnostics while actual errors remain visible. The duplicate native
battery-history card is removed; the archived SoC plot remains.

From4.3.8 primary-mouse dragging on either Overview graph pans the shared time window
horizontally at its current duration; power, SoC, period and session bars move together.
A movement threshold distinguishes clicks (pin values) from horizontal drags; a vertical
gesture does not move time. The initial pointer/range anchors the displacement, with
one redraw per animation frame and one archive-range request after release/cancellation.
Pointer capture supports release outside the graph and lifecycle disposal cancels
pending frames. Tooltip text remains selectable; touch retains existing cursor and
vertical page-scroll behavior. Now restores the rolling live window. Planning retains
its full-horizon view and cursor behavior.

From4.3.10 Overview wheel input zooms only the time axis, anchored at the time beneath
the mouse: up/left zooms in, down/right zooms out. This corrects4.3.9 wheel panning
after user clarification; horizontal navigation remains click/drag. Wheel events are
coalesced per frame and archive loading
waits for180ms idle. Ctrl/Meta-wheel, selected text and tooltip interactions retain
browser behavior. Two touch pointers on one graph combine horizontal midpoint panning
with distance-based time zoom anchored under the initial midpoint. Zoom is bounded to
15 elapsed minutes–7 elapsed days. Vertical movement does not move the time window;
CSS `touch-action:pan-y` retains one-finger vertical page scrolling. Lifting/cancelling
a pointer commits once and suppresses the remaining finger until all are released.
Third pointers, navigation and disposal safely end pending work. Navigation arrows
move the selected window's width; Now restores two hours past/four ahead. Updates
cannot overwrite the range during a gesture. Both graphs/session tracks stay aligned.

ARCH-011 was introduced in4.3.9. From4.6.0, EV-A002 replaces the
horizontal line with red long-dashed recorded monthly-peak history. The Current
month peak label still identifies today's mapped input, independently of the viewed
historical range. The scale includes the visible history and current value. Zero
is valid; missing history stays blank. No forecast, permission limit or billing
floor substitutes for recorded history. The legend and cursor identify the
15-minute-average grid-import billing peak separately from instantaneous power.

From4.3.10 the Grid box also shows this recorded peak with a peak-chart icon. In native
HA its own keyboard-accessible button dispatches standard `hass-more-info` with the
actual mapped `monthly_peak_kw` entity, including while that entity is unavailable.
Grid power keeps its separate import/export source chooser; the two actions are
siblings, avoiding nested buttons. Missing mapping disables the peak-history action;
demo and standalone expose no installation history action. No synthetic HA entity or
Recorder history is created.

From4.3.10 EV diagnostics are consolidated in the sidebar: interpreted status plus
raw car/status/error/force/permission values, current and phase-selector readbacks,
device status age, HA read and device frame timestamps. Stale raw values stay visible
as unverified. The separate Charger details foldout and redundant phase-current footer
are removed. Red/neutral/green status meaning remains.

The phase-mode annotation offers fixed1φ/3φ actions in both dashboards through the
EnergyManager API and guarded actuator. They retain existing permitted power, quantity,
source and peak bounds. When no legal current fits that power in the requested phase,
the request prepares the phase while OFF; it never rounds upward or grants charging
energy. This is a one-time request, superseded by new ordinary controller authority,
not a persistent manual override. Normal ticks from the already accepted plan may
advance that request with fresh guards. A subsequently accepted executable plan takes
over the target even within the same control revision: retire the manual overlay and
follow its currently applicable guarded target. Equivalent targets preserve transition
clocks/readback; a conflicting phase or OFF cancels obsolete work, including a pending
restart. A changed plan ID alone is not a reason to restart a transition. Auto is
unavailable and rejected with an explanation.
Buttons remain disabled without effective EV hardware authority; pressed state follows
readback, and pending/errors remain visible. External HA/go-e controls remain external
observations and are not represented as having followed EnergyManager's sequence.

HA Recorder supplies the native historical view under its own coverage/retention settings.
It does not import EnergyManager's SQLite archive. Accepted plans/decisions/settings
still use the add-on API.

**From 4.2.2:** ARCH-010 loads archived power and battery
measurements for the custom graphs' visible range via `GET /api/history`. It streams the
indexed existing measurement events through a separate read-only worker connection,
with two concurrent archive reads and a five-second scan budget. Each query is limited
to eight elapsed days and100–2,000 points per series; the UI requests1,200 and can select
any retained local day. No retention/deletion or installation data migration is added.
First/min/max/last per time bucket retains extrema. A bucket containing invalid data or
a gap is suppressed rather than joining readings across the gap; empty spans remain
blank. Cached snapshots are deduplicated and read freshness bounds continuity. Current
measured and demo histories stay separate. Recent samples overlay the archive with the
same gap rules. The UI caches up to six ranges for30s, backs off failures and ignores
obsolete range responses or disposed views. Rolling windows retain the overlapping loaded archive until replacement succeeds;
failures label retained history or recent-only history truthfully. Nonoverlapping
navigation clears the old data, and stale responses cannot replace the selected range.
From4.3.7 Overview uses a shared six-hour range for power, SoC and session bars:
two hours before now and four after. Navigation shifts six elapsed hours; Now restores
that live window. History day starts at installation-local midnight (including DST
changes) and displays the next six elapsed hours, with arrows reaching later periods.
Planning retains its full accepted-plan/seven-day horizon. Future observations are not invented.
New measurement records also include EV/ESS capacities, without changing the Observation
used by planning/control. Historical percentages prefer those recorded capacities;
legacy records fall back to current runtime capacities with an explicit chart label.
Old capacity changes cannot be reconstructed from those legacy measurement events alone.
Frontend HA values never grant control authority or satisfy backend enablement checks.
Backend HA input polling remains five seconds; native display updates are independent.
Shared views mount inside the native card's shadow root, use HA theme variables and
dispose listeners/timers/dialogs on removal. Existing goal revision, approval, settings
conflict/backup/restart and hardware-switch validation remain authoritative. Mutating
requests are never automatically replayed after an ingress-session failure.

Offline verification uses a labelled HA-contract harness with simulated built-in cards
and Supervisor messages, real versioned components and a configured fake backend.
Actual HA frontend/Companion/Supervisor installation remains a separate target check.

The EV page combines a calendar for the next 168 elapsed hours with a selected-day
agenda. Installation-local days can be 23 or 25 hours and the horizon may span partial
first/last days. Separate lanes show entered away periods, accepted EV charging sessions
and morning/manual/departure requirements. Overnight events are clipped for display;
whole-session battery energy is never presented as a per-day allocation. Unknown returns
remain open-ended and do not imply external charging or a learned driving routine.

`/api/state.schedule_goals` projects current explicit goals and the existing daily-goal
rules independently of solver/forecast availability, including saved morning approvals.
It does not persist generated goals or change scheduling. Outcomes and EV sessions are
shown only when `ev_plan_valid` is true, the accepted plan revision matches the current
application revision and it still covers future time. During recalculation or startup
reconciliation, entered requirements remain visible;
outdated outcomes are withheld. Current EV readings retain the live-input quality rules.
Users can inspect items and add/edit/remove explicit goals through the existing API and
date/time controls; daily readiness links to Settings. No new control authority is added.

From4.4.2, the normal control tick durably retires manual SoC goals once their deadline
passes and manual trips once their known return elapses. Unknown-return or externally
charged trips remain until a fresh, known EV connection observed after departure;
normal underway trips can also retire on that measured home state. Unknown/stale/settling
input and unknown EV stock cannot establish return. Each retirement archives the full
goal with time/reason, clears its pending issues and removes only its active requirement;
existing decision/measurement history is retained. Grouped retirement requests one new
planning revision without revoking useful EV/ESS authority for other goals. A persisted
empty goal list remains empty on restart. Calendar/routed source records stay under their
owners; active goals/schedule projections omit their elapsed known returns, while unknown
external state remains visible. The frontend omits elapsed morning cards and labels
retained past-departure trips Underway or Awaiting return, rather than Waiting.

The frontend converts power to whole W for live summaries, AC/DC components, actual and
planned charts, peak/approval values, settings and entity previews. Energy remains kWh.
Settings converts limits back to the existing kW JSON/API values, preserving unchanged
numbers exactly; capacity tariff is displayed in EUR/W/month and stored in EUR/kW/month.
Raw technical evidence retains original named units for reproducible replay.
From4.4.12 displayed ESS AC power is positive for charging and negative for discharge:
apply the sign conversion only when rendering live cards, planned charts and recent/
archived chart measurements. Raw HA/configuration inputs, backend/API/archive values,
house/grid balance and optimizer/control signs remain positive for AC discharge. SoC
percentages and unsigned daily charge/discharge kWh totals are unchanged. From4.4.14 their
arrows point right for charging and left for discharge, matching grid import/export.
The ESS line remains AC converter exchange,
including DC inversion, not net battery-port power; direct DC solar charging is separate.
The legend/live-power tooltip identifies that boundary. Solar accounting/routing changes
are outside this presentation-only release.

Journey and timed-SoC date/time fields use a Monday-first calendar, a 24-hour clock and
an optional keyboard mode. They use the configured installation timezone rather than
the viewing device's timezone. Nonexistent DST times are rejected; repeated times expose
both offsets and retain the selected occurrence on edit. Cancel leaves the saved field
unchanged; the optional return can be cleared. This does not add a travel forecast:
standing morning targets withdraw no energy, and no daily driving is inferred.

## Joint MILP and source accounting

Powers are kW, energies kWh, interval duration `dt` hours. Nonnegative AC allocations
explicitly distinguish PV→EV/house/ESS/export/curtail, grid→EV/house/ESS, solar-origin
ESS→EV/house and restricted ESS→house. DC PV splits between battery charging and
inverter routing. Restricted ESS inventory never supplies optional EV or export.

`EV[t+1] = EV[t] + dt*eta_ev*(PV_EV+grid_EV+solar_ESS_EV) - trip_withdrawal`.
`ESS_solar[t+1] = ESS_solar[t] + dt*(eta_ac*PV_store + eta_dc*DC_store
 - (solar_dis_EV+solar_dis_house)/eta_discharge)`.
`ESS_grid[t+1] = ESS_grid[t] + dt*(eta_ac*grid_store-grid_dis_house/eta_discharge)`.
The configured minimum is a physical boundary; usable inventory is above it. All losses
appear once in their actual conversion path. Unknown initial stored provenance is
restricted; fresh import-free charging can establish new eligible solar inventory.

AC converter input/output have separate2.5kW provisional caps and one direction at a
time. DC battery capture is independent; AC+DC may exceed2.5kW. Shared battery rates,
capacity, DC routing and charge/discharge exclusion remain hard. Stored energy cannot
be sold. House and PV conservation, grid direction and physical connection limits are
hard. Simultaneous nominal PV ESS charging and household grid purchase is prohibited
to avoid relabelling grid-supplied storage as solar. Genuine DC-bus routing is allowed.

EV uses integer6–16A and supported one/three-phase modes. Modes exclude each other.
The [Ford/go-e operating contract](#ford-puma--go-e-operating-constraints) and
[EV-A015](#pending-ev-a015--setpoint-driven-ev-actuator) govern current/stop/phase
transitions. Current reductions integrate acknowledged1A/5s events within planning
intervals; phase changes stop first and require60s continuously confirmed stop. No
minimum charging-block duration or legacy post-selector hold is added. Requested
settings remain separate from interval-integrated forecast delivery and measured energy.
Planning holds the currently valid EV setting through the calculation budget plus15s,
as a forecast of command continuity during the solve. It is not proof that the expected
energy was measured as delivered, and does not require matching publication-time stock.

For each known requirement checkpoint `k`, `B[k]=target[k]+prior withdrawals-initialEV`.
Let `S[k]` be cumulative eligible non-grid EV battery energy and `G` total direct grid
EV battery energy. A binary witness enforces
`G <= max(0,max_k(B[k]-S[k])) + integer final-slot rounding`, with no rounding if there
is no positive causal deficit. Thus later PV cannot erase necessary pre-departure grid,
and already sufficient pre-deadline solar cannot leave a nominal required-grid purchase.
From4.3.20 the model’s positive-deficit witness exceeds the independent energy tolerance
by a numerical margin; a sub-tolerance solar deficit cannot unlock a whole grid rounding
increment. The independent audit itself is unchanged.
Required charging prefers earlier useful delivery when waiting has no actual benefit.
Useful later PV and genuine cost/peak/physical/source benefits still justify waiting.
This is the original early-winter requirement, retained through joint continuity selection.
A final certificate minimizes grid within the chosen modes, non-grid/storage allocations
and per-quarter import envelopes. Its Optimal status has this bounded scope, not a
global optimality claim. From4.3.12 it also bounds the EV start/phase/power-variation
score to the selected schedule's score, so certification cannot undo continuity.
All flows are independently audited outside the model builder against the same immutable
calculation inputs. New live readings are not substituted into that mathematical and
economic proof.

## Economics, opportunities and permission

The comparison is `imports*price - exports*price + incremental capacity cost
 + start stored EV/ESS value - end stored EV/ESS value`. Forecast bill and energy-asset
change are displayed separately. Unknown post-travel EV inventory receives no credit.
There is no monetary wear charge or cycle quota.

One finite planning process obtains required service, jointly optimizes zero-to-maximum
optional EV/ESS quantities, checks each extra charging origin over the following24h
(including both residual inventories), and uses a finite constraint repair if necessary.
From4.4.13 normal optional planning first compares checked solar-allocation candidates.
A deterministic candidate routes otherwise unused DC via spare AC inverter capacity,
without altering batteries or other delivery. Idle converter/grid direction flags may be
released when no actual charge/import commits them. Bounded 24h neighborhoods cover the
full horizon, prioritizing the immediate window when time is short. They free solar/ESS
routing and normal EV capture within the window while preserving earlier EV delivery,
achieved readiness, future ESS stocks/dispatch and each interval's import upper bounds.
Later required grid EV delivery may shrink when captured solar makes it unnecessary.
These restrictions define additional candidates only; the normal joint search stays free.
Every replacement must pass original model rows/bounds/integers and independent physical,
source, permission and rolling checks, then the existing economic/continuity selector.
There is no hard EV-first override, full-ESS duration penalty or stored-energy export.

Normal optional EV ceiling is80%; a100% probe executes only if matching the opportunity
later in the full horizon is proven infeasible with physical availability, losses,
inventories and no additional imports. Later diagnostic100% headroom grants no execution
authority. Timeout or an unvalidated comparison retains the80% result. Initial SoC above
80% never forces discharge. Named conditional solar-capture tasks carry source, amount,
forecast, target and deadline. A five-minute minimum is hard for entirely discretionary
plans; mixed required sessions retain necessary short service. Advancement requires an
existing task and at least a worthwhile five-minute opportunity before starting.

Capacity is a15-minute average including the measured consumed prefix. Cost baseline
is the actual incurred monthly peak or configured floor2.5kW, reset by local billing
month. A proposed future peak is never reused as incurred. Optional changes cannot
increase the required reference quarter envelope independently. Automatic4kW is a
provisional permission for required EV work or an economical specific ESS peak strategy.
Above it, EV grants are goal/revision scoped and bounded to that goal's remaining causal
energy. Fulfilled grants cannot fund another goal. ESS grants are separately scoped to
a forecast peak within24h; EV permission cannot lend ESS authority. A higher ceiling is
permission, not a target. Revised goals revoke approval; rejecting a proposed extension
preserves an existing lower EV grant. Physically useful feasible diagnostics produce
requests on creation/change or relevant changed circumstances, even days ahead; there
is no 12-hour waiting rule. Deduplicate requests and continue permitted best effort
while waiting. A timeout is not proof of infeasibility and must not itself trigger a
costly permission request. Do not request an extension that cannot solve a physical
charger or availability shortfall.

ESS grid charging must reduce a specific larger peak within24h and improve combined
economics including losses and inventory. It is disabled for ordinary arbitrage and
standing insurance. Required EV feasibility may be restored through ESS household
support only against a feasible higher-peak counterfactual. Adopted exceptions produce
deduplicated informational events; the default destination is local SQLite. An optional
configured HA phone notification destination receives deduplicated notices for an
adopted deliberate peak-increase strategy. Ordinary successful peak suppression stays
quiet. No external notice was sent in development.

### Measured peak alerts and graph history (EV-A002, 4.6.0)

Send a mobile alert as soon as the meter reports a new billable monthly peak,
including when household demand alone caused it. Compare the recorded 15-minute
monthly peak with the prior billable baseline for the same month, including the
2.5 kW billing floor. Send one immediate alert for the first increase in an
episode, including after a billing-month reset. Each further billable increase
within 15 minutes of the preceding one belongs to the same episode and stays
silent. After 15 minutes without another increase, the next increase starts a
new episode. Closing an episode sends no final-value update. Advance approval
for a planned peak increase remains a separate interaction.

On the Overview power graph, show the history of the mapped monthly peak sensor
as a step series. Each recorded value applies at its timestamp and until the next
recorded change. Show rises and billing-month resets in their historical positions.
Use the recorded sensor value for the series, independently of the 2.5 kW alert
floor. Leave unavailable history as a gap. Keep the quarter-hour peak labelled
separately from instantaneous grid power and planned limits.

EV-A002 completion requires fake mobile delivery and archive-backed graph tests.
Detect the measured increase without waiting for an optimization result. Persist
the last observed month, peak and episode state so repeated reads and restarts
retain notification deduplication. Keep failed delivery retryable through the
existing notification mechanism. Start a new billing month against its own floor.
Verify increases below the floor, the first billable rise, rapid successive rises,
a rise after 15 quiet minutes, a month reset and missing historical values. The
graph uses recorded monthly-peak values from the existing measurement history.
The first valid observation initializes a new installation's baseline. A restored
baseline can detect a rise that occurred while the application was offline.

Implemented in4.6.0 after integration with4.5.8 on 8 November2026. The input poll records a sensor-specific partial measurement
in the existing archive even when another input prevents a complete observation.
An independent notification task retries persisted pending notices through the
existing destination/deduplication mechanism. No planner result is required. A
same-month transient sensor decrease does not lower the billable alert baseline.
Demo mode cannot generate measured-peak alerts or installation history.
The bounded graph projection preserves exact peak-change timestamps instead of
power extrema. If a bucket has too many transitions for its point budget, it is
blank rather than moving or inventing steps; zooming in recovers finer detail.


## Continuity, control and publication

### Peak graph forecast and current-quarter display (EV-A006, 4.6.3)

The user requests a future predicted peak on the Overview power graph as well as
recorded history, clearer separation from grid power, and a visualization of the
current quarter-hour demand. This is a follow-up to EV-A002; the user authorized
implementation and release on 8 November2026. Before4.6.3, the monthly-peak series had recorded points only.
The planned grid-power series can fall and resembles the red dashed peak series;
the reported screenshot does not by itself establish a falling measured peak.

Show the monthly peak expected under the accepted plan,
starting from the actual recorded monthly peak and rising only when a forecast
quarter-average import exceeds it. Use the measured imported-energy prefix plus
planned remaining imports for the active quarter, not instantaneous grid power.
Keep recorded history and prediction distinct. Grid power and the peak retain the
same red colour. Use a dotted, slightly heavier peak line and lighter normal power
lines. Retain the existing monthly-peak label rather than moving it onto the line.
Use the now boundary and observed/forecast styling and readout to distinguish the
recorded and predicted sections while retaining the dotted peak treatment. A
permission limit remains a different quantity. Billing-month boundaries,
missing inputs and absent plans must be explicit rather than inventing history.

Show the current quarter's mapped meter value in the existing Grid number box,
immediately after the monthly peak on the same bottom row. Preserve the current
monthly-peak icon/value position; place the new indication to its right, as marked
in the user's screenshot. Identify it separately from instantaneous grid power and
the monthly maximum. The user rejected a separate panel beside the graph. The mapped
meter builds up from zero using the fixed 0.25-hour denominator; it is not an
elapsed-time average. Shade consecutive quarter-hour intervals in subtly alternating
background tints, aligned to installation-local clock quarters. Visually distinguish
the current quarter from those bands. Keep power traces, cursor and labels readable.
Show a simple marker at the current quarter's end for its projected final average,
with measured contribution, projection and time remaining available in the graph
readout. Keep that projection distinct from the measured value in the Grid box.
These display changes do not change control policy.

EV-A006 is authorized for implementation and release. Completion requires desktop/mobile
and native/standalone verification of the preserved monthly-peak position, new
quarter value, line styles, existing label, alternating quarter bands and current-
quarter marker. Cover valid zero and missing/stale inputs, quarter transitions,
historical ranges, zoom/pan, month reset, no usable plan and quarter-energy prefix
plus partial planned intervals. A predicted monthly peak must not follow declining
instantaneous grid power; measured history remains recorded data. Verify that the
forecast does not imply approval and that the changes leave execution and peak
notification policy unchanged.

Implemented4.6.3: `LiveInputs.view` exposes the independently read normalized
quarter energy and its read time/issue as display metadata. The Grid value is
`energy_kwh / 0.25 * 1000` watts; a valid zero remains zero. Old-quarter, failed or
watchdog-expired reads are unavailable, even if an older control observation remains.
The compact accepted-plan response includes its forecast timestamp for display expiry.

`peak-display.js` integrates gross planned imports (`grid_house + grid_ev + grid_store`)
from the meter read time to the active quarter end, clipping every partial interval.
Exports do not subtract from imported energy. It divides the measured-plus-remaining
energy by0.25h. Full later quarters use their planned import totals. The forecast starts
at the current recorded monthly value, takes a running maximum within each installation-
local month and resets its predicted baseline to zero at the next local month boundary.
Only covered full quarters are predicted; missing inputs, revoked/expired plans or
coverage gaps do not acquire invented values. The independent historical series stays
unchanged. This model supplies display only and does not alter fast-control projection,
permission, notification or optimizer policy.

Recorded and predicted peaks use the same red dotted2.5px line, with faded prediction
after Now; ordinary power traces are1.2px observed/0.9px planned. The existing label
and monthly-peak history action stay in place. A clock symbol identifies the adjacent
quarter meter. Clock-aligned quarter bands and a highlighted active band follow the
visible range, with a hollow red quarter-end projection marker. The4.6.3 cursor
exposed quarter contribution/time prose; EV-A007 below replaces that presentation while preserving the forecast calculation.

### Peak display refinement (EV-A007, 4.6.4)

The user selected Long dashes after reviewing alternatives to the4.6.3 dotted
peak. Implemented in4.6.4 as17px/9px long dashes at3px. Peak and grid power retain
the same red colour, existing monthly label and forecast semantics. Normal power
remains1.2/.9px and the planned peak remains faded. Alternating quarter shading,
current-quarter emphasis and the quarter-end projection marker are preserved.

Keep the quarter value in its approved Grid-box position. Replace its plain clock
character with a red icon consistent with the other Grid readings. In native HA,
make the icon/value a standard more-info/history action on the configured
`quarter_import_kwh` input entity (the actual quarter-demand sensor, in its native
units), not the converted display value or a fabricated sensor. Retain a meaningful
accessible name and missing-mapping handling, and do not imply a native HA history
action in standalone/demo where it cannot be opened.

Remove the verbose quarter explanation appended to the cursor popup: interval
dates, conversion formula, contribution prose, meter-read timestamp and countdown.
Retain the compact actual/planned values and visual quarter marker. The requested
dashboard-wide minimal-text and genuine HA-source actions are specified above.
The user authorized EV-A007 implementation and release on 8 November2026 by
instructing the architecture chat to hand the settled package over.

Implemented and verified offline in4.6.4. Acceptance checks cover the
selected long dashes and increased weight, preserved shading/label/value placement,
compact cursor without the quarter prose, and red quarter icon plus actual mapped
HA sensor action. Review applicable measured dashboard values/states for genuine
entity or contributing-source history actions under the dashboard-wide contract.
Verify keyboard/touch, native/standalone, missing mappings and desktop/mobile
layouts without inventing HA entities or changing control/notification policy.

The read-only dashboard manifest provides genuine household/grid contributor
groups for the configured measurement mode. Individual live/daily readings,
actual graph-cursor cells, Bosch feedback and captured recording/profile sources
use their configured entity IDs. Composite readings retain a source chooser.
Standalone, demo and missing mappings remain noninteractive with a concise
availability hint. Predicted cells and configured controller values are not
measured-entity actions. The quarter action opens the actual input entity in
HA native units, independent of its normalized dashboard display.

### Charging bounce and progress source (EV-A008, 4.6.6)

For the4.6.3 charging-bounce follow-up, use the actual configured go-e cumulative
Total energy (`eto`) sensor as the primary delivered-energy measurement. The user
confirms both sensors are available and selected total energy after clarifying
that either counter needs a progress baseline. This supersedes the earlier session-
counter preference. Ordinary disconnection/reconnection must not reset the baseline
or re-credit delivered energy. Use counter differences rather than integrating power.
Normalize declared Wh/kWh units. Retain a reference identifying the energy already
included in the SoC/progress baseline, so later readings credit only additional
delivery. Recalculation must preserve that progress. A counter reset starts a new
measurement segment; it does not itself fulfill or cancel an EV requirement.
Battery gain remains an estimate using the configured efficiency. Persist the
baseline and credited task progress across application restarts as well as replans.
Reconcile genuinely new vehicle SoC information against the appropriate counter
reference, crediting subsequent delivery once. Re-reading an unchanged old SoC from
HA must not reset progress. Preserve the distinction between HA read/report time
and the vehicle measurement time; never invent precise timing that is unavailable.

On a temporary missing counter reading, preserve the last valid reference. A later
continuous cumulative reading can recover delivery during the gap. On a counter
reset or source change, preserve credited progress and begin a new measurement
segment; energy spanning an unexplained discontinuity remains uncertain. Do not
turn a negative counter difference into negative charging or credit a reset as
delivery. A steady counter while charging is stopped is valid.

The user confirmed the missing-progress fallback on9November2026: use a genuinely
fresh vehicle SoC if available. If neither usable charger-energy progress nor fresh
vehicle SoC is available, pause EV charging after the existing measurement watchdog
expires, retain the task/progress and show a concise warning. ESS remains independent.
Resume eligible task execution under existing source, peak, authority and charger
guards once progress is usable again. These rules do not override charger incidents.

The user requested root-cause analysis before choosing a phase-stability preference.
The captured replacement demonstrates an incorrect execution-commitment assumption:
snapshot construction fixes the current command/observed phase for135seconds, while
the previous accepted plan continues executing. By new-plan admission the charger
has changed from3to1phase, but34.55seconds of the new plan's fixed3-phase prefix
remain. Adoption requests3phase and its following instruction requests1phase again.
The model's phase-change terms score transitions without representing the actual
stop/acknowledgement/restart energy gap. Its on/off continuity check sees nonzero
charging on both sides, so active continuation review is not applicable; the coherent
single-phase alternative is skipped because of the held3-phase prefix. This is
confirmed for the supplied replacement, not every preceding screenshot gap.

EV-A008 corrects those mechanisms:

- Execution commitments used by a new snapshot must reflect the remaining accepted
  instructions, actual acknowledged state and pending charger transitions. Do not
  assume that the command seen at calculation start remains constant for the entire
  calculation allowance while the old schedule continues executing. Preserve ordinary
  execution and independent live protection during recalculation.
- A replacement must not force a return to an obsolete phase solely to satisfy its
  calculation-time prefix. Handle departures from a predicted execution commitment
  through explicit live/admission sequencing within current authority. Preserve
  immutable calculation inputs/results and independent validation; do not introduce
  publication-time economic repair or reject a valid plan merely for a changed SoC.
- Represent phase transition stop, acknowledgement and restart waits in executable
  charging time, delivered energy and deadline comparisons. Existing go-e guards
  remain in force. Continuity assessment must count the physical interruption of a
  phase change even when both adjacent planned power values are nonzero. Cover the
  held/partial interval and coherent-candidate paths, not just a final score penalty.
- Use persistent go-e total-energy progress in subsequent planning inputs and fast
  task execution. A new plan ID must not restart the same unmet requirement's energy
  allowance. Carry relevant progress when a requirement changes without inventing
  new authority. Keep reported vehicle SoC, counter-derived estimated gain and their
  source/timing evidence distinguishable; original archived snapshots remain intact.
- Provide a selectable actual HA total-energy sensor accepting declared Wh/kWh.
  Preserve ESS operation when that mapping/progress is unavailable. Unknown vehicle
  measurement timing cannot be replaced by an assumed HA polling timestamp. Where
  a new SoC cannot be aligned reliably, retain credited progress and explicit
  uncertainty; use the agreed watchdog fallback if neither progress source is usable.
  Preserve existing away/unknown-return, source, quantity, peak and fault guards.

No new minimum phase dwell, arbitrary phase lock, enlarged peak authority or increased
production solve budget is part of this package. A general preference for the current
phase remains unconfirmed and is not required to correct a hard obsolete commitment.
Routine representation, state-storage and solver choices belong to implementation
within these contracts; report a genuine uncovered policy conflict to the user.

EV-A008 was authorized for implementation and release on9November2026 after the
user reviewed the four-part scope and instructed “Ok, hand it off”. Acceptance coverage:

1. Replay the supplied replacement state and fake go-e sequencer. Remove the
   ineffective1→3→1 detour and its76s interruption while retaining permitted energy,
   deadlines and live peak protection. The prior export remains unchanged evidence.
2. Run a closed loop with repeated replans, counter increments and unchanged49% SoC.
   Verify that credited energy persists, the same top-up is not repeatedly purchased,
   and the active task finishes its authorized quantity. Include restarts, overlapping
   goals, revisions, rounding, ordinary reconnects and existing unknown-return guards.
3. Exercise real required phase changes as well as avoidable ones, including a
   transition spanning plan adoption, delayed/missing acknowledgements, fractional
   slots, a near deadline, unexpected house load and a constrained ESS. Requested
   transitions must have feasible post-wait delivery; retain all existing stop waits.
4. Verify Wh/kWh, genuine new SoC reconciliation, repeated old SoC reads, unavailable
   timing, temporary counter gaps, counter/source resets, valid stationary readings,
   fresh-SoC fallback, watchdog pause and guarded recovery. Credit each measured
   increment once; do not invent energy across an unexplained discontinuity.
5. Retain independent physical/source/economic audits and test varied grid/PV/travel
   and held/partial scenarios under the existing seven-day/five-minute/120s limits.
   Measure model/runtime changes rather than assuming new transition detail is free.
   Verify native/standalone sensor mapping and concise progress/availability display.
   Existing release checks remain required. The separately reported routed-fixture
   timeout is not permission to relax acceptance or expand planner behavior.

Implementation contracts in4.6.6:

- Optional `Observation.ev_progress` retains reported stock, actual vehicle sample
  time, counter read/source, estimated stock, credited gain, uncertainty and validity.
  The persistent ledger is independent of plan/goal IDs. A stationary stopped counter
  is usable; measured charging without advancement expires the existing watchdog and
  remains blocked until real progress or a genuinely fresh vehicle sample recovers it.
  Unknown-return protection remains in force. The optional SoC sensor attribute
  `vehicle_observed_at` must be an actual vehicle sample time; absent timing is unknown.
- A frozen `Snapshot.execution` records actual/pending charger state and segmented
  accepted instructions, capped to their remaining task quantity. Legacy snapshots
  omit this field and retain their original digest and arithmetic. Recorded protocol1
  execution snapshots likewise retain their historical130s phase allowance and
  instant-current arithmetic for historical replay/audit. New snapshots use protocol2
  transition semantics, including when freezing execution from an older accepted plan.
  Historical audit validity grants or renews no live authority: all current actuator
  writes obey EV-A015. Unknown explicit protocol versions are unsupported, not silently
  interpreted as legacy. Preserve original snapshots/results/digests unchanged; label
  the audit's protocol scope. A separate admitted
  `execution_handover` continues the valid prior source through the frozen boundary,
  intersecting current EV/ESS/conditional authority. It never repairs frozen flows.
  Instruction hashes distinguish changed work from a publication-ID-only change;
  the active absolute energy endpoint persists through restart and source pauses.
- Requested integer current is distinct from average delivered power during waits.
  Fixed candidate traces integrate live1A/5s decreases (including partial-interval
  boundaries), direct increases and immediate OFF. Phase forecasting reserves180s:
  stop acknowledgement30s, continuous confirmed stop60s, selector acknowledgement30s,
  start acknowledgement30s and expected startup30s. The final30s is an explicit
  forecasting assumption, not a measured guarantee or additional actuator dwell.
  Current confirmation overlaps the stopped period. Actual restart begins at6A and
  requires positive measured delivery before increasing. Ordinary same-phase restart
  settling remains30s. Pending current/readback clocks seed the trace independently
  of plan IDs. The original seven-day MILP proposes integer profiles; candidate-local
  joint reallocation uses the original remaining deadline and stage/source/service/
  economic constraints. Independent audits check integrated energy, instantaneous
  source/converter/battery envelopes and event-boundary stocks. An unresolved repaired
  candidate is not global infeasibility/phase-necessity/permission evidence; a repaired
  Optimal allocation has only that fixed-candidate scope, with no global gap claim.
  The existing absolute task quantity also bounds the template: ramp delivery may
  reach it before a requested slot ends, triggering the already permitted immediate
  quantity-completion OFF. This is not a stop/restart shortcut for a current reduction.
  Fixed requested profiles are allocated directly against their trace before nominal
  arithmetic can reject them. Candidate/trace digests, forecast assumptions and scoped
  status are exposed alongside requested settings and measured counter progress.
  Five-second current acknowledgements are a forecast assumption; live progress still
  waits for actual readback and counters. Counter evidence alone establishes delivery.
- Admission suppresses only an ineffective immediate-return phase prefix shorter
  than the mandatory60s stopped period. It adds no phase preference or charging dwell.
  OFF phase preparation never authorizes energy; an already submitted selector remains
  tracked until fresh acknowledgement or fault. Live peak/source/permission guards
  use observed/transitional response, including protective OFF when a ramp cannot fit.


The original hour's complete incident attribution remains limited by missing prior
decisions/command history; synthetic regressions do not become installation evidence.
Implemented in4.6.6 and verified offline; see VERIFICATION.md for results and limits.
No live installation action is included.

### Vehicle stock after returns (EV-A008 follow-up, 4.6.9)

The10November supplied decision used23.4513kWh (50.1096% of46.8kWh) despite
reported7.956kWh (17%) after user-confirmed driving. A valid cumulative charging
counter measures added energy, not withdrawals. Stock reconciliation must not depend
on whether a registered trip departure occurred during disconnection.

Every observed disconnect/return retains the ledger and credited delivery, but makes
stock unavailable until genuinely new vehicle evidence reconciles it. Repeated old
SoC, HA read/report-time changes and counter advancement alone cannot prove the old
stock survived an absence. No driving consumption is inferred or inserted.

A changed valid lower SoC is also stock evidence when the source has no physical
sample timestamp. Compare with the retained vehicle reference/previous reported
value, rather than the counter-grown estimate: an unchanged49% reading must not
repeatedly reset a charging estimate that has reached50%. The FordConnect Query SoC
implementation currently exposes the numeric value and battery range, without a
physical sample timestamp; HA last_updated/last_reported remain diagnostic metadata.
See its [upstream SoC implementation](https://github.com/marq24/ha-fordconnect-query/blob/main/custom_components/fordconnect_query/fordpass_handler.py).

With a current valid total-energy counter, new lower untimed SoC establishes stock
at that counter read once. Keep the physical timestamp unknown and mark baseline/
overlap uncertainty. Omit overlapping delivery through that read; add only later
counter increments, including after restart. Changed return SoC can likewise rebase
after an absence. Do not add cumulative credited gain to the new stock. Credit is
retained historical delivery, not an assertion that it remains in the battery.

A genuine fresh timed sample uses counter bracketing when aligned. Lower/return
samples with unaligned timing use the same conservative current-counter anchor,
without estimating the missing overlap. If only a fresh physical sample is usable,
use its stock and rebase at the next valid counter read without crediting the gap.
An explicitly stale physical timestamp cannot be replaced by an HA read timestamp
or treated as untimed change evidence. Without either usable reconciliation path,
retain stock/credit as diagnostic evidence, expose reconciliation required and keep
EV unknown/unavailable; a goal must not be reported met from that retained stock.

From4.6.12/EV-A012 a usable connected stock-baseline revision requests recalculation
once while preserving independently valid EV work and pending sequencing. Unknown
state, disconnect/return and permission changes retain their ordinary invalidations;
a baseline change alone is not revocation. ESS authority remains independent.
Frozen decisions are evidence and are not rewritten. Existing watchdog, source,
quantity, peak, charger-fault and permission guards remain. No retry/reboot policy,
notification-policy change or live operation belongs to this correction.

### Unreliable vehicle feedback and manual recovery (EV-A010, 4.6.10)

On10November2026 the user reconsidered the charging tracker following the Ford-side
outage and4.6.9 stock correction. Charging delivery cannot indefinitely establish
actual battery stock without vehicle feedback. The confirmed direction is to detect
unreliable feedback, report it and provide a deliberate recovery path; this direction is implemented in4.6.10 under the contracts below.

Confirmed detection cases: enough measured charging without the expected reported
SoC change; a new vehicle SoC materially contradicting estimated charging progress;
and a return from an absence without sufficient battery-state evidence. Detect
suspected inconsistency, not a proven Ford fault. Unchanged parked SoC alone is not
failure, and a successful HA read/report timestamp does not prove a new vehicle sample.
Later clarification: disagreement with the estimate is diagnostic evidence, not
grounds by itself to reject genuinely new vehicle feedback, pause recovered operation
or require that feedback to converge on the estimate. The estimate may be wrong.
The agreed initial detection threshold below must retain sensor rounding/loss
allowances and be verified against delayed updates. The user accepts one mobile alert and a persistent in-app warning,
with automatic EV charging paused when a trustworthy battery reference is unavailable.
Keep the task and evidence. ESS and all other independent functions must continue;
do not shut down the whole manager because vehicle feedback is unreliable.

The user selects a manual-SoC option in the EV tab, described as a slider-style
switch. On a detected issue the system may offer to activate it, but activation
requires the user's confirmation and an actual current SoC reference; a prompt
without a reply must not authorize fallback charging or reuse a known-unreliable
automatic value as a manual reading. Measured charger energy then supports bounded
best-effort charging from that reference. This does not authorize an indefinite
self-maintained battery estimate; no decision to remove all counter tracking is made.

Confirmed: unplugging invalidates the manual reference, because the car may have
been driven. The user suggests a several-hour timeout but explicitly raises the
sleeping/offline case: a refresh request must not routinely defeat an already
confirmed home charge merely because the user cannot answer it. No duration or
hard time cutoff is agreed. The earlier12hour cutoff recommendation is withdrawn.

The user subsequently accepted separating reference-age reminders from a bounded
manual authorization for the next charging goal. Confirmation identifies current SoC
and that existing goal/target/deadline; counted delivery persists through scheduled
waiting, pauses, replans and restart. An age reminder cannot revoke that objective,
including if charging has not started yet or the user cannot answer. Stop adding
energy once its authorized estimated requirement is delivered; do not roll manual
authorization forward to later goals or repeated top-ups indefinitely. Existing goal
deadline semantics are unchanged; no new time-based stop policy is established here.
Unplugging still invalidates the reference, and existing measurement, charger, source
and peak guards remain. Completion is a best-effort estimate, not measured SoC
confirmation. The user selects automatic return to normal mode when genuinely new
valid vehicle readings appear, with one recovery notification and no confirmation
prompt. Do not require agreement with the manual/counter-derived estimate. Reconcile
to the new vehicle reference and subsequent counted delivery once; historical charging
credit must not be added to it again. A lower or higher recovered reading can correct
the provisional estimate. For recovery, a changed valid numeric vehicle SoC is
sufficient practical evidence of a new report; compare it with the previous vehicle-
reported value, not the manual reference or counter-derived estimate. Do not add a
multiple-sample requirement, estimate-agreement gate or invented physical timestamp.
Retain normal source availability/basic value validation. Repeated reads of an
unchanged value are not new-report evidence, but are not alone proof of failure
either.

The user accepted this initial engineering default after having no preferred threshold:
flag suspected stuck SoC when measured counter delivery, adjusted by configured
charging efficiency, represents3percentage points of configured usable battery
capacity since the last changed vehicle report, and the report remains unchanged
for a further15elapsed minutes after crossing that threshold. This is a testable
starting tolerance, not an installation-calibrated guarantee or a Ford requirement.
Do not restart the evidence/grace on replans, ordinary charging pauses, process
restarts or repeated HA reads. A changed valid report recovers/resets the evidence.
Respect counter gaps/resets/source changes, capacity saturation and normal measurement
guards; uncertain counter delivery cannot be invented to reach the threshold.
Unchanged parked SoC without measured charging does not trigger it. Group the resulting
fault as one incident; unchanged bad source data must not repeatedly notify or stop an
already authorized manual fallback goal. Validate rounded readings, delayed updates,
fast/slow/interrupted charging, near-full targets and the original small top-up case
before implementation acceptance. This is an agreed starting policy, still unverified
for the installation. The user accepts this reminder policy: show reference age in the EV tab and
request a refreshed reference when another charge actually requires one, without
periodic age-only phone reminders. One unresolved refresh request must not repeatedly
notify during polling/replanning; retain it in-app until actionable evidence resolves
it. Do not request a refresh merely for each later goal listed in the seven-day horizon.
Implementation clarification: actionable means a specific additional charge is now
otherwise due to start but lacks a valid manual/automatic reference. A current
accepted instruction may evidence that demand; a separately represented blocked
planning demand may also do so. Do not require the extra charge to have executable
manual authority before requesting the very reference needed to authorize it.
Neither future goal existence nor an arbitrary reminder clock is sufficient. Keep
the extra charge blocked and retain one pending request; in-app future/reference-
needed status may be shown before the demand becomes due.
The blocked would-start evidence must follow normal scheduling constraints. Deadline
minus required energy at the hardware's maximum charge rate is not a substitute:
that last theoretical physical opportunity can occur too late under actual peak,
source or availability limits. Do not introduce it as a prompt-only timing policy.
Use actual scheduling/candidate evidence within the existing solve budget; escalate
a genuinely missing timing policy rather than silently inventing a reminder clock.
Where no existing successor evidence survives the manual-scope mask, a non-executable
advisory candidate may be built using the existing joint model/requirements machinery
and the still-connected provisional ledger. Relax only the manual-scope execution
restriction in that explicitly hypothetical context; retain ordinary availability,
source, physical, peak/permission and unknown-return constraints and normal scheduling
objective. Independently validate its complete joint flows and retain its input/context
and due additional instruction as notification evidence. Never admit, dispatch, publish
as an accepted forecast or grant permissions from these advisory flows. Model creation,
solve and audit all share the existing single global120second planning budget and
must preserve authoritative planning/audit reserves. Do not run a second budgeted
planner or background retry clock for reminders. If no audited candidate fits or it
times out, mark advisory evidence unavailable/unverified; do not manufacture a start
time or use the rejected physical-rate fallback. Verify end-to-end runtime and expose
this limitation rather than claiming a guaranteed notification from absent evidence.

Implementation scope and completion criteria:

Manual completion may fall inside a normal planning interval: fixed integer current
over whole five-minute slots need not represent an ordinary exact top-up quantity.
An event boundary derived from a checked candidate's physically delivered-energy
timeline may refine the calculation grid (still at most five minutes per interval).
Freeze that derived context/provenance and solve/independently audit the complete
joint balance and matching reference on it, including phase/restart waits and all
time-indexed evidence. Preserve original snapshot/candidate evidence and identity;
different arrays cannot reuse its digest. This is bounded calculation-time quantity
representation, not publication-time flow truncation/economic repair. All stages
share the original120second deadline; no fresh budget or unbounded refinement loop.
A seed exceeding manual scope cannot become an accepted fallback. Live metering still
enforces the authorized endpoint under existing resolution/tolerances; no larger
manual allowance or relaxed audit is implied. Verify small top-ups and partial-slot
completion, joint EV/ESS/source/quarter balance and budget behavior.

- EV-tab manual switch reveals a current-SoC entry and compact confirmation of the
  next existing goal's target/deadline. Enable only after valid explicit input and
  confirmation. Show manual/automatic source, estimated charge and reference age
  concisely; retain the reported vehicle value separately and preserve actual HA
  source actions. Do not fabricate an HA sensor for the manual estimate.
- A valid counter anchors each entered/updated manual reference. Apply configured
  efficiency, credit subsequent delivery once and cap work to the confirmed goal.
  Persist reference, goal/revision, counter evidence and delivery across waiting,
  pauses, replans and restart. Preserve historical evidence rather than adding it to
  the new battery baseline. A missing/stalled counter cannot be bypassed by manual
  entry; existing watchdog/measurement guards remain active.
- Unplug invalidates manual authority. Turning the switch off removes manual
  authority; use normal automatic operation only when usable, otherwise keep EV
  paused. A new manual reading can refresh the reference through the same explicit
  confirmation. Goal changes cannot silently enlarge the confirmed energy scope;
  request confirmation of expanded fallback work. Preserve current goal deadlines
  and peak/source/permission/charger guards; no manual action implicitly raises a peak.
- Recovery accepts the next changed valid vehicle report independently of the
  estimate, exits manual mode, clears the operational issue and sends one recovery
  notification per incident. Reconcile/replan without resetting historical credit
  or counting overlap twice. New unchanged reads, polls or process restarts neither
  fabricate recovery nor repeatedly create alerts. Counter-based diagnosis must not
  interrupt an already authorized fallback just because Ford remains stuck.
- Verify fake/local closed-loop cases: normal/delayed/rounded/stuck SoC; configured
  threshold plus grace; small top-ups and near-full charging; source/counter failure,
  gaps/reset/change; manual confirmation/dismissal/update; unattended waiting and
  overnight completion; pause/replan/restart; unplug/return; completed/new/edited
  goals; lower/higher changed recovery readings and unchanged cached readings that
  differ from the manual entry. Include counter overlap, incident deduplication,
  ESS/other-function independence and native/standalone desktop/mobile UI. Existing
  proportionate release checks remain required. No speculative Ford backend repair,
  charger retry/reboot or new whole-system shutdown policy belongs to this package.

On10November2026, after reviewing the ready work package, the user explicitly
authorized its implementation handoff: "You have permission to hand it off". The
registered V4.6 implementation counterpart may implement and verify this scope,
then complete release under standing ready-release permission. Routine representation,
accessibility, validation and test fixture details belong to implementation within
these contracts. New policy conflicts require clarification. Incorporate latest main
in version order (4.6.9/fd6d4a9 at handoff preparation) and preserve concurrent shared
drafts and released appliance/EV behavior. No live HA/database access, real notification
sending, hardware operation or installation deployment is authorized.

Implementation: persist `ev_feedback` separately from historical charging credit.
Confirmation freezes goal identity/revision/target/deadline, reference and current
counter source/value. There is no reference-age expiry. Missing/stalled metering
retains the scope but withdraws usability under existing watchdogs; reset/source
change, capacity/efficiency change or unplug requires confirmation again. Switching
off cannot promote the manual or older untrustworthy automatic reference to unlimited
authority. A changed valid vehicle value restores automatic stock once, higher or
lower, without inventing a physical timestamp; untimed changes have only the normal
bounded receipt watchdog. Unchanged reads cannot extend that new-report evidence.

The live cap applies before integer current rounding. Completion within one minimum
control dose is labelled estimated completion and blocks further EV work; it does
not extend the authorized quantity. Planning uses at most one checked seed followed
by one full joint completion-event refinement, preserving both contexts/digests.
Later goals explicitly need a new manual reference instead of appearing fulfilled.
The optional advisory gets at most3seconds of remaining solve allowance, inside the
same global120second deadline including construction/audit reserves. Retain all its
audited additional instruction windows so missing an early short window cannot
silently discard later due evidence. Unverified advisory evidence supplies no mobile
due-time guarantee. A fresh confirmation or changed vehicle report removes the
pending request and any unsent stale refresh message. Notification delivery runs
outside fast control and uses persisted incident/request keys for deduplication.

Offline acceptance and runtime limits are recorded in VERIFICATION.md. Installation
behavior and threshold calibration remain unverified; no live deployment was done.

### EV page presentation cleanup (EV-A011, 4.6.11)

On11November2026 the user reports that the EV page's accumulated additions obscure
the original combined car/sensor display, which they want preserved. They want a
less prominent manual-SoC switch with adjacent text near Hardware control on, rather
than the current full-width strip. They also question repeated error information
across the global banner, state label, verdict and controller card, and find the
Progress sources presentation messy. Apply the established minimal-text and actual
HA source-action preference. Preserve notification, recovery, charger/control and
bounded manual authority rules; the user explicitly changes the manual confirmation
interaction below, superseding A010's separate reference/goal confirmation button.

The user selects Beside sensors, the second preview. Place the single detailed
diagnosis beside the drawing, above the sensor list, showing all its information by
default with no diagnosis expander. Keep the global banner brief. Preserve distinct
actual sensor readings and useful live controller transition/timer information without
repeating the same full fault in several in-card blocks. Put optional structured
Battery source details behind a compact info affordance; no always-visible progress
paragraph. Keep reported vehicle readings distinct from estimated/manual values and
retain genuine mapped sensor actions.

Stack Hardware control and Manual SoC in the header, using the same font family,
size, weight and text colour. Keep the manual switch visually small. When enabled,
reveal only an editable SoC field with percent unit: no form heading, goal summary,
Confirm/Cancel buttons or separate manual-reference summary in that control area.
The user's valid value entry itself confirms the reference for the existing bounded
next-goal fallback; enabling the switch with no value does not grant charging authority.
Commit a human edit on Enter or field blur, not on each partly typed digit. This is
the routine input interaction used in the revised preview, not a new confirmation step.

While manual mode is active the same field displays the counter-derived current
estimate. Backend/automatic display updates must never be mistaken for new user
entries, re-anchor progress, renew manual authority or repeatedly purchase the goal.
Preserve a focused edit draft during updates; apply the newest estimate again when
editing ends. Validate values and the goal/revision at commit without inventing a
manual reference from old automatic data. Original vehicle SoC stays a genuine sensor
reading. Initial manual reference, current estimate, source and age remain distinguishable
in optional source details, without additional default control-area prose. Existing
unplug invalidation, single-goal bounds, live guards and changed-report recovery remain.

The task-owned ev-page-cleanup.html preview now presents this selected layout with
always-visible diagnosis, stacked matching controls and entry-to-apply manual field.
It is a presentation prototype, not application code. On11November2026 the user
approved it and explicitly authorized handoff: "Good, hand it off for implementation".
The registered V4.6 implementation counterpart may implement/verify this scoped
package and complete release under standing ready-release permission. Incorporate
latest main in version order (4.6.10/6ab71f6 at preparation), preserving concurrent
shared drafts, A010 and unrelated EV/appliance behavior. No live HA/database access,
real notification sending, hardware operation or installation deployment is authorized.

Completion checks: both native and standalone dashboards at desktop/mobile widths;
the approved beside-sensors layout, complete diagnosis visible without an expander,
brief global banner and no repeated incident explanation across in-card blocks.
Retain distinct raw sensor states, legitimate controller steps/countdowns and existing
fault-history/source actions. Hardware control retains its existing meaning; do not
introduce a new actuator control merely to match typography. Manual controls have
matching stacked text styles, a small switch and only the percent field when enabled.
Enabling with a blank field, tabbing through an untouched field or a programmatic
estimate update must submit no reference/authority. A valid human edit commits once
on Enter or blur (Enter followed by blur must not double-submit); reject invalid/
out-of-range/nonfinite input. Preserve a focused draft and keyboard/touch use across
polls, re-render and API latency/failure; reject stale goal/revision/source contexts.
Changed automatic feedback during editing must not be undone by a late blur commit.
Automatic field updates must not reset delivery, renew the completed goal, select a
later goal or trigger another charge. Verify edits and estimate updates, pending/
completed manual work, unplugging, automatic recovery and A010 source/quantity/peak/
charger guards. Keep source provenance/age in optional details, with actual HA sensor
actions and no fake measured sensor for the editable estimate. Use synthetic/fake
endpoints and the existing proportionate release gates; do not ship preview-only
data, design controls or simulated source actions. No new planning, notification,
retry/reboot or economic policy belongs to EV-A011.

Implemented in4.6.11. The header indicator remains read-only. Its manual control
uses a separate class from calendar manual goals; no calendar style is repurposed.
One diagnosis sits above actual sensors beside the original illustration, with
incident reason, onset/detection, measured delivery, recovery and notification state
visible. Independent progress faults and genuine controller steps/countdowns stay
visible; raw sensor readings/history and incident history are retained. The global
banner is brief. Battery's info control opens structured source details, with timing/
uncertainty further optional; manual/estimated values have no invented HA history.

The number field commits a human edit once on Enter/blur, with `confirmed=true` and
the captured existing next-goal bounds. `/api/ev/manual-soc` also requires
`reference_context` from `ev_manual.context`. It checks goal/source/reference identity,
counter segment, connection and capacity/efficiency before accepting an entry.
Ordinary counter advances do not stale a draft. Changed vehicle feedback, reset/source
or goal context invalidates a late edit, including one delayed in HTTP. The field DOM
survives polling and focused edits; full calendar rendering waits until editing ends.
Programmatic estimates, untouched blur and completion produce no request. Pending
edits are read-only and errors retain the human draft without automatic retry.
Turning off discards an unfinished edit and removes manual authority normally.
All A010 planning, source, endpoint, notification and recovery rules are unchanged.

### EV continuity through stock reconciliation (EV-A012/EV-A013, 4.6.12)

On11November2026 the user brought the charging-errors chat's diagnosed interruption
into the EV-planning architecture chat to finalize a separate work package and its
implementation authorization. Preserve EV-A011's already authorized UI scope. After
finalizing the design, the user explicitly requested implementation of both EV-A012
and EV-A013 in three hours. One-time scheduled start is11November2026 at approximately
17:24Europe/Brussels in the registered EV implementation chat. This authorizes these
scopes and their offline verification/release, not immediate execution in architecture.

Evidence: preserved `artifacts/ev-error-investigation/incident-2026-11-11/incident.json`,
SHA256 `04d018b0c1259b5f3f216f92df11aea67417189491135557a6130212b0f07e02`.
At11November11:05:43Europe/Brussels, Ford SoC changes19.5→20.5%, counter-derived stock
9.5274→9.594kWh (+66.6Wh), baseline_revision5→6 and command generation872→873.
Connection and usable battery state remain true; target is about23.4kWh/50%.
Historical4.6.11 Application.observe calls changed('ev_stock_reconciled',ev=True), revoking EV
execution and requesting protective dispatch/replanning. This establishes the
software interruption trigger14seconds after one-phase start. Earlier three-phase
delivery and later failed three-phase restart are incident context, not proof that
the interruption caused the later failure. Ford notification wording, archived
PAUSED and go-e error0 must remain distinguished from an explicit observed Ford FAULT.

Implemented correction (4.6.12):

- User clarification: a changed valid vehicle-reported SoC is authoritative; assume
  the vehicle's changing readings are correct. Do not compare it with expected/
  estimated SoC to decide whether it is trustworthy or permit continued operation.
  No agreement tolerance, magnitude-based stop, additional matching-sample requirement
  or special stop-and-revalidate stage is wanted. Comparing successive vehicle
  reports to recognize a changed value remains distinct from comparing to an estimate.
  The bug is unconditional revocation after accepting a new reference, not the
  numerical discrepancy itself. Basic source/value validity and ordinary execution
  guards remain; a trustworthy new SoC replaces the provisional estimate.
- Separate a change to the usable battery-stock reference from permission to keep
  executing the current task. Update current stock/remaining work and request normal
  recalculation; do not revoke all EV execution solely for a baseline_revision change.
- Continue the ordinary current-task checks against its goal/revision, remaining
  quantity, source/conditional permissions, live peak envelope and applicable physical
  guards; these are not an SoC-agreement test or a new blocking validation phase.
  Preserve execution and pending valid charger sequencing while those checks
  pass, including during replacement calculation. A generation/identity update must
  not manufacture a stop/start or reset valid pending acknowledgement/wait state.
  Do not require a new economic proof on current readings or repair frozen plan flows.
- If the corrected state already meets the current task/goal endpoint, stop normally.
  Do not treat ordinary progress over a slot forecast as task completion. Do not
  recreate a completed task, replenish its delivered-energy allowance or grant extra
  work/source/peak authority merely because the stock baseline changes. Genuine task/
  permission changes still require existing checked replacement/authority handling.
- Preserve unusable/unknown-state, disconnect/return, explicit fault, hardware-Off,
  source/permission revocation and protective-peak stops. A lower post-driving SoC
  must still replace stale retained high inventory, request recalculation and obey
  return reconciliation; continuity is not permission to execute old pre-trip work.
  Preserve the charging ledger, conservative overlap handling and no-double-credit
  rules. ESS and other independent functions remain independent.

Companion work package EV-A013 — running-task tail adjustments (implemented in4.6.12): the user wants routine post-update corrections
absorbed at the end of a running task instead of immediately changing current/power/
phases. Their clarified preference order is to shorten/extend the finish when constraints
allow; otherwise adjust power/phases in the tail, working backward only as far as
necessary. Moving the end alone is preferable to changing the tail's settings.
The goal is to keep the earlier accepted profile stable, without assuming constant
current throughout it. The user identifies the risk that deferring a large correction
can leave too little time before the deadline.
This broader replacement-planning policy is distinct from the established baseline-
revocation defect; do not silently implement it under that narrow correction.

Confirmed planning behavior: calculate the tail adjustment immediately
but execute the changed portion at the tail. First consider shortening/extending the finishing portion
within actual availability, source/peak permissions and deadline safeguards; continue
the accepted prefix while valid. Determine now whether the tail can absorb the
correction under normal constraints, including the existing cautious-PV contract.
Bring necessary changes forward when holding the profile would jeopardize required
service; do not wait until the tail to discover insufficient time. A sudden household
load/peak threat or source/fault/permission failure remains an immediate live-control
case, not a deferred tail adjustment. An already reached authorized endpoint still
stops immediately. If finishing-time changes cannot fit, prefer the smallest necessary
suffix of changed current/phase instructions; holding an earlier prefix cannot excuse
missing required service or violating availability/source/peak constraints. The user
confirmed that current adjustment must always be preferred over a phase switch for
running-task corrections. After finish-time-only adjustment, seek a feasible correction
within the current phase configuration, working backward through current changes as
needed. An earlier current-only change takes priority over a later phase switch; the
unchanged-prefix length and a cheaper phase-changing candidate cannot reverse that
priority. Consider a phase switch only when current-only adjustment cannot meet required
service within applicable hard constraints and permissions. This is a running-task
preference, not an absolute phase lock when the current phase cannot serve the task.
The user also permits earlier profile changes for a clearly better solar/cost opportunity,
even when a tail-first solution can meet the deadline. Routine small corrections
remain tail-first; feasibility is not the only permitted reason to change earlier.
Assess claimed benefit with the existing whole-system economic/source comparisons
on matching updated inputs, accounting for phase/restart delivery losses and existing
permissions. More PV sent to the EV alone does not establish a net benefit if it
displaces useful ESS/household supply. The user confirmed the existing shared0.02EUR
whole-plan comparison/cash envelope as the qualification for earlier economic changes:
retain tail-first if its checked outcomes are within that envelope of the feasible
earlier same-phase alternative; allow earlier current adjustment when they exceed it.
Compare matching updated inputs, required service and useful delivery, accounting for
terminal inventory/value rather than treating reduced delivered energy as a saving.
Use the existing reference/envelope once; do not reset or stack another0.02EUR per
candidate or update. Phase preservation takes priority over this economic exception.
No new allowance, fixed dwell/lock or enlarged permission is created. Exact model
representation and allocation of the existing bounded solve time are implementation
details; they must satisfy these contracts. Design agreement alone did not authorize implementation; the later scheduled request did.

Timeout fallback (user confirmed): if calculation ends without a checked replacement,
continue the existing accepted instructions only while they remain independently valid
against updated remaining work, goal/source/peak permissions and normal execution
expiry. Keep live peak protection and endpoint stops active. A calculation timeout
alone must not interrupt valid charging, authorize a phase switch or count as proof
that a same-phase correction is infeasible. This does not extend an old task's end,
renew authority or permit indefinite execution. Admit replacements only after normal
independent checks and guarded handover; invalid/expired instructions still stop under
existing rules. Keep the existing total calculation budget, including validation and
handover overhead; the offline sequential prototype is not the required integration.

Historical offline research (11November; preceding integrated implementation): six controlled synthetic cases and
an additional phase-preserving variant support finish-only and tail adjustments for
small corrections, while peak constraints and a material solar opportunity require
earlier changes. A larger deficit exposes a policy tradeoff: the latest tested suffix
uses a phase switch, whereas an earlier current-only change meets the same deadline.
The user subsequently confirmed that current adjustment always takes priority over a
phase switch, including when the current change must happen earlier. Conditioned
searches after the released planner took11.77–70.79s
in controlled cases; these are not integrated-stage benchmarks. Two full archive-derived
counterfactual updates found no accepted alternative in the remaining budget and retain
the baseline; their outcomes are inconclusive. See WORK_STATE for measured results,
quantity differences, audit evidence and limitations. The phase-priority requirement
above was subsequently implemented in4.6.12; no solve-budget increase or implementation
authorization follows from this experiment or design agreement.

Completion criteria for the narrow baseline-continuity correction:

1. Offline replay the incident's usable connected +66.6Wh correction through the
   observation/service, task controller and fake go-e actuator paths. No force-off,
   stop/start, spurious phase request or restarted sequencing timer may be caused
   solely by baseline5→6; keep the same valid one-phase work through recalculation.
   Preserve the raw incident/hash and label any reconstructed initial ledger/state.
2. Exercise corrections upward/downward below the active endpoint, corrections to/
   above completion, repeated old reports and successive genuine updates. Count
   delivery once, update remaining work and preserve task/goal/manual quantity bounds.
3. Verify replacement-plan admission/handover, pending start/ACK, asynchronous command
   generation, replan delay/failure and normal expiry. Continue only while current
   instructions remain independently usable; never extend authority indefinitely.
4. Retain the4.6.9 regression: retained50.1% versus actual17% after driving must correct
   stock and schedule the unmet50% goal, without continuing invalid pre-trip authority
   or double-crediting charger energy. Preserve A010 manual/recovery semantics and
   the authorized A011 UI interaction changes when integrated.
5. Confirm unavailable/stale progress or input, unknown return, disconnect, explicit
   fault, hardware-Off, revoked goal/source/conditional/peak permission and real peak
   danger still stop/curtail as required. Verify actual fake actuator calls, not only
   a positive computed command. Run existing proportionate release/integration checks.

EV-A013 scope and completion criteria (separate from narrow EV-A012):

1. Integrate finish-first, same-phase current-tail correction and necessary phase
   fallback into replacement planning/admission, preserving the accepted earlier
   profile where feasible. Evaluate future deadline feasibility now. An end-time
   extension needs a checked replacement; timeout cannot extend old execution authority.
2. Demonstrate the small-ahead, small-behind and tight-deadline outcomes with labelled
   offline fixtures. Verify earlier current adjustment takes priority over a later
   phase switch when both can serve the goal, and allow a necessary phase switch when
   same-phase delivery cannot meet required service under hard constraints. Distinguish
   certified infeasibility from unfinished search; timeout is not necessity evidence.
3. Exercise whole-system solar/cost exceptions on matching service/delivery with ESS
   enabled, the shared0.02EUR envelope, physical transition losses and current source/
   peak permissions. Verify both sides of the financial boundary and that repeated
   updates cannot accumulate extra allowance or bypass phase priority.
4. Preserve immediate load/quarter-peak protection, endpoint completion and invalid/
   revoked-authority stops. Verify guarded plan replacement through controller/fake
   actuator calls, including pending sequencing, failed/delayed calculation and expiry;
   no stop/start or phase timer reset solely because a valid plan was recalculated.
5. Compare the integrated approach against the released planner on multiple controlled
   cases and archived counterfactuals, including full joint ESS/EV cases. Record service,
   continuity, current/phase/restart counts, cost, independent audits and total runtime.
   Retain frozen evidence and inconclusive outcomes. Fit candidate search, independent
   validation and handover preparation inside the existing total budget; the research
   helper's sequential extra solves and slight120s overrun are not accepted behavior.
   Preserve the current horizon/resolution, physical guards and unrelated objectives.

Package split: EV-A012 fixes baseline-only execution revocation and its regressions;
EV-A013 implements the broader running-task planning preference above. They may be
implemented sequentially, with EV-A012 as the foundation. Agreement on requirements
alone did not authorize implementation; the user's subsequent explicit scheduled
implementation request authorizes both. No new policy question remains for these
scopes; routine implementation choices and offline verification remain work.

Narrow EV-A012 boundaries: offline fixtures/fake endpoints only; no planner redesign, new phase
preference/dwell, watchdog relaxation, solve-budget increase, retry/reboot feature,
notification-policy redesign, live HA/database access, real notifications, hardware
operation or installation deployment. Keep frozen snapshots/results and independent
audits intact. Implementation follows EV-A011 integration/release order and preserves
latest concurrent shared drafts. EV-A013 adds only the explicitly specified running-task
planning/admission preference; the other exclusions also apply to it. The user declined
the original premature handoff and has since finalized the policy through discussion.
The subsequent scheduled implementation request authorizes handoff/start of both
packages in the registered implementation chat at the agreed time; implemented in4.6.12.

Implementation contract (4.6.12): usable connected baseline changes increment the
input revision and request recalculation without revoking EV execution. Unknown state,
return/disconnect and explicit permission changes retain their existing invalidations.
Controller completion is retained as task evidence, including across restart; lower
stock cannot revive its old quantity, conditional advance or phase preparation. A
distinct future task already in the accepted plan retains its own normal authority.
Completed work supplies no positive frozen commitment to a replacement calculation.

The frozen execution context carries the full accepted integer-current profile and
its partial boundaries, task/goal endpoint, deadline, current phase and updated finish
event. Required, optional and economic references first use the current phase family;
unfinished same-phase/ESS-support searches never establish phase necessity. The
replacement stage checks finish-only, then bounded suffixes of current adjustments,
using complete joint source/ESS/household models and independent arithmetic checks.
The cautious deadline witness also preserves phase unless a global same-phase
required-service model is infeasible; admission checks its scope and proof identity.

An earlier same-phase comparison uses matching required service and useful EV stock,
with whole-plan cash and terminal inventory value. A quantity-preserving current seed
only guides the search and must pass the full joint model/audit. One task-keyed ledger
carries spent comparison/cash tolerance through replacement and thin handover sources;
retained future premium is revalued, not purchased again. Candidate count and repeated
updates never renew EUR0.02. A running plan from an older release without that ledger
conservatively treats the pre-existing envelope as already spent. No allowance is
refunded. Search, model construction, audits and handover preparation share the existing
wall deadline. Failure/timeout returns no replacement; prior instructions keep only
their independently valid remaining quantity, permissions and existing expiry.

### Shared progress warnings and independent grid projection (EV-A009, 4.6.8)

On9November2026 the user requested one implementation work package for the two
post-A008 dashboard problems and a handoff delayed by1hour10minutes. The reported
installation incident cleared after the user mapped eto and restarted: both the
warnings and missing quarter-end marker recovered. Implemented in4.6.8 after the scheduled handoff; it does not change charging/control policy.

**Shared progress warning:** present one concise actionable warning for a common
EV-progress fault, rather than repeating it for every dependent goal across the
seven-day horizon. Provide an expandable affected-goal list with goal identity,
title and deadline, ordered by deadline; recurring daily titles must be distinguishable.
Group by the actual shared cause, not by matching prose or title. Distinguish an
unmapped/unavailable total-energy sensor, a stalled counter and genuine post-trip
reconciliation, using available source evidence. Show the appropriate recovery action;
do not label generic progress loss Awaiting measured reconnection. Preserve distinct
goal shortfalls, peak approval requests, planning failures and deadline-margin warnings.
Use current progress evidence to withdraw/recover the shared operational warning
without waiting for an expensive replan; do not imply pending goal results have been
recalculated or that their requirements are met. Keep the summary compact, with
technical source evidence in details and applicable actual HA sensor actions.
No new notifications or changes to notification grouping/peak authority are included.

**Independent grid display:** keep valid measured quarter data in the existing Grid
box, including true zero, independent of EV availability. Assess the accepted grid
forecast and quarter-end marker against usable executable instructions and resource
authority, rather than rejecting the entire display solely because ev_plan_valid is
false. In particular, a current accepted plan with EV disabled and valid household/ESS
flows can support the projection. Expose any resource validity evidence needed by the
display explicitly; do not infer ESS validity from EV validity. Preserve measured
quarter prefix plus remaining gross imports, interval coverage, forecast expiry,
monthly running maximum and month reset. Never plot revoked EV/ESS/conditional work,
or silently remove a resource flow and assume the joint remaining flows still balance.
If no credible executable grid forecast is available, retain the measured value and
history and omit the prediction with a concise reason in the existing availability
hint/details. Do not invent a live-load extrapolation fallback, economic repair or
new solver/control policy. Preserve the approved red long dashes, line weight, monthly
label, quarter shading, marker, clickable sensor and absence of an extra panel.

Acceptance: native and standalone dashboards at desktop/mobile widths; missing eto
with several daily/trip goals produces one shared warning with complete affected-goal
details; revisions/replans do not duplicate it; recovery removes it, including while
replanning is pending. Cover counter failure/stall, true unknown return and unrelated
approval/shortfall coexistence. Verify the quarter value/marker with EV progress lost
but an independently usable grid plan, and with genuinely invalid resource authority,
expired forecasts, incomplete coverage, missing/zero meter values and quarter/month
boundaries. Retain EV-A008 progress/watchdog and ESS independence, existing notification
behavior and all source/quantity/peak/fault guards. Use fake/local endpoints only and
complete the existing proportionate release checks. Integrate latest main in version
order, preserving concurrent shared documentation and appliance work. No live access,
real notification, hardware operation or installation deployment is authorized.

Implementation contracts in4.6.8:

- `Observation.ev_progress` exposes structured current cause/source evidence; its
  existing watchdog and reconciliation behavior remain unchanged. `display_issues`
  groups current operational dependency warnings, while persisted `issues` and
  notification processing retain their original goal/revision identities. A recovered
  source withdraws the shared warning immediately; frozen goal results remain unchanged
  and blocked result labels await recalculation. Affected goals use current identities,
  revisions, titles and deadlines rather than prose matching.
- `plan_authority` exposes EV, ESS and conditional validity independently. The grid
  display checks every used resource in each complete joint interval. A revoked
  resource makes that interval unavailable; it is never removed from the power balance.
  Missing resource trajectories or authority fail closed. Known idle appliance demand
  remains household demand; controlled profiles need matching executable run evidence.
- The display follows whole prior instructions during admission handover and intersects
  inherited authority. An active certified cautious execution uses its own audited
  flows/context through its deadline, with later coverage explicitly unavailable.
  Current-quarter and monthly predictions retain gross imports, measured prefix,
  partial intervals and existing expiry/month boundaries. A usable prefix can remain
  visible up to a later revoked/uncovered interval. Measured quarter and history remain
  available independently. There is no live-load fallback or economic/control repair.

### Live peak protection priority (EV-A004, 4.6.1)

When an unexpected load change threatens the authorized quarter-hour peak, first
reduce EV charging by the amount needed and pause it if reduction is insufficient.
If the projected peak still exceeds the limit with EV charging paused, use
available ESS discharge within physical and safety limits. The current quarter
takes priority over a later forecast peak, so use energy reserved for that later
peak as needed. Base these decisions on the projected quarter average, including
metered energy already imported. Issue the protective actions promptly if both
are needed.

Project remaining quarter consumption using fresh measured load and actual EV/ESS
response, the measured P1 prefix and the time left. Account for sustained demand
above forecast, battery discharge availability and actuator response delay. A
forecast load decrease or an unconfirmed reduction command cannot by itself fund
extra charging headroom. These protections apply during recalculation as well.
Reduce current without a stop when the supported range permits. Pause when the
necessary reduction is below minimum charging power. Ordinary source, permission,
freshness, fault and generation guards remain authoritative.

EV-A004 completion requires deterministic offline cases with exact quarter energy
and fake actuator feedback. Cover sustained unexpected load with empty ESS, usable
ESS with a future-peak reserve, a spike near quarter end, delayed EV reduction,
meter-read delays, quarter reset and a legitimate permitted short pulse. Check
that controlled charging adds no avoidable excess when physical curtailment is
still possible. Attribute an unavoidable remainder explicitly when the household
alone exceeds the available grid and battery capacity. Verify 3,500 W automatic
permission, reuse of an incurred higher peak and approval for a higher proposed
limit. Link actual measured increases to EV-A002 notifications.

### Running EV sessions and replacement plans (EV-A003, 4.6.1)

Continue an active EV session while authorized charging work remains and live
source, peak and safety limits permit it. A measured state of charge ahead of
the forecast trajectory is irrelevant to the decision to interrupt charging.
Use the active task's authorized target or quantity, source scope and live guards
to decide when to stop. A later unrelated requirement does not extend that task's
authority.

A materially better plan may interrupt an active EV session. If a replacement
would stop an active session and restart it within 15 minutes, check whether
continued charging, including at a lower permitted current, can achieve the same
required outcome within the applicable limits. Prefer that continuation when it
can. Live protection may still pause immediately. Preserve the established
preference to deliver required grid charging earlier when waiting offers no
real benefit. Revisit how to express that preference under ARCH-026.

Evaluate continuation alternatives inside the frozen-snapshot planning process.
Keep the original admission checks and independent live control. The replacement
comparison uses the same required outcomes, optional benefit, shared financial
allowance and source/peak constraints. A valid checked continuation remains a
candidate on timeout. Report an unfinished comparison accurately.

EV-A003 completion requires the reproduced SoC-step case to continue charging
below its task target, plus stops at the task target, source loss, a genuine peak
threat and revoked authority. Verify an unchanged command throughout a full
recalculation, continuation through an equivalent replacement, the 15-minute
stop/restart alternative and a justified PV-related interruption. Exercise active
holds and partial slots with fake charger acknowledgements and existing restart
timers. Archive the stop reason and plan identity so execution gaps can be traced.

### EV planning candidates and deadline safeguard (EV-A005 / ARCH-026, 4.6.1)

For the next required EV deadline, the initial search should consider all usable
forecast PV windows before that deadline while the EV is expected to be connected.
Exclude known away or unplugged periods from the EV charging choices. Current
models already forbid charging in unavailable intervals. Evaluate omitting the
fixed EV charging choices from model construction while retaining battery energy
accounting, trip withdrawals and household and ESS decisions for those intervals.
Useful partial PV charging can justify a split between solar and necessary grid
charging. Use the full PV forecast for economic planning. Check deadline feasibility
with a 20% margin on the remaining usable PV. Waiting for solar is permitted while
enough charging capacity remains under the authorized peak and availability limits
to meet that cautious requirement. Bring required grid charging forward before
further waiting would make the cautious requirement infeasible. Use a continuous
session where feasible. When useful PV is absent, retain early required charging.

For deadline protection, apply the user's chosen 20% margin to the remaining
usable PV forecast. Credit 80% of the PV opportunity before the deadline while
the EV is available. Measured energy already delivered receives full credit.
Identify earlier grid charging justified by this safeguard against the cautious
feasibility calculation. Forecast economics continue to use the full PV forecast.
The physical and source audits must retain the distinction between the forecast
trajectory and the deadline safeguard when checking minimum necessary grid energy.

Produce a feasible fallback certificate for the next known requirement using the
cautious PV opportunity, supported currents/phases, home availability, held
commands, quarter import already consumed and authorized peak limits. Retain
intermediate deadlines and trip withdrawals. Known stored energy receives its
ordinary source-specific credit. Future PV is credited only when physically usable
before the deadline, after conversion losses and competing protected allocations.
Apply the 20% margin to that future usable opportunity. A total daily generation
estimate alone cannot establish feasibility. Store the fallback's activation and
required-progress conditions with the accepted task so live control can use them
within that task's authority. No optimizer is run in the fast loop.

Each nominal and cautious candidate must pass physical and source checks using its
own forecast context. Extra grid remains bounded by actual required charging in
that candidate's source ledger. Preserve the existing causal-deficit check against
the allocated sources. Nominal economics use the full forecast, including the
allocation of any PV beyond the fallback's needs. Keep the two forecast contexts
and their evidence inspectable.

If the normal forecast can meet a deadline within the permitted peak but the
20% cautious case cannot, retain that peak limit and warn that the margin cannot
be met. Send one mobile notice and show a persistent in-app warning for the
affected goal/deadline while unresolved. Forecast refreshes and solver IDs do not
repeat the notice. Clear the warning when the margin is restored or the goal is
fulfilled or removed. A nominal shortfall retains the existing best-effort and
peak-approval process. A timeout is an unverified assessment, not an infeasibility
proof. Preserve any valid fallback already obtained.

Offer coherent charging candidates before the main optional search using the
planner's newly generated reference. For a grid-only next requirement, first
offer a feasible early continuous single-phase session where supported. Handle
held commands, fractional boundary intervals and exact delivered energy. A short
optional pass may keep that checked session fixed while all source and ESS
dispatch remains joint. Then allow the wider search and compare all retained
valid candidates using one shared economic/cash reference. Avoid rebasing the
allowance between attempts. A restriction that cannot supply a checked candidate
must release its options within the same global budget. Preserve useful PV splits.

Explore deriving EV energy bounds backward from deadlines, using the maximum
charge that can still be delivered while available. Also explore tighter current
and source bounds from physical capabilities, authorized quarter-hour import and
measured import already used in the first quarter. Bounds used to rule out a
choice must preserve every feasible outcome under the existing rules. Forecast
preferences can narrow an initial search and need an explicit widening path.

EV-A005 completion requires fresh snapshot replays covering grid-only
and mixed PV/grid requirements, trips, an active hold and partial slots. Verify
that waiting respects the cautious deadline, earlier grid charging has a recorded
justification, and a wider search retains a checked usable plan on timeout. Compare
continuity at equal delivered EV energy as well as the value of extra optional PV.
Use the existing seven-day, five-minute and 120-second limits and the shared cost
allowance. The implementation selects stage time shares from measured results.
Retain raw statuses, scope and unresolved search diagnostics. Use paired baselines
and report energy, cost, peak and starts together. The earlier matched-energy
comparison and its rejected rolling-cost candidate remain regressions. The
synthetic deadline-certificate study covers spare and tight post-PV capacity,
travel, no PV, held partial slots, known stored solar, physical infeasibility and
a margin-only shortfall. Complete this contract before replacing production stages.

Implementation contracts (4.6.1):

- `LivePeak` retains the greater of the valid P1 prefix and conservative measured
  integration, sustains measured household demand and credits confirmed ESS response.
  Unconfirmed EV reductions reserve the measurement-watchdog plus control-period
  allowance through the next-quarter tail. This is an engineering projection, not
  measured installation latency. EV cuts precede physical ESS support, including
  future-peak reserves. Command evidence identifies the task, plan and unavoidable remainder.
- `FastControl` retains the contiguous task endpoint, source and own deadline when
  physical response leaves energy undelivered. Later goals cannot extend its quantity.
  Forecast progress cannot pause it. Frozen replacement review tests a continued
  supported phase at equal boundary energy within the carried cash/economic allowance.
- `charging_candidates` offers a bounded phase-one grid reference before unrestricted
  optional search. Source/ESS choices stay joint; useful PV and travel retain wider
  choices. Backward stock floors use physical available capacity and withdrawals;
  relaxed-service diagnostics are excluded. Dense unavailable-slot indexing remains:
  explicit fixing produced identical presolved counts and no demonstrated gain.
- `deadline_guard` adds an explicit cautious source context. Separately conserved
  protected future household stock starts at zero, serves required household service
  and binding reserves, and cannot supply EV. Remaining future AC/DC PV receives80%
  credit once before conversion/storage. Initial known stock retains ordinary credit.
  Independent physical/source/causal audits check each candidate in its own context.
  Restricted prefix witnesses preserve later required stock and accepted appliance
  timing; only full joint infeasibility establishes a margin-only shortfall. A feasible
  alternative needing different accepted appliance timing remains unverified for execution.
  No-PV cases retain the checked nominal schedule.
- Bounded latest-start searches retain audited incumbents on timeout. Certificates
  store activation, progress, scope and reservations. `DeadlineExecution` uses measured
  progress without optimization or added authority; first activation requests one
  ordinary replan. Prior certified fallback survives an unverified refresh only with
  matching goal/capabilities/policy/appliance, fresh forecast and repeated audit.
- `DeadlineWarnings` persists proved margin failures and deduplicates delivery per
  goal/deadline/destination across refreshes/restarts, retries failures and clears
  restored, fulfilled or removed requirements. The shared warning shows the retained
  limit and notification state without an approval button. Nominal shortfalls retain
  existing approvals. Active-continuation and cautious-certificate time are reserved
  within the global120s budget; raw attempts and unresolved scope stay inspectable.

### Snapshot planning and live execution — accepted 28 October 2026

**Implemented in4.4.4.** This is the current contract. It supersedes the4.4.1
publication energy repair, fresh-stock revalidation and mismatch-only extra solves from
4.3.20–4.4.3. Historical decisions and release evidence remain labelled below.

The lifecycle is snapshot → calculate → validate against that snapshot → execute the
remaining schedule until a replacement is accepted. Validate required outcomes, source
accounting, grid-purchase causality, physical limits, permissions and economic comparisons
using the optimizer's frozen inputs and matching reference. Preserve those inputs,
results and validation evidence unchanged. A calculated schedule is a conditional forecast
for that moment, not a guarantee that subsequent readings will reproduce its trajectory.

Publication checks continued authority and usability: current requirement/configuration/
permission revisions, a usable time horizon, and the required input/connection/charger
health. Skip elapsed instructions and never repeat an elapsed withdrawal. Do not replace
the calculation's EV/ESS inventories with newer readings and rerun its energy-purchase,
required-outcome or economic proofs. A higher/lower battery reading or changed load/PV
alone must not reject publication or start a schedule-repair optimization. The4.4.1
energy-extension/reconciliation machinery is superseded; no new live remaining-grid-energy
budget is introduced as its replacement. Keep current admission observations separately
from the immutable calculation evidence. The accepted result retains its full original
interval grid and all original arrays/reservation indices. Fast control selects the
current interval by timestamp; it does not execute past intervals. Admission records
its time, snapshot/digest identity, actual observation, first usable interval and errors.
Current revision and physical balance/readback checks remain in the planning service.

Live control remains active throughout execution and replacement calculations. ESS
balances real demand/production within its physical and source limits. EV charging power
responds to fluctuating loads, PV, available quarter-hour headroom and existing charging
conditions. Current peak limits, battery bounds, source-specific reserves/permissions,
input freshness, connection, phase/readback and charger-fault protections remain binding.
A protective reduction or stop can suspend affected commands without declaring the
original mathematical schedule invalid. Basic ESS balancing remains independent of EV
instruction availability. No additional authority to buy optional grid energy is created.

Load/PV forecast mismatch, including large or sustained mismatch, and the resulting
deviation from predicted EV/ESS energy do not by themselves invalidate accepted work,
cancel an in-flight calculation or request an extra solve. Subsequent periodic calculations
use fresh measurements and any supported forecast corrections. Keep the existing periodic
cadence; this decision does not introduce a stricter start-to-start timing requirement.
Explicit goal/configuration/permission changes, connection and genuine safety/input-
availability events, manual recalculation and necessary failure recovery keep their
separate handling. Ordinary numerical mismatch must not be relabelled as such an event
to restore the superseded trigger indirectly.

Forecast/measurement drift is distinct from inconsistent measurements of the same physical
power balance. Missing, stale or mutually inconsistent critical inputs still invoke the
input-health safeguards described below. Forecast corrections may be prepared for the next
snapshot; preparing a correction alone does not revoke current authority or retarget the
accepted plan's forecast identity/permissions. Original forecast costs and readiness remain
labelled predictions; measured execution and later calculated schedules are separate evidence.

### Planned power in task details (4.5.1)

EV and ESS session dialogs show the frozen accepted interval powers as step curves,
clipped to the session bounds, including variable levels, valid zero-power pauses and
partial boundary intervals. EV uses AC input (PV + grid + solar ESS), distinct from
battery energy after losses. ESS uses the same AC display boundary as Overview:
AC charging minus AC discharge/inverter supply, positive charge and negative supply.
Direct DC solar charging is a separate series; it is never silently added to AC power.
The existing ESS energy label distinguishes energy to/from its battery.

Requirement details and the saved-goal editor show the shared EV power plan from the
calculation start through that saved deadline (bounded to the available horizon). They
do not derive a fictitious per-goal power allocation from session energy contributions.
The editor explicitly labels the saved requirement; unsaved edits have no new plan yet.
Require matching plan/goal revisions and current EV validity, or the existing matching
restored-plan identity/revision. Expired/outdated/missing profiles show an unavailable
message. Missing interval powers remain gaps, never interpolated or replaced with zero
or session-average power. Real zero-power plan intervals remain visible.

Charts use W and the installation timezone, with UTC offsets for repeated local hours.
A compact expandable Power levels table exposes exact interval boundaries and W values;
only equal adjacent complete levels merge. The shared native/standalone module is part
of the existing versioned session-details asset. No scheduling, control, source accounting
or appliance-task implementation is introduced by this display feature.

### Session energy explanations (4.4.6)

EV session details name the goals whose driving energy they supply and give the planned
kWh for each. Use a FIFO explanatory ledger on the frozen calculated trajectory:
consume initial battery energy first, then session deliveries in chronological order.
Energy enters a session's lot only as its intervals deliver it, including charging
losses; actual model withdrawals consume those lots. Attribute only matching in-horizon
trips. Simultaneous trips use stable ID order. This is a declared forecast accounting
convention, not measured electron tracing, a counterfactual optimization or a new control
reservation. Other charging sessions and pre-existing inventory are accounted for once.

Each session's driving allocations plus remaining known stored energy and unresolved
energy partition that session's delivered battery kWh. Retained stock can be an arrival
reserve, a SoC target or additional future energy; do not call all of it discretionary.
Unknown battery-state barriers end attribution of the surviving lots, marking that
quantity unresolved. Never infer the use or terminal value beyond unknown travel.

Track target support separately from energy consumption. At a checkpoint, the highest
simultaneous target explains the shared stock requirement; ties prefer explicit goals,
then priority and stable ID. Credit only the first target use of each surviving energy
portion. Equal later morning minima cannot each claim that same portion. A higher
threshold can claim an additional unclaimed portion, and later deliveries can help
subsequent targets without being credited backwards to an earlier deadline. Trip target
rows already fully explained by that trip's driving allocation are omitted. Any retained
reserve/extra target support remains explicit. Target rows overlap the driving/stored
partition; they are partial contributions, not a claim that an unmet requirement is
satisfied. Driving/target quantities must remain distinct and must never be added.

Session goal_ids now contain only these named contributions, ordered by deadline/ID.
From4.4.8, the normal EV dialog shows only title, time range, delivered battery kWh and
a compact Supports list (goal, date/time, contributed kWh). Target-only rows omit the
full target and repeated prose. When driving/target values coexist, use short labels;
combine same-goal values in one row without summing them. Do not show generic charging
reasons, accounting primers, no-driving paragraphs, retained-stock exposition or lengthy
caveats in the normal dialog. The full attribution metadata remains in the plan/export.
Unknown/legacy/no-named-goal cases use brief truthful fallbacks; never reconstruct the
old all-future-goals count.
The optimizer, frozen flows, live control, permissions and measured history are unchanged.

### Planning lifecycle and continuity

HiGHS runs in one spawned process; event-loop control normally ticks each second.
From4.3.14 each calculation owns a fresh terminable process. Manual Recalculate
replaces active work immediately: cancel the task, terminate/join the exact child
(kill if needed), then build a fresh snapshot and start the latest request. Process
launch and cleanup stay off the control event loop. Never overlap solvers or queue
full calculations. Bursts coalesce to the latest request. Material revision changes
also replace obsolete work; routine same-revision control requests while calculating
are ignored, so they cannot repeatedly restart a long solve. Five-minute idle refresh
remains. A manual request has its own identity and does not change the control revision
or revoke still-valid accepted instructions. Existing publication/permission checks
still apply. Canceled attempts record request/snapshot/replacement identities as
`planning_cancelled` events rather than publishing partial results or raising a
planning-failure notification. Shutdown reaps the active child; the parent watchdog
also remains.

`POST /api/replan` acknowledges with202 and the new request identity/activity. Compact
and full state expose requested/restarting/calculating/checking/waiting/ready/error,
request/start/finish timestamps, real solver stage and elapsed time. The shared native
and standalone UI immediately animates the button, then permits another restart once
the POST is acknowledged. A compact animated activity bar shows stage and elapsed time
across tabs, briefly confirms acceptance and exposes failed requests. It is indeterminate:
no completion percentage or ETA is inferred from the solver budget. Stage updates do
not redraw charts or replace selected text; reduced-motion preferences are respected.
An old state response cannot erase a newer manual request acknowledgement. Mutations
are never automatically retried by the browser.

One120s default wall budget
covers construction, reference/diagnostic/opportunity solves, polish and audits. Optional
refinements are skipped when unvalidated. Checked lower-peak warm starts are feasible
candidate schedules. From4.4.13 a warm candidate that passes all current model rows,
bounds and integrality is retained if a timed solve returns none or a worse objective;
normal final independent audits still gate publication. Raw solver status/bounds/gaps
remain in stages, with retained_starting_candidate identifying this fallback separately.
Its feasibility does not establish global optimality.
From4.3.11 seed grid allowances reset by installation-local billing month, matching
the model: current-month incurred peak is never permission in a later month. Every
seed still passes row/bound checks before HiGHS and every published trajectory passes
the independent validator. If the initial required-reference stage reaches its time
limit without a feasible candidate, one recovery solve on the same model/objective
uses the remaining global wall budget less2s reserved for validation (only when more
than2s remain), retaining
the checked warm start if available. No infeasibility claim, new permission, reduced
horizon or relaxed constraint follows from timeout. From4.4.13 solar refinement runs
before the normal optional search. In4.4.17 the initial allocation pass uses up to8s,
with up to6s (10% of remaining time) reserved for final solar allocation. After a feasible
required reference exists, reserve up to6s (6% of remaining time) for final continuity;
use up to24s/85% of what remains at that stage, after solar allocation/required timing
and before source certification. The economic stages retain their80% economic/20%
joint-continuity split. Within that operational share, use35% for the same window
procedure before an unrestricted joint search. The fast dispatch candidate avoids
repeated costly integer presolve; no extra upfront reserve starves economic/solar search.
Share time across pending fragmented windows, then revisit unfinished work once with
time saved by easier windows. Keep the original partition and accepted bounds across
both sweeps. Construction/audits count against
the existing global deadline. Reserve measured solver overrun as well as audit time;
an exhausted stage does not launch a nominally tiny solve, because presolve can cost
seconds. Requested bounds still apply before retaining a checked warm fallback. Raw
status stays time-limited and records skipped_budget. No reserve takes priority over finding the first feasible
required schedule. Exceptional100% probes use the unreserved remainder. A short budget
retains valid work and records unfinished review, without claiming unavoidable gaps.

Decision history lists status/reason/elapsed time for rejected attempts independently
of the last accepted plan's evidence. Its detail includes validity, all stages and
failure reason. A same-origin authenticated download of `GET /api/decisions/{id}?download=1`
returns full snapshot/result/digest/disposition with no-store attachment headers.
Download server JSON directly to preserve float representation/checksums; native HA
uses its discovered ingress base. Frozen CLI replay validates the exported top-level
digest as well as legacy result.input_digest. No full snapshot is added to state polls
or decision-list responses; opening/exporting a decision performs no hardware action.
Main economic stages use80% of their allowance to establish an economic reference
and20% for unrestricted joint continuity. ESS dispatch and source allocation remain
decisions; an arbitrary ESS incumbent cannot force EV gaps. Achieved required readiness
and selected EV quantity are preserved. From4.4.16 one general window procedure replaces
the next-work-only
single-session fallback. Partition every interval of the full horizon at local midnight
and availability changes, including empty/unavailable windows; merge midnight boundaries
crossed by an existing active session. Apply the same procedure on every forecast day
and at every inherited limit, including fulfilled/absent named goals. Each fragmented
window first offers compact integer-current alternatives:
keep irregular slots and group regular-slot ampere-hours from the first charging work.
Also try consolidation into the existing longest run, so a small earlier solar burst
need not anchor the whole session. From4.4.17 a fixed EV profile also fixes derived
start/phase/variation markers, removing redundant integer choices. First try a bounded
linear relaxation (up to2s/80% of the window share) with every source/ESS allocation
free. Restore only unpriced source-direction indicators from the actual powers and
canonical witness/permission bookkeeping. Change no physical flow or energy stock.
Accept only if the complete original integer candidate, original selected model,
cost/cash bounds and independent/rolling audits all pass. Fractional or incompatible
physical dispatch is rejected, never repaired. The relaxation's Optimal status alone
proves no executable result or global EV optimality. An Infeasible relaxation rules
out only that identical fixed profile, so skip its redundant integer solve and try the
next profile. A rejected relaxed point can seed the matching full integer solve;
this fixes no source choice and grants no authority. Only a newly model/audit-checked
integer result can replace the plan. Otherwise, if needed, retain the full integer compact search (up to6s/80% remaining window share), then wider alternatives. It is only a
checked candidate, never a forced schedule. Then try a fixed-phase one-session alternative
using65% of the remaining share.
If that fails, spend the remaining share minimizing transitions with flexible phase and
session count. Preserve exact selected energy even when an irregular departure interval
forces a separate tail; failure to reach one session must not prevent reducing many
avoidable gaps to a few sessions. Original phase/current/hold,
availability, health ceilings, required/exceptional authority, sources and permissions
remain hard. The unrestricted joint search remains available for pauses/phase changes.

Before final solar/continuity review, a bounded economic candidate (up to8s/half the
unreserved remainder) fixes the selected EV modes/current across the full horizon and
refines sources/ESS in the original joint model. This supplies an economical incumbent;
its temporary EV fixes stay in its copied model. Its Optimal status describes that
fixed-EV subproblem. Independent/model/rolling checks still gate adoption.

From4.4.17 the continuity candidate fixes only EV modes/current outside its target
window and the window's EV energy boundaries. The original ledger determines the
surrounding EV stocks; other EV sessions and selected quantity stay intact. Source
routing and ESS dispatch/inventories remain free across the entire horizon under the
original model. Measured initial stocks, source provenance, household balance, converter/
battery limits, availability, holds, phases, health ceilings, goals, peak permissions
and all original model rows remain hard. Preserve achieved required deadline/margin
readiness up to its target, including achieved parts of a shortfall; surplus can move.

Do not impose incumbent ESS stock values at midnight, freeze later source dispatch,
cap each window's imports to its incumbent, or add incumbent-monthly-peak ceilings.
Those choices are not requirements and can exclude continuous charging over tiny AC/DC
conversion-loss differences. Household imports may change when original source, peak,
economic/cash and independent rolling checks permit it. The shared0.02EUR envelope
covers the whole review and all retries, not individual windows. Preserve the established
required-grid timing preference and accepted per-window count/score improvements.
Compact fixed-current candidates minimize source economics because their physical EV
continuity score is already determined; broader candidates minimize operational score.
All work uses the same frozen snapshot and existing global budget; unfinished refinement
retains the valid selected plan. No runtime economic recheck or reschedule change.

The operational search has one0.02EUR comparison and cash envelope against its economic
reference; the constant-session and unrestricted passes share it. Selection between later
economic stages also retains this reference and favors continuity within the allowance,
so a tiny saving cannot discard a known continuous session or stack tolerances. Starts, actual
selected phase-setting changes and absolute charging-power variation have weights10,5,0.1.
Changing phase between two charging intervals also counts a restart (weight10), because
the real controller must stop/resume. The single-session search varies current and favors
low variation; it does not require the held current to persist for the entire task. Phase
setting persists through off intervals; stopping three-phase charging is not itself a
selector change. The initial selector and power are included, so switching away from the
current setting is priced from the first interval. These are internal search priorities,
not monetary wear charges. Each full-horizon sweep uses one carried0.02EUR comparison/
cash envelope shared across all windows, not per day. Repeated calls cannot rebase the
reference upward. Replacements pass narrow/original model rows/bounds/integers and
independent physical/source/permission/rolling audits. Later window work cannot worsen
previous window session counts or transition scores. Final source certification preserves
those per-window bounds and required-grid timing, plus overall score/economics; full
certificate-model checks precede adoption, so it cannot undo checked improvements.

Archive `continuity_review`: interval count, full ordered window coverage, before/after/
final session counts and every attempt's kind/phase/raw status/time. `coverage_complete`
means all intervals were accounted for; `unresolved_windows` counts unfinished windows.
`complete` is true only when that count is zero. A single valid fixed-phase session
resolves its window even if found in a timed solve. Otherwise a valid broad flexible
Optimal attempt on the current surrounding-plan revision establishes only bounded
completion (`no_improvement_found`), never global inevitability of gaps. Attempts carry
basis/result revisions so later EV changes cannot make an old proof appear current.

A failed packed/consolidated/single shortcut must not erase a broad timeout. Residual
timeouts/rejections, untried broader work and stale results remain unresolved. Preserve
raw timeout history in `had_timeouts`, and `improvement_retained` when a useful partial
improvement survives unfinished work. `candidate_infeasible` describes bounded failed
candidates, not a required pause; it alone does not complete the review. Rejections retain
bounded model/audit reasons. These diagnostics do not invalidate an executable plan or
create user warnings/notifications. Economic/operational optimality remains separately
scoped; live control is independent.

Selector auxiliary rows are added to operational searches and
source certificates; the pure economic reference omits this unpriced bookkeeping.
From4.4.9 a bounded earlier-required-charging preference resolves timing indifference
before the final grid certificate fixes quarter envelopes. It minimizes the energy-weighted
time of required direct-grid EV delivery on the same immutable snapshot. The selected
non-grid EV/PV/ESS/house dispatch, total direct-grid EV energy, terminal inventories,
monthly peaks and achieved service are preserved. Required readiness may improve;
economic/cash and continuity objectives cannot worsen (numerical tolerance only, with
no additional0.02EUR allowance). Original holds, availability, integer current/phase,
health ceilings, source and permission rows remain hard constraints. Whole grid-only
session profiles are first tried earlier as fully row/bound/integer-checked incumbents;
the bounded model can refine them without discarding a useful checked start on timeout.
A candidate replaces the selected result only after independent physical/source/permission
and applicable rolling checks. Timing-stage status is separate from economic optimality.
This is planning on frozen inputs, not a publication repair or live schedule check.

Optional searches use the checked reference-ceiling seed selection, rather than only
trying an automatic-ceiling seed that may violate their tighter peak envelope. Joint
continuity candidates also retain rolling opportunity checks before replacing the economic
candidate. Economic status/objective/bound/gap and each operational stage
remain separate evidence. Measured independent-validation time is reserved inside the
wall budget so the final solver stage leaves time for its audit. All candidates retain
independent physical/source/permission checks, rolling opportunity comparisons and
seven-day coverage.

Rejected publication produces a persisted, timestamped planning attention item outside
the permission list. One immediate retry is automatic; another rejection escalates to
attention_required and a deduplicated configured-phone notice. Further failed solves
update evidence without spawning an immediate retry loop or repeating delivered alerts.
Acceptance clears the item and records recovery. Measurement/goal revisions do not
reset an unresolved incident's retry budget or delivered-notice deduplication. Rejection
never creates a peak grant/request: frozen-snapshot validation, current authority/input-
health checks and physically useful diagnostics remain mandatory. Numerical drift alone
is not a publication failure. Accepted pending EV/ESS
permission proposals also receive deduplicated notices. Missing destinations are shown
as local-only; failed HA handoffs remain retryable. Publication errors appear in history
metadata/detail. Preserve the original calculated flows and the actual admission reason;
legacy publication_candidate fields remain labelled evidence of historical reconciliation
attempts. Prior valid instructions retain only their existing control authority.

Continuity is selected inside each original joint scheduling stage within the single
comparison/cash allowance described above. It cannot trade required outcomes for inventory.
Desired15-minute completion margin is visible, uncalibrated, and does not increase required
energy. Certification cannot worsen the selected transition score.

Fast control uses fresh measured powers and quarter energy, protects only source-specific
EV/house-peak reservations, balances brief dips with ESS, reduces current for sustained
loss, and bypasses smoothing for peak danger. It reserves remaining planned quarter
imports, allowing legitimate short pulses rather than imposing a false instantaneous
limit. DC capture is reserved. Excess PV first charges ESS; only residual may advance
existing valid EV work. Without a usable plan, basic ESS balancing remains permitted;
forecast-driven grid precharging does not.
Missing EV SoC holds EV instructions while validated shared HA states still support ESS.
The HA input-read watchdog defaults to 30 s since the last validated snapshot. Individual
entity report timestamps do not expire available states. The read watchdog and forecast
2 h limit are provisional engineering parameters.
Measurement loss stops new commands. Source and permission guards remain independent
of economic score. Generation is checked between asynchronous actuator writes.

Forecast correction can retain the existing evidence mechanism: a covered15-minute
window integrates household, AC PV and DC PV residuals. A changed net-AC/DC bias of at
least500W and0.1kWh can inform the next snapshot, with full measured correction over its
first30minutes and a fade to zero by one hour. Forecast estimates stay nonnegative;
raw observations and long-term learner/weather inputs remain unchanged. Coverage,
deduplication, read-gap resets and rebasing against a new issued forecast still prevent
rediscovering the same bias. Corrections still require fresh covered observations;
recovered excursions and read gaps clear or suppress them under the existing evidence
rules. This decision does not change correction formulas or evidence thresholds. These
are forecast-input rules, not reasons to launch a calculation or revoke accepted instructions. A correction's identity belongs to the new
snapshot; it cannot widen or transfer an accepted forecast-specific permission.

**Historical implementation, superseded by the accepted contract:**4.3.20–4.4.3 request
an extra solve for a changed sustained bias and for additional plan-relative inventory
loss beyond max(0.5kWh,1% EV capacity) or max(0.5kWh,2% ESS capacity). Some corrections
also invalidate ESS/conditional authority. Those mismatch-only triggers/invalidation
paths are not the updated design. Physical protection and explicit structural-event
handling remain; ordinary mismatch is handled by live control and periodic replanning.

Goal/permission/connection changes invalidate affected EV or ESS authority, increment
the generation and coalesce a new solve. Household balancing remains useful when an EV
goal disappears. Publication follows the snapshot validation/admission separation above;
normal measurement drift leaves the original validated schedule intact. While a new
schedule is calculated, remaining accepted instructions retain their existing authority
and live modulation, subject to all current protective guards. If a real admission or
calculation failure occurs, retain still-usable prior work and record its specific reason.
From4.4.11 startup can restore a compatible saved accepted schedule independently of
optimization. The existing persisted hardware-On request, usable measured EV/ESS state,
known connection/phase, advancing go-e readbacks and no latched/reported fault are required.
An accepted result carries execution-context format1, active typed-settings and persisted
requirements/permission identities, and a result checksum. Credentials are masked before
settings identity is calculated. Recovery verifies the matching accepted archive and input
checksum, successful original admission, current capabilities/policy, remaining horizon and
forecast age. Travel/away boundaries since the saved calculation require a new plan. This
checks instruction applicability; it does not repeat economics against live measurements.

A successful recovery restores EV/ESS/conditional authority and runtime context while
preserving every archived input, flow, reservation, original revision and admission record.
The resumed controller request seeds the next calculation's hold; startup dry-run zero
cannot manufacture a new off window. A different observed phase retains normal preparation.
Hardware enable reconciles before its queued protective dispatch can stop a recovered task;
otherwise the control loop retries only while startup readiness is pending. A structural
invalidation/explicit Off cancels the startup candidate permanently. Failed/missing history,
legacy metadata or changed context waits for a fresh calculation with a specific recovery
reason. Older releases need one fresh4.4.11 calculation to obtain the metadata; no speculative
migration reconstructs missing settings identity. Recovery state/plan/revision is a backend
projection for current EV session display, never browser command authority.

The shutdown ESS setpoint clear remains; EV stop is allowed only while EV hands-off is not selected. Continuing charging through offline
updates is separately deferred (ARCH-021) until an independent device-side bound is verified.
A new accepted plan replaces recovery atomically through the existing adoption transaction.
Restart withholds recorded authority until these fresh startup checks complete. Actuator failures remain explicit events; repeated
failure backs off and non-delivery latches EV stopping. A solver-parent watchdog prevents
orphan workers after service loss. None of this authorizes executing elapsed commands,
ignoring a genuine safety stop or bypassing a goal/permission revision.

### Ford Puma / go-e operating constraints

**Agreed16November2026.** Stop the exploratory test campaign. Use the following as
working constraints for this installation, assumed to operate consistently until
contradictory real-use evidence appears. These are accepted engineering assumptions,
not a claim that the fault's physical cause has been established. They are inputs to
control/planning design, not authorization to change the application or deploy it.

**Current commands.** Within the configured charger, vehicle and installation limits,
allow direct increases to the required current. While charging, reduce the current
setting by no more than1A per command, with at least5s between downward steps; use current-setting
readback to avoid skipped/unacknowledged steps becoming a larger reduction. A new
lower target continues this ramp rather than issuing an immediate multi-ampere drop.
The confirmed installation range tested was6–16A; direct6→16A increases passed.
Use the same rule for1p and3p. Current variation on3p is an explicitly accepted,
untested assumption; its separate validation is deferred until suitable PV conditions.
The3p6A limit in the experiments was a test power budget, not a production current cap.
An OFF/stop request, for any reason, may be issued immediately; no ramp to6A is a
prerequisite. Once force-stop and near-zero actual power are confirmed, current may
be changed directly within valid limits. This stopped-current freedom is the user's
16November clarification/accepted operating assumption, not a separately demonstrated
test result. For a current-only reduction, keep charging and use the ramp; do not
deliberately stop/change/restart as a shortcut. Stops remain available when requested,
for phase changes or for protection. Never delay a protective stop to finish a ramp.

**Phase transitions, either direction.** Use this ordered normal-control sequence:

1. Request force stop immediately. Confirm stopped permission/force state and near-zero actual
   power from current observations; a successful service call alone is insufficient.
2. Set the current to6A while confirmed stopped; the active-charging downward ramp
   does not apply. Confirm the current-setting readback before restart.
3. Remain continuously confirmed stopped for at least60s before issuing the phase-selector command.
   If the stopped condition is lost, do not treat the elapsed interval as completed.
4. Set the required fixed1p or3p mode while stopped and confirm selector readback.
   Selector acknowledgement is not proof that all electrical switching is complete.
5. Request force charging at6A, allow startup/ramp time and verify actual delivery.
   Subsequent current changes follow the current-command rule.

Keep go-e simulated unplugging disabled for this assumed operating setup. Comparisons
found no measurable timing benefit or clear reliability improvement from enabling it.
Do not add a separate simulated disconnect, charger reboot, longer pause, minimum
three-minute charging block or phase-switch preference solely from these tests.
Existing physical limits, phase preferences, execution authority and fault guards
continue to apply. The experimental three-minute blocks and approximately30s observed
restart latency are evidence, not newly imposed dwell/acknowledgement requirements.
Planning must represent the ramp and mandatory stopped interval, and distinguish
expected startup latency from delivered energy; use shared execution/timing contracts
for acknowledgements, supervision and measured progress.

**Delivery and diagnosis.** Charging permission, a selected phase, Ford's app/HA
charging label and absence of errors do not establish delivery. Verify measured
positive EV power and account for energy through the existing counter contract.
Preserve raw small negative power readings: in these traces they preceded successful
startup and are a useful startup clue, not delivered charging, an immediate fault,
or verified proof that contactors are closed. Persistent zero with charging permitted
is non-delivery to supervise even if Ford still reports charging. Retain bounded
delivery/fault supervision; accepting this operating envelope does not remove it.

**Evidence and limits.** User-operated tests15–16November2026 reproduced persistent
stops with larger current reductions, including2A/5s. One-amp reductions passed two
30-minute runs at30s intervals and one at5s intervals. The60s-stop phase-only sequence
had46 successful transitions and one failed3p start across five runs. Two later mixed
runs completed about119minutes with28/28 successful phase transitions,480 one-amp
reductions and48 direct6→16A increases, with no reported faults or sampled loss of
delivery after startup. Small negative startup readings appeared before all28 mixed
restarts. Five-second HA sampling cannot rule out shorter interruptions. The earlier
isolated failed start remains evidence requiring supervision, not an instruction to
keep repeating test runs before using the accepted assumptions.

Ford feedback can lag measured non-delivery or disagree with actual charging. The
connected integration is read-only: Ford-app stop/start and climate recovery remain
user actions. They recovered observed sessions but are not guaranteed/agent-authorized
recovery paths; climate has a remote-use limit, and stop/start disappears when Ford
reports a fault. No vehicle-command capability or automatic recovery is introduced.

<a id="pending-ev-a015--setpoint-driven-ev-actuator"></a>

### EV-A015 — setpoint-driven EV actuator

**Implemented in4.7.4.** See WORK_STATE.md and
its external checkpoint for current delivery evidence. No live installation validation.

**Authorized16November2026.** The user requested handoff to a fresh implementation
chat on GPT-6.1 Sol / medium. This authorizes this scoped work package, offline
verification and delivery under the standing release workflow. Deployment/live
operation and replacement-model research remain outside the authorization.
Base implementation on current main, including4.7.2 EV hands-off control and4.7.3
acknowledged-switch-state retention. Do not regress those independently delivered tasks.

**Outcome and interface.** All EnergyManager EV control paths submit desired state to
one guarded actuator instead of issuing a raw current/phase/force sequence. A target
describes charging versus OFF, a permitted fixed1p/3p phase and valid integer current
when charging, with the existing plan/goal/permission identity and expiry. Phase-only
preparation while stopped is supported without granting charging energy or starting
the car. Exact Python/API representation is a routine implementation choice.

Treat a valid end target that requires a transition, e.g.16A→6A or1p→3p, as accepted
pending work and execute the fastest permitted ordinary path. Do not reject it merely
because an immediate write would be invalid. Invalid final targets are different:
reject/report unsupported phases or out-of-range current; never round an insufficient
power request upward into extra unauthorized charging. Observed charger/vehicle/
installation limits and execution authority remain binding throughout the transition.

This task preserves existing control ownership and existing manual-action scope; it
does not introduce a persistent manual charging override. User-facing EV actions and
planner/controller requests share the guarded path. Existing fixed-phase buttons/API
must not retain a direct-selector bypass. Charger Auto mode is outside this fixed-phase
operating contract: do not expose it as a compliant EnergyManager actuator target or
silently map it to1p/3p. Disable/reject that action with a clear explanation. External
HA/go-e controls cannot be prevented by this application; observe/reconcile external
changes without claiming that they passed the guarded sequence.

**Execution behaviour.**

1. Implement the ordinary current, stop and stop-first phase paths from the single
   maintained operating contract. Current-only decreases remain live, increases can
   be direct, and all explicit/protective stops pre-empt pending transition work.
   A phase restart begins at6A; verify actual positive delivery before ordinary
   increases toward the live target, without inventing a fixed charging-duration hold.
2. Use acknowledged current readback as the starting setting for each live downward
   step. Keep at most the appropriate outstanding write for each controlled property;
   service-call success is not acknowledgement. At least5s separates downward writes,
   and the next step also waits for confirmation. Preserve that clock across repeated
   requests/plan generations; do not send multiple catch-up steps after a delayed tick.
3. Track the continuously confirmed stopped condition independently of target IDs.
   Count actual qualifying elapsed time, including a previously confirmed stop when
   still valid. Missing/stale/lost stop evidence cannot authorize the phase command.
   Set6A during the stopped period, not through an unnecessary pre-stop ramp.
4. Newer valid targets replace obsolete pending intent. A repeated identical target
   is idempotent; it does not restart a ramp, a60s wait or delivery supervision. Cancel
   superseded queued current/phase/start actions. If a hardware write is already in
   flight, reconcile fresh readback before proceeding toward the latest target.
   Never finish an obsolete phase change/start just because its old timer expired.
5. OFF cancels pending ordinary starts and can be sent immediately even without a
   current readback. Do not resume from an old positive target after a stop, goal
   completion, authority expiry, cancellation, fault or protective override. Recheck
   validity at every write and after awaits; an instruction still needs its original
   quantity/source/peak permission. A new SoC/plan identity alone is not a new stop.
6. EV hands-off/disabled control remains distinct from an OFF target: relinquishing
   control sends no EV write and cancels pending EV work, including timer callbacks.
   Preserve the existing master/shutdown policy and4.7.3 confirmed-control state
   retention. No EV target/transition blocks independent ESS control.
7. Drive progress from control/readback/timer events; a new planner result or repeated
   setpoint submission is not needed for each step. The independent fast control loop
   may recompute fresh guarded Commands on those events; no additional public
   submit-once/advance API or autonomous retry path is required. Do not sleep through waits or hold
   an actuator lock for5s/60s. Do not add arbitrary debouncing, minimum charging blocks,
   simulated unplugging, reboot, extra post-selector dwell or Ford-side commands.
   Retain applicable device-readiness, acknowledgement, restart and fault supervision
   under the shared contract, distinguishing mandatory phase stop from non-delivery.
   The obsolete10s phase preparation is not a substitute for60s confirmed stop; do not
   automatically append the legacy fixed30s post-selector hold. Actual device-busy/
   readiness and acknowledgement conditions still gate progress. Existing ordinary
   restart requirements may already be satisfied by the confirmed phase-stop period.
8. Reconstruct safe progress from fresh readings after restart or telemetry loss.
   Do not invent previous acknowledgements or stopped duration from an old target.
   Update existing acknowledgement/transition watchdog accounting for the accepted
   sequence; its mandatory60s wait is not a charging failure. Bounded existing
   delivery/fault handling remains; no new retry/recovery policy is introduced.
9. Expose desired target, confirmed setting/phase, transition stage, blocking reason
   and next eligible action time in the existing actuator diagnostics/state interface.
   Report accepted/pending/reached/blocked/fault separately; reached settings or charge
   permission are not proof of positive delivery. Preserve negative raw power samples
   and actual counter-based energy accounting.

**Planning compatibility.** Update the existing shared execution/timing/state adapter,
affected model/audit transition calculations and controller integration as necessary
to reflect the protocol now enforced. Planning cannot credit power through the60s
stop or instantaneous completion of a live multi-amp decrease. Use the same contract
as the proposed model requirements above; report any approximation explicitly and
independently check it. This is compatibility work, not a redesign of the released
optimization objectives, full horizon, permissions or multi-stage search pipeline.
The new model remains requirements work, not an additional implementation mandate.

**Starting points and scope.** Inspect `control.py`/`goe.py`, `service.py`,
`execution.py` and applicable model/validation timing users; inspect `web.py` and the
native/standalone fixed-phase action paths for raw writes. Reuse current readback,
generation/EV-epoch, hardware-switch and diagnostic contracts. A setpoint request
does not require new HA entities. Do not operate the installation, change configuration,
collect further hardware tests or create a new manual-control/recovery feature.

**Completion criteria and offline verification.** Use fake HA/device readings and
a controllable clock. Verify real requested write sequences and propagated timing/
energy, not just target-state values:

- Live16→6A produces acknowledged1A downward steps at least5s apart with no force-off;
 6→16A can be direct. A stopped16→6A setting change can be direct. No3p6A production
 cap is introduced;1p and3p follow their configured bounds and the accepted assumption.
- All explicit/protective stops are immediate from ramp, stopped wait, phase-write
 and startup states. A pure current reduction never inserts a stop/restart shortcut.
- Both phase directions stop first, use6A, forbid a selector write before60s of
 confirmed stop, require selector acknowledgement and restart at6A. Lost/stale stop
 evidence, missed current acknowledgement, delayed phase readback and non-delivery
 cannot silently advance the sequence; status and bounded supervision remain correct.
- Rapidly replaced/identical targets, delayed ticks, new plan IDs, goal completion,
 authority expiry, disconnection and restart cannot reset clocks, send stale starts
 or queue obsolete lower-current steps. Trace cancellation before and after writes.
- EV hands-off produces no EV writes through any request/timer/manual phase path;
 ESS dispatch remains responsive. Test master/shutdown and4.7.3 refresh-failure cases.
- All EnergyManager phase actions use the guarded target path; no direct-selector
 or Auto bypass remains. Invalid final targets never cause unintended charging or
 additional authority. Phase preparation while OFF never becomes a charging request.
- Shared planning/execution/audit fixtures agree on live ramps and stopped/startup
 intervals, including a phase transition straddling a5minute boundary and a stop from
 16A. Actual peak/source/quantity guards use transitional delivery, not just the target.
- Run focused existing control/go-e/execution/permission/frontend cases, then required
 integration/release checks under RUNBOOK.md. Record implemented/tested/live-unverified
 scope in WORK_STATE.md. Release/version assignment follows separate authorization.

### EV-specific hands-off control (4.7.2)

Work package requested on14November2026; the user subsequently authorized handoff to
V4.7 EV calendar implementation for scoped implementation. This is independent of the pending ordinary
retry package and replacement EV optimization model.

**Outcome and UI.** Replace the read-only Hardware control On/Off indicator in the
EV tab with a labelled switch using the Manual SoC switch's visual and interaction
pattern. It controls EV automation only. Off means EnergyManager observes the car and
charger but sends no commands to either. Switching off must leave the hardware exactly
as it is: no stop, current/phase/force change, simulated unplug or reboot. This enables
charging directly through the go-e controls while ESS automation continues.

**Authority and persistence.** The existing Overview hardware switch remains the
master permission; effective EV authority additionally requires this EV switch and
all existing execution guards. Turning the EV switch on cannot enable the master.
Persist the EV requested state in SQLite, separately from Manual SoC and installation
JSON. A missing EV preference defaults to on to preserve existing master-controlled
behavior; a saved off state survives restart and reconnect. Show requested and
effective state accurately when the master is off or readiness blocks execution.

Off is an unconditional EV write veto, including normal control, peak protection,
fault stops, recovery/reboots, phase-change sequencing, one-time EV UI actions,
master-off handling and application startup/shutdown. Continue ESS's existing master
switch and protective behavior. Do not route EV-off through the existing combined
stop operation. EnergyManager must not claim EV peak protection or deadline delivery
while it has no EV authority; the user controls the external charging session.

Revoke queued EV work at takeover and guard every subsequent service dispatch,
including each step after an await. A request already dispatched to HA cannot be
recalled: expose a pending transition until existing EV dispatch has settled, then
confirm hands-off. Do not claim this rolls back an already accepted hardware action.
Cancel internal pending retries/phase resumes without clearing persisted incidents,
goals, progress or manually supplied SoC. No hardware reset or compensating write.
Re-enabling evaluates current fresh observations and the then-valid plan through
existing safeguards; never replay a pre-takeover pending command.

**Observation and planning boundary.** Continue available telemetry, counter-derived
progress, history, fault observation and planning. Separate observed hardware faults
from automatic non-delivery supervision: an unexecuted plan is not an acknowledged
charging request and must not create retries, reboot attempts or false command-failure
incidents. Retain genuine existing incident evidence. Manual SoC remains independent.
Account for actual externally controlled EV consumption in live ESS/grid balancing;
do not credit hypothetical EV curtailment as an available actuator response. Existing
plans may remain visible as advisory intentions, clearly distinguished from applied
control. No MILP redesign, new scheduling policy or external-controller orchestration.

**Implementation starting points.** The existing EV heading is rendered by
`assets/ev-status.js`; reuse the accessible switch interaction from
`assets/manual-soc.js` across native and standalone views. Add persisted EV state and
an immediate validated API beside the existing master-control path in `hardware.py`,
`web.py` and `service.py`. Audit `GuardedActuator.write`, `apply_serial`, `stop` and
`reboot_ev` in `control.py`, plus direct EV service calls and fault/phase endpoints.
An early return around the whole actuator would incorrectly disable ESS. Update
SETTINGS.md's single-switch wording and the current master-authority contract when
implementing; this section defines the new exception to EV stop-on-master-off.

**Acceptance and scope.** Use deterministic fixtures and fake HA endpoints to prove:

1. Taking over during charging issues zero new EV writes and preserves settings;
   ESS setpoints can still change. Observations and actual energy accounting continue.
2. Off vetoes ordinary starts/stops, phase/current changes, protective/fault paths,
   UI EV actions and recovery/reboot paths. No stale phase-resume/retry escapes across
   an in-flight await; an already-dispatched request is reported honestly.
3. Master-off and shutdown while EV-off leave the EV untouched, while retaining ESS
   stop behavior. Restart restores EV-off before any possible EV write.
4. Re-enable requires master permission, fresh readings and current valid authority;
   fault/availability guards remain effective and old pending work is not replayed.
5. The switch works with keyboard/touch in native and standalone desktop/mobile views,
   survives refresh, handles API failure and distinguishes requested/effective state.
   Existing Manual SoC behavior and incident evidence remain intact.

This is a bounded UI/API/persistence and dispatch-guard patch, not a charger-error fix.
No live HA/database access, hardware experiment, deployment or automatic-retry changes
are authorized by this implementation assignment.

From4.7.3 the switch immediately renders the successful save response, including its
persisted application revision. A later refresh failure cannot restore an older switch
value; an in-flight read from before that acknowledgement cannot overwrite it. This
changes UI acknowledgement only, not hardware permission or dispatch behavior.

### EV charging supervision and incident recovery (4.3.2)

From4.4.10 persistent blocked charging requests escalate after120seconds. The existing
90second confirmed-non-delivery check and start/phase safeguards remain. Actual measured
power at/above100W ends the blocked non-delivery wait even if a status lags. A commanded
stop or lost connection resets that wait; it is not a fault merely to be intentionally off.
Changing ordinary/waiting status codes or current limits cannot restart the continuous
acknowledged-request/no-power window. A mixed-state120second failure cannot qualify
for reboot without the separate continuous90second healthy-delivery evidence.

Settings optionally maps ev_diagnostics.vehicle_charging to FordConnect Query's vehicle
charging-state sensor. Its2026.10.7 elvehcharging exposes raw Ford charge-display states,
including FAULT. It supplements go-e numeric diagnostics and measured power. A recently
successfully read HA value FAULT while connected immediately latches EV stopping without
charger reboot, including during recovery; it must clear before acknowledgement. The
current reported fault is conservatively honored even if unchanged. A configured source
that becomes unavailable cannot count as clearance of an incident carrying its fault.
The HA read/report
times do not prove a fresh physical vehicle observation: vehicle_observed_at remains
unknown. No Ford polling/refresh, remote vehicle command or automatic fault clearing is
added. Readings unavailable, unsupported or older than the sampler guard do not disable
ordinary EV/ESS control; the existing go-e/power safeguards remain. If the optional source
is configured, only a current recognized IN_PROGRESS read may supplement existing reboot
eligibility; unknown or blocked/reported-fault states cannot authorize a charger reboot.

Incident snapshots, sampled evidence and exports retain raw bounded vehicle state,
selected charging attributes and separate HA read/report times. The optional EV sidebar
row and native history link identify the actual mapped entity. No VIN/entity is hardcoded
or preselected. Configuration changes retain the usual save/restart requirement.

From4.3.15 the EV page shows a separate EnergyManager action strip, alongside the
charger's reported state and measured power. The read-only `charger.activity` API
projection exposes the active step, detail, server timestamp and actual timer deadline.
The strip highlights Stop → Settings → Wait → Start → Power, with a numeric countdown
and ring for the ordinary30second restart hold, continuous60second confirmed phase
stop, live5second current-step spacing and90second delivery check. Readback waits remain explicit.
Fault/blocked/disabled/idle states take priority where applicable. Normal action text
replaces the redundant generic verdict; fault/recovery/unavailable detail is retained.
The browser advances only the countdown each second, anchored to a new server activity
timestamp, without rebuilding the drawing or phase controls. Expiry waits for a new
controller update and never claims charging. Missing updates beyond the read watchdog
show controller status unavailable. Text selection and disposal stop local updates.
This display has no command authority and does not change charging checks or timing.

The configured actuator uses GoEReadings/GoEControl. The five-second sampler reads
mapped force/current/phase plus numeric `ev_status` (`car`), `charger_status`
(`modelStatus`), `charger_error` (`err`) and `heartbeat` (go-e `lmsc_delta`, seconds).
These four additional mappings gate EV only, as explicitly approved by the user;
missing mappings cannot disable otherwise valid ESS balancing. Settings stays editable
and shows numeric [CODE] labels. Translated text, invalid/unknown states and coarse
uptime are rejected. Integration2026.10.3 rounds `rbt` to whole hours; it is not a
heartbeat. Two distinct seconds-age samples establish device freshness; repeated HA
reads do not renew it. A30second sampler/device watchdog holds EV stopped. HA entity
change/report timestamps remain diagnostic and do not expire an otherwise steady state.

Current number min/max are intersected with configured capabilities. A changed usable
range updates runtime controller/snapshot capabilities, invalidates EV authority and
requests planning without rewriting JSON or raising the configured maximum. Disjoint
ranges fail the EV guard. Sampler frames retain actual limit evidence.

EV writes are staged across sampler frames, never sleeps under the control lock.
Current must match before forced start. Current-only increases and reductions do
not force a stop or start a settling interval. Pending writes require a later advancing device frame;
HA service acceptance alone is not a charger acknowledgement. Outstanding current/
selector writes are reconciled from fresh readback before a newer setting; OFF still
pre-empts a pending start immediately. Missing confirmation after30seconds escalates
without reboot. Generation, target, EV-epoch and expiry guards apply across each await.
From4.3.16 a submitted command is identified by its target setting and original
submission time, independently of later control revisions. A still-authorized
identical request continues awaiting the same advancing device readback, without
rewriting the setting, sending stop or resetting its30second confirmation deadline.
In particular, an unchanged start remains in start confirmation across revisions
instead of returning to stop/restart preparation. Different targets, explicit stop,
phase changes and existing input/fault guards still supersede it. Every actual write
retains the enabled/current-generation guard. If that guard revokes a write before
the HA service is called, restore the prior pending operation and timing metadata;
never await an acknowledgement for the unsent command. An unknown service response
retains the pending evidence, since the device may already have accepted the write.
Phase changes stop first, set6A while confirmed stopped and require60seconds of
continuous fresh force-off plus below100W evidence before selector dispatch. Lost or
stale stop evidence resets that clock. Selector readback and modelStatus22/23 readiness
still gate restart, without an appended fixed30second post-selector hold. Restart is
at6A; measured positive delivery gates increases. Ordinary same-phase restart retains
its30second confirmed-stop settling interval. Current-only decreases stay live in
acknowledged1A steps at least5seconds apart; direct increases/stopped settings remain
permitted. Newer targets replace queued intent without resetting confirmation clocks.
A stop supersedes an unconfirmed start. Fault/input/enabled/generation
guards remain effective during every wait; ESS keeps running. Delivery timing starts
after the start is acknowledged, not during settling. Initial/recovered control with
unknown stop duration waits conservatively. Phase sequencing times out after180s,
independently of non-delivery. The old `phase_dwell_seconds` field is optional,
hidden and ignored, retained only for old JSON/decision compatibility; the prior
default was600s, not900s. The separate persistent-wait escalation is120seconds from4.4.10.
Continuing power for30seconds after stop escalates. A disabled hardware stop is also
checked for30seconds in the incident worker; failure notifies without re-enabling or
issuing recovery writes. Every command still passes enabled/generation guards.

The delivery watchdog begins only after current/forced-start readback and an ordinary
charging state are confirmed. Car waiting/complete/idle and documented charger waits
pause it; persistent blockers escalate after120seconds without reboot. Unknown state
combinations also block recovery. All nonzero error codes and explicit error/overheat
states stop and escalate immediately, never reboot. The watchdog detects90seconds of
confirmed EV power request above100W while measured EV power stays below100W. This is
an EnergyManager delivery failure, not a confirmed go-e fault code. A persisted incident
records first suspected time, detection time, original command/observation, recovery
state, attempts and notification outcome. Incident history survives restart in SQLite.
The dashboard banner and report show local timestamps including seconds and UTC offset.

Settings optionally maps `actuators.ev_reboot` to a HA button; no installation ID is
hardcoded or preselected. Selecting it enables one automatic reboot only for healthy,
confirmed non-delivery. Failed commands, phase timeouts, reported errors, ordinary
blocking states and stale/unknown readings are ineligible. Eligibility is stored with
the incident and rechecked against current charger status before pressing; old pending
incidents without explicit eligibility cannot reboot after upgrade.
Without a mapping, keep EV stopped and escalate. Recovery requires enabled hardware
control, fresh validated connected EV/phase/SoC readings and power below100W. Under the
actuator generation guard, send stop, recheck permission, persist the attempt, then
press the button. A failed/unknown button response consumes the attempt. No network
retry or restart may replay it. A persisted30-minute cooldown also spans new incidents.

Wait60seconds after the attempt, then require an advancing device frame and input read at/after that
boundary before permitting a normal guarded charging trial. If inputs do not return
within180seconds, stop/escalate. Charging must be requested normally and fresh measured
power must exceed the threshold across at least10seconds of distinct readings to
confirm recovery. A repeated90-second non-delivery fault or five minutes without
verification leaves EV latched off. Disabling hardware revokes a pending reboot;
there are no long sleeps inside the actuator lock. ESS balancing remains available.
Restart during verification latches unresolved; restart during reboot wait retains the
single consumed attempt. Explicit acknowledgement requires fresh connected inputs,
and a cleared go-e error, records the user decision and invalidates EV authority for a new plan. It neither
reboots nor forces charging and does not reset the cooldown.

Unresolved incidents notify the existing selected phone target, deduplicated per
incident/destination. Failed notification delivery retries at60-second intervals,
independently of control. Without a target, evidence remains local and the UI says
phone not configured. A successful notify service means HA accepted the action, not
that physical phone receipt was confirmed. The agent uses fake endpoints only.

A separate five-second sampler records EV power/SoC/connection, forced phase selector,
charger force/current readbacks and optional `ev_diagnostics` status/error/allowed
entities. Store bounded state/unit/report metadata and explicit read errors, without
credentials or fabricated values. The four supervision mappings gate EV; other
diagnostic states do not grant authority. Status code meanings, entity units and write
semantics were checked against go-e APIv2 Connect2026.10.3 `select.py`, `number.py`,
`button.py`, coordinator/bridge, translations and manufacturer API key/HTTP documentation.
The integration catches some write errors and sends WebSocket commands asynchronously;
its `stop_charging` service can return to neutral after five minutes and is not used.
`GET /api/ev-incidents` lists the latest20 incidents. The incident endpoint reads
from five minutes before the recorded incident start through min(now,detection+10minutes),
so long waits include their initial command sequence. A missing start uses detection;
a start later than detection cannot discard the detection context. Reads use a separate
read-only worker connection, the event-time index, five-second scan budget and10,000-event
cap. A capped report flags truncation and states that only the first10,000 chronological
events are included; later events in the requested window are omitted.
The UI previews100 events and downloads the complete bounded JSON. Command intents,
successful service calls and observed states remain distinguishable. Added diagnostics
and exact incident timestamps cannot be reconstructed retroactively for older faults.
An initial event-time index may take time to create on a large archive; no deletion or
retention policy is introduced. No live HA/database/hardware/phone validation occurred.

Google Maps preparation was paused for the4.3.x fault-handling work. Its hash-verified
archive remains in the original checkout's ignored gpt/paused-maps-2026-10-25/ folder.
For V4.4, routing.py and test_routing.py were copied unchanged into the separate
codex/v4.4-google-maps worktree; archived documents were not restored. The implementation
is authorized for a scheduled start on25 October2026 at18:29 Europe/Brussels. See the
V4.4 scope above. The copied code has since been extended and connected to startup,
calendars and Settings. The later 4.4.0 release activates routing from a saved API key. No Maps activation was
included in4.3.x.

## Boundaries

The active EnergyManager application lives in the main project. Its fresh joint core replaces V3 under the
`energymanager` Python package and existing `energy_manager` add-on/image identity. V3
source/tests/dashboard were replaced; historical evidence remains in Git and labelled
reports. V3 installation options and database files are not automatically imported. V4
uses its own JSON configuration and SQLite file, with control disabled by default. Only
the selected configuration file is initialized when missing: add-on startup (including
demo mode) and standalone `--config` copy a bundled synthetic starter. The new single
hardware switch starts off and is the only control authority; legacy commissioning
flags and the old JSON control flag cannot enable it. Existing files, including
unfinished files, are preserved. Creation failures stop startup with the path and reason.
The Settings page edits that same JSON using typed controls and searchable entity
pickers. Discovery is read-only through the server-side Supervisor token, or the saved
standalone HA connection. Tokens and unknown configuration fields are not returned to
the editor. Validated edits preserve unknown fields, create a dated backup and replace
the file atomically; revision conflicts prevent overwriting concurrent edits. File I/O
runs outside the control event loop. Saving affects the next explicit restart, not the
active installation settings. The Overview hardware switch applies immediately and
persists in SQLite; turning it off revokes in-flight writes, stops EV charging only when its own switch permits writes, and clears
the ESS setpoint. Enabling checks saved/runtime settings, entity availability and fresh
critical measurements. Restart waits for these checks before resuming a saved on state.
Incomplete saved settings keep the editor available without planning or command authority.
HA connections are automatic; phone notifications use selected HA notify entities/actions.
See [SETTINGS.md](SETTINGS.md) for upgrade and control-state behavior. Local demo starts also initialize a missing file beside the database.
The add-on's app configuration mount is writable for initialization and editing. Only
amd64 packaging is declared. Deferred PV/storage expansion, market pricing, V2G, appliances, automatic
travel/external charging, learned policy, live deployment and historical retention
policy are outside this release. Live wiring, values and hardware timings remain
unverified and require the commissioning procedure in [RUNBOOK.md](RUNBOOK.md).


## HA availability and input-read watchdog

V5 stage 2 uses one authenticated, filtered HA WebSocket subscription for configured
live entities. The first state frame replaces the previous connection's cache. The
same connection delivers state changes and removals, and must answer a bounded heartbeat
even if entities stay quiet. A new connection starts without the old cache's authority.
Explicit current-state reads remain available for verification. Forecast refresh and
historical reads run independently of the subscription.

HA owns integration availability. EnergyManager validates entity presence, numbers, units
and physical consistency. Available unchanged values, including zero, remain usable.
The existing `policy.measurement_max_age_seconds` key bounds connection health and
continues to bound the age of a validated observation wherever required. `Observation.at`
is the time the app evaluated the shared cache. Individual readings carry their HA update
times and local receipt times. A phase, ramp or measured-response decision requires the
appropriate corroborating evidence even when the subscription is healthy.

Direct P1 import and quarter energy drive immediate protection. Preserve the meter's
conversion and quarter boundaries. A prior-quarter nonzero prefix cannot authorize
additional charging in a new quarter. P1 monthly peak reporting remains independent of
the combined household estimate. Use actual P1 evidence after an actuator change before
increasing EV charging on the basis of the change. On loss of a required ESS input with
the command path available, request a 0 W ESS AC target. Loss of the entire subscription
revokes the previous cache's commands and leaves the physical response unknown. The
configured actuator must implement an AC power target whose zero is idle. Installation
mapping and inverter fallback require separate live verification.

Relevant state updates, accepted plans and the control timer can trigger a control tick.
EV and ESS have independent serialized writers. Their queues keep the most recent
target and apply current authority at dispatch. Live power changes inform the next
planning snapshot. Structural changes such as EV reconnection can request a solve.
Appliance capture and derived history preserve elapsed time and gaps while retaining
the original HA measurements in Recorder under ARCH-029.

From4.3.18 finite EV power is a signed measurement: negative readings, including a
brief startup transient, do not reject the input snapshot, invalidate the plan or
request a stop merely because of their sign. Preserve the signed reading in actual
graphs and integrate signed net EV energy without dropping other powers' coverage.
This does not add planned EV discharge or change charger error/delivery supervision.
Other range, availability, unit and finite-number checks remain. Remaining negative
PV, separate grid import/export, quarter demand and monthly peak readings are rejected
at their mapped source. Input errors include the entity ID, bounded original HA state,
declared unit and UTC read time. Derived household errors list contributing readings
rather than assigning a multi-sensor balance failure to one sensor. Preserve their
HousePowerMismatch type and settling behavior. Domain-only invalid observations name
the failed field and value, including when no HA mapping exists.

From4.3.3 a derived household residual below−100W has a settling window equal to
measurement_max_age_seconds (normally30s), only after a validated observation existed.
The failed combination keeps the previous validated Observation.at and marks the
household quality as settling. EV charging pauses and ESS can still protect the
quarter using independent direct P1 and ESS inputs. The household learner skips the
unusable combination. The accepted plan/permission revisions
remain intact during a brief mismatch; planning waits and in-flight publication is
rejected until a validated balance returns. Record first mismatch time, raw input states
and recovery. The UI retains independently available values with an explicit inconsistent
household value. At the deadline or on startup without a prior valid observation, the
app reports that full inputs are unavailable. Missing required inputs revoke the
decisions that depend on them.
Recovery from a brief mismatch resumes the existing plan subject to every normal guard.

## Diagnostics and data export

### Planning dataset export (ARCH-030)

Implemented in **4.7.1** after the user's 13 November 2026 authorization.
The browser workflow replaces the proposed one-off CLI extraction route. It does not
select a scheduler architecture or authorize prototype work. Verification and operational
limits are in VERIFICATION.md and RUNBOOK.md; live installation behavior is unverified.

#### Outcome and user workflow

Add a top-level **Diagnostics** tab to both the standalone dashboard and the managed
native HA dashboard, using the shared UI implementation. The initial feature is
**Planning dataset**; existing EV diagnostics and decision/incident views need not move.
The user must be able to obtain the dataset entirely through the browser, without
SSH, Docker commands, filesystem paths or a database client.

1. **Check available history** starts a background coverage job. Show its stage and
   allow cancellation. Opening the tab or ordinary state polling must not start scans.
2. Show available dates, counts by data type/event kind and decision disposition,
   database size, coverage capture time and missing/unsupported data. Provide
   **Download coverage** as a small JSON file, independently of any dataset export.
3. Select a start and end in the installation timezone, shown beside the controls.
   Default to the latest seven days with recorded data, clipped to available history;
   the user can select a longer contiguous period or all available history. Clearly
   show the resolved start/end and duration. Handle ambiguous/nonexistent DST times
   explicitly. Use a half-open UTC interval [start,end) throughout the backend.
4. **Prepare dataset** starts one background export. Show stages such as Preparing,
   Reading history and Packaging; show record/byte progress when known, without an
   invented percentage or ETA. Offer Cancel. Reopening the tab restores job status.
5. When ready, show actual archive size, included dates and completeness warnings,
   then **Download dataset** as one ZIP file. Empty periods and failures have clear
   explanations and permit another selection. Do not silently shorten a request.

Coverage counts describe stored records, not continuity. Include compact daily counts
and observed gaps for measurement/observation series where timestamps permit them;
report the gap threshold and timestamp basis. Preserve missing/unknown values rather
than treating gaps as zero. Distinguish event recording time from body observation time.
Never infer a complete historical forecast archive from overwritten current state.

#### Dataset contract (format version 1)

Use a ZIP with UTF-8 JSON/JSONL members, streamed from disk. CSV is not the primary
format because observations, forecasts, execution context and decisions are nested.
Include these logical components; implementation may choose member naming consistently:

- `manifest.json`: format version, exporting application version, source SQLite schema
  fingerprint, installation timezone, requested UTC/local range, capture metadata,
  selection rules, per-member counts/ranges/SHA256, exclusions, validation failures
  and explicit completeness limitations. Exporting version is not assumed to be the
  version that produced historical records. Do not invent missing producer versions.
- `coverage.json`: compact inventory and selected-period coverage from the export's
  own consistent snapshot. The earlier UI coverage may differ as new data arrives;
  identify each capture separately.
- `events.jsonl`: observations, measurements, command intent, protective commands,
  actuator outcomes, planning lifecycle, goal changes, permissions, hardware-control
  changes and relevant EV progress/fault/recovery events. Retain source sequence,
  kind, recording timestamp and supported payload fields, including measurement
  timestamps, units, quality, source identity and actual command outcome where stored.
  Command intent must remain distinguishable from service success and physical delivery.
- Decision index and per-decision snapshot/result JSON: all stored dispositions in
  the selected recording-time interval, including rejected attempts. Preserve full
  input horizon, forecasts as used, goals, permissions, capabilities/policy, execution
  context, result, disposition, identity and original input digest. Support both old
  text and zlib archives. Retain original decoded JSON bytes for digest-bearing
  snapshots; do not round floats or rewrite their serialization. Verify the original
  digest and record corrupt/unsupported evidence as an explicit omission, not valid replay.
- Time-selected `load_samples` and `background_samples`, preserving native resolution,
  units, source and quality. Inventory other tables but exclude unrelated appliance
  recordings/configuration from this first planning export, stating those exclusions.
- Separately labelled **boundary context**: latest accepted decision before start,
  latest available pre-start observation/measurement context, and recorded goal,
  permission and execution changes needed to interpret the boundary. Include changes
  between that baseline and start, and follow referenced predecessor decisions when
  needed for retained execution profiles. Deduplicate by source identity. If no
  baseline exists, report that gap; do not substitute today's state for historical state.

Select events by recording time, additionally including measurements/observations
whose own valid observation time is in range even if recorded outside it. Deduplicate
and label this reason. Samples use their own timestamp; decision snapshots retain
their complete horizon, not a date-trimmed forecast. Invalid timestamps are counted
and reported. Boundary records are clearly outside the requested evaluation period.
Document these rules so a downstream reader can reproduce selection and ordering.

The archive is historical evidence, not a claim of complete counterfactual replay.
Report absent initial runtime state, unavailable forecast revisions, missing fields
and unresolved references. Do not reconstruct forecasts from future actuals, invent
measurements or impose historical EV/ESS stocks on alternative scheduling outcomes.

#### Consistency, execution and access

Use the SQLite online backup API through a separate read-only source connection to
obtain a consistent private temporary snapshot, then query/package that snapshot.
Do not initialize `Store` on the source, copy only the active main database file,
stop/restart the app, checkpoint/vacuum the live database or share its control-loop
connection. Capture timestamps bound the backup operation; do not claim that its
snapshot necessarily represents the instant the user clicked. Inspect the captured
schema and support known older records, reporting unsupported schemas explicitly.

Run backup, scans, decompression, hashing and compression outside the asyncio/control
loop, with bounded memory and incremental I/O. Use one shared active diagnostics job
at a time; duplicate/retried requests must not create competing jobs. Coverage is also
a job. Job status contains only compact metadata, never the dataset. Export does not
use a solver slot, request a replan or change operational state. Separate worker
execution alone is not proof of acceptable resource contention: verify under load.

Check temporary-disk headroom for the full snapshot plus output, including retained
artifacts, before starting; enforce a documented reserve while writing. Bound runtime
and work buffers, and make cancellation effective during backup, scans and packaging.
Choose and document engineering resource limits during implementation, without adding
user tuning controls. If space/time limits are exceeded, fail clearly and remove
partial files; never produce a silently truncated success. Keep completed artifacts
for24hours, show their expiry, and allow explicit removal of export artifacts only.
Protect active downloads from expiry cleanup. Clean failed/cancelled jobs immediately
and orphaned files after restart; report interrupted jobs rather than resuming blindly.

All job/status/coverage/download/cancel/delete routes must use the existing
same-origin/local-or-authenticated-ingress access boundary and native ingress-base
discovery. Use opaque job IDs, fixed managed temporary paths and no-store attachment
responses. Do not accept arbitrary file paths, SQL or database names from the browser.
The archive and intermediate snapshot stay private; only the filtered archive is
downloadable. No upload, import, restore or remote sharing is included.

Use an explicit export schema for event kinds/fields. Exclude credentials, tokens,
installation configuration files, raw external HTTP payloads and unrelated notification
content; do not dump the `state` table or unrestricted event bodies. Coverage lists
unknown/excluded kinds and counts. Review legacy free-text errors for embedded secrets.
Preserve planning-relevant identifiers, timestamps and numerical evidence rather than
claiming anonymization. If a historical decision contains sensitive unsupported content,
exclude it with an explicit reason; never redact a snapshot while presenting its old
digest as valid. Include a short UI note that datasets contain household operation data.

#### Implementation starting points and completion criteria

Current integration points: `web.py` owns access and decision-download routes;
`store.py` defines archive encoding and SQLite schema; `dashboard.py` and shared
dashboard assets own standalone/native navigation. Add a dedicated diagnostics/export
component rather than growing control-loop responsibilities. Concrete route names and
worker layout are implementation choices. Update the runbook with the browser-only
workflow, archive format, retention and limitations; record checks in VERIFICATION
and the task checkpoint. Follow the repository's code-writer and release instructions.

Complete when offline verification demonstrates:

- From either dashboard, Check history → select dates → Prepare → Download yields a
  usable archive; desktop/mobile layouts, cancellation, errors, reopening, expiry and
  native ingress download are exercised. No console step is required.
- Deterministic fixtures cover multiple days, all dispositions, compressed/legacy
  decisions, pre-window accepted context and mutations, forecast horizons, late/out-of-
  order events, gaps, empty periods, DST boundaries, corrupt records and absent context.
  Counts, selection, member hashes and original snapshot digests verify independently.
- A synthetic multi-day database with millions of events, concurrent writes and
  realistically sized decision archives yields consistent evidence without bulk memory
  loading. Record dataset/disk sizes, duration, peak memory, API responsiveness and
  control-tick delay with/without export. Fail the check if configured control cadence
  is missed because of diagnostics; do not claim installation performance from fixtures.
- Low disk, worker failure, restart, duplicate jobs, cancellation and simultaneous
  download/cleanup leave no corrupt ready artifact or unmanaged temporary files.
  Unauthorized access, path manipulation and planted secrets in current/legacy data
  are checked. Unknown schemas/kinds and omissions remain visible in coverage/manifest.
- Fake HA/actuator tests establish no export-induced commands, notifications, replans,
  source writes or authority changes, while existing control remains operational.
  Existing relevant backend/frontend and release checks pass.

Out of scope: Influx integration/migration (ARCH-029), a general database browser,
automatic recurring exports, new historical collection, scheduler changes, prototype
comparison, live installation verification and deployment. The13November2026 request
authorizes the registered chat to implement this package and deliver a ready release
under repository rules; it does not authorize these excluded activities.

#### Engineering limits and retained artifacts (4.7.1)

Diagnostics owns a separate worker, private read-only source connection and pinned read
transaction for SQLite online backup. This prevents continuous WAL writes from restarting
the capture indefinitely. Control/planning connections and operational authority are unchanged.
All selection, validation, omission, retention and browser contracts above apply.

One active job, 30-minute runtime, 32 MiB decoded-record limit, 256 KiB packaging buffers,
4 MiB SQLite page cache and a 256 MiB free-disk reserve bound the worker. Initial headroom
is three times main-database plus WAL bytes, plus that reserve; retained files already
consume reported free space. Expansion can exceed this estimate, so reserve checks continue
while backing up/scanning/packaging and fail with cleanup rather than truncate output.
Additional catalog bounds are 100,000 selected/referenced decisions, 1,000 event kinds,
2,000 omission categories, 36,600 daily buckets per series and 16 completed artifacts.
Exceeding a bound fails visibly; there is no automatic shortening or user tuning control.

Completed artifacts remain available for 24 hours, including across validated restart.
New jobs preserve earlier artifacts; the UI lists their downloads and removal controls.
Expiry cleanup runs every 30 seconds and skips active downloads; expired links reject
immediately. Incomplete/orphaned jobs are removed after restart and reported interrupted,
never resumed. Only filtered ZIP/coverage attachments are exposed, never private snapshots.
Daily counts use UTC dates and series gaps use valid own observation/sample timestamps
with a 300-second threshold; recording times remain separately preserved.

## Maintaining the architecture and continuing work

Keep this document current when an agreed requirement, formula, component contract or
implemented behavior changes. Record decision context in [DECISIONS.md](DECISIONS.md)
and deferred ideas in [BACKLOG.md](BACKLOG.md). Update the existing
[runbook](RUNBOOK.md), [settings contract](SETTINGS.md) and
[forecasting reference](FORECASTING.md) where their details change. Preserve original
verification evidence; keep new results in [VERIFICATION.md](VERIFICATION.md) and
meaningful progress in [WORK_STATE.md](WORK_STATE.md). Do not maintain a separate
version-specific handoff or another duplicate architecture specification.

A new chat starts by reading this document, the decision log and relevant supporting
references, then compares the latest checkpoint with actual files and Git state.
Project files carry the requirements; do not assume automatic access to another chat's
history. Local checkpoints and preserved former `gpt/` history now live in the
external development workspace described in RUNBOOK.md. A fresh clone must not
depend on those local files; current requirements remain in tracked documents.

Use the user's code-writer skill for application changes. Do not write code without
explicit user authorization; screenshots and questions alone are discussion. Once
scope is authorized, finish it and ask before unrelated changes. Preserve unrelated
working/staged changes and historical evidence. Use local fake endpoints for verification;
do not access live HA/databases, operate hardware, send real phone notices or deploy
without separate authorization. Offline verification is not physical commissioning.

The runbook contains environment setup, tests, builds, configured offline preview and
rollback procedures. The external prepared interpreter and development-output paths
are documented in RUNBOOK.md; `python tools/offline_e2e.py --serve` from
`energymanager/` provides a synthetic preview on localhost:8102 with a real seven-day
solve. Check current tests/package/CI rather than assuming an earlier release's results.

Include relevant documentation with the authorized implementation commit. Do not create
optional follow-up commits solely to record a successful release; use the ignored local
checkpoint and final reply for subsequent remote results. Do not buy/reset usage credits,
switch to paid API usage, promise automatic resumption or create an automation as a
workaround. On resumption reconcile the checkpoint against the workspace and continue.
