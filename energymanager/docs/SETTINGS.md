# Settings and hardware control

## EV calendar connection (4.7.0)

EV → Calendar connection manages the Google OAuth web client, exact public callback/
push URLs, authorization, dedicated writable EV calendar and visible read-only calendars.
Trips, recurrence, mappings, tombstones and queued edits live in the application database.
OAuth tokens/client secret remain server-side and are not returned by status/settings
downloads. Blank secret retains the saved value; changing client/callback requires
authorization again. Disconnect keeps local trips and Google events. Calendar switching
is rejected rather than silently migrating or duplicating records. See RUNBOOK.md.

Routes and Places use the existing Maps key; changing it permits required route retries
without restart. Required API access, permissions and billing are installation facts,
not established by saving the settings. Calendar uses separate OAuth authorization.
No live or paid validation probe is automatic.

## Manual EV reference (4.6.11)

Manual SoC is confirmed on the EV page, not an installation configuration override.
Enter an actual current reading and press Enter or leave the edited field to
confirm the existing next charging goal. Switching on alone grants no authority. It persists
only for that goal/revision/target/deadline, using the selected cumulative go-e meter
and configured charging efficiency. No age cutoff or automatic later-goal renewal
exists. Unplug/reset/source change requires confirmation again. Meter/fault/peak and
permission guards remain active. Changed valid vehicle readings automatically restore
normal stock; estimated/manual agreement is not required. See RUNBOOK.md for recovery.

## EV total energy and progress (4.6.6 / EV-A008)

In Measurements, select **go-e Total energy · eto**: the actual HA cumulative total
energy sensor, not Energy since connected. Declared Wh and kWh are accepted and
normalized; the entity name does not determine units. Save and restart. The mapping
is optional for ESS operation, but EV needs usable progress or a genuinely fresh
vehicle SoC. No installation entity ID is assumed.

The persisted baseline credits later positive counter differences once, using the
configured EV efficiency. Ordinary unplug/replug and application/plan IDs do not
reset it. Temporary counter gaps retain the reference; a continuous later reading
recovers the gap. A reset or changed source begins a new segment while retaining
credited energy, with unknown gap energy marked uncertain. A steady stopped counter
is valid; measured charging without advancing energy expires the existing watchdog.

Reported vehicle SoC and estimated charge are displayed separately. HA report/read
timestamps are diagnostic, not vehicle measurement timestamps. The optional
`vehicle_observed_at` attribute on the SoC sensor is used only when it contains an
actual vehicle sample timestamp; absent timing remains unknown. Every observed
return, including after unplanned driving, requires new stock evidence. Repeated old
values or counter advancement alone cannot reconcile stock after driving.

In4.6.9 a changed lower valid SoC without a physical timestamp can establish a new
stock baseline at the current usable total-energy counter. Unknown delivery overlap
through that read is omitted; only later increments are added. Credited delivery is
retained separately. A repeated unchanged value never rebases that stock again.
Fresh physical samples still use aligned counter evidence where available; otherwise
new lower/return stock retains explicit overlap uncertainty. Without sufficient
source evidence EV pauses with reconciliation required; ESS remains independent.
Stock changes request a new plan, rather than using prior high stock to meet a goal.

If neither progress source is usable, EV pauses after the existing measurement
watchdog, retaining its task and progress; ESS continues independently. Recovery
remains subject to source, quantity, peak, permission and charger-fault guards.
The EV page's collapsed Progress sources distinguishes reported stock, sample time,
meter read and estimated credited gain. Native counter history opens its actual
source; standalone explains history availability. There is no power-integration fallback.

## P1 grid energy (4.5.2)

Measurements has two new selectors: **P1 cumulative import energy** and **P1 cumulative
export energy**. Select Cumulative Active Import and Cumulative Active Export (the
combined registers, not tariff1/2). Wh/kWh are accepted. Save and restart. Existing
installations keep running with these fields empty, but their daily grid totals show
unavailable until mapped. Power sensors remain needed for live readings/control.

Today's total is the current counter minus its installation-local midnight reading
from HA history. HA recorder must include both sensors. Midnight baselines persist
locally for restarts. A missing/invalid counter or baseline withholds its own total;
there is no power-integration fallback. Counter decreases/reset changes are labelled
unavailable for that day. Other energy boxes retain their existing power integrations.


## Google Maps and journey routing (4.4.0)

Settings → Google Maps accepts a masked Routes API key. Save activates routing immediately;
there is no extra global enable switch or restart for a key change. Google validates the
credential on required route requests. A rejected key or unavailable route stays unresolved
and creates a warning. Blank preserves a saved key; replacement applies immediately; Clear
saved key + Save stops new requests. The saved value never returns to the browser. Private
configuration/backups contain it; write-only does not mean encrypted storage.

Settings → EV calendars has a Google Maps journeys checkbox beside each subscription.
Calendar configuration changes still require restart. Selected calendars route their venue
with the referee attendance policy: arrive one hour before start and leave two elapsed hours
after start, ignoring event end. Others retain labelled 50km/four-hour placeholders. Manual
journeys can enter a destination plus venue arrival/departure instead of distance/home times.
Each journey independently returns home. Refresh within seven days, daily, on event changes
and with EV → Journey routes → Refresh routes. No automatic venue chaining is included.

From4.4.3, an unresolved route shows its failure reason under EV → Journey routes:
access/key/API/billing checks, rate/quota limit, provider/connection/timeout, missing
home/destination, invalid response or timing. These are safe categories; no provider
body or credential is displayed. Clearing an external problem does not notify the app;
use Refresh routes to retry. A rejected refresh contributes no stale/guessed estimate.
Traffic-aware departure checks include one minute of slack while retaining the required
venue arrival deadline and the same maximum number of requests.

Edit / override corrects destination/attendance or sets explicit total distance and home
departure/return. Overrides survive source refresh; Return to automatic removes them. Source
cancellation/removal removes its request. Unresolved trips show a persistent warning and
one deduplicated notice to the selected phone target. Failed deliveries retry; without a
phone target, evidence stays local. Other valid goals continue with all ordinary guards.
Agent development/release verification uses synthetic services only; no installation
operation, actual key validation or real phone delivery is implied by release publication.

The HA app connects through the built-in Supervisor proxy automatically. Settings no
longer contains connection addresses, token-variable names, network permission choices,
a forecast URL or a notification webhook. The Commissioning group is removed.

## Configure the installation

Open EnergyManager Settings. Missing entity selections, generated placeholder IDs,
unavailable values, incompatible units and blank required numbers are highlighted
immediately. Zero remains a valid value where the field allows it. Entity subtitles
show the selected ID, state and unit; the explanatory paragraphs are removed.
You can clear an entity selection with its × button. A missing optional notification
destination is allowed. Other incomplete values cannot grant hardware authority.

Save keeps the same JSON configuration file, with an original-byte backup and conflict
checking. Installation changes apply after restart. Existing mappings, numbers and
unrelated/future fields are preserved. On an explicit save, retired commissioning,
webhook and forecast fields are removed; obsolete HA connection fields are removed
for the installed HA app. Reading or starting the app does not rewrite the file.

Incomplete physical settings keep the editor available. They do not produce a plan
or enable an actuator. Overview values are read independently: available values remain
visible when another input fails. Cached values carry a watchdog warning if HA reads stop;
unavailable values show dashes, and available solar components remain visible in the
subtitle. Actual charts use complete measured observations. Input errors name the entity
and failed check, original state/unit and UTC read time. Finite negative EV charging
power is accepted as a signed reading; its sign does not block hardware control.
EV SoC validation and other input checks remain. The hardware switch still requires
valid critical measurements.

From4.4.12 dashboard ESS power uses positive charging and negative discharge. Keep the
ESS input sensor's existing positive-discharge convention; its mapping label explicitly
says input power. The display converts the sign without changing control/house balance,
recorded evidence or sensor configuration. Direct DC solar charging is separate from
the displayed AC converter exchange.

The HA app's own Configuration tab still selects `demo` or `configured`. Demo mode
cannot operate hardware. Choose `configured` and restart to use installation inputs.

### ESS state-of-charge limits (V5 local integration)

ESS configuration distinguishes the automatic minimum SoC for planned dispatch
from the true lower SoC limit for P1 peak protection. Both settings are
percentages of configured ESS capacity. The true lower limit can equal the
automatic minimum to disable the separate reserve band. A reading below
either limit remains a valid measurement.

Existing configurations with a single kWh minimum retain the same effective
floor for both settings. On an explicit save, the editor stores the two
percentages. Lowering the true limit requires a settings change.

## EV charging supervision (4.3.2)

From4.3.13 the old Minimum phase dwell setting is removed. Its default was600seconds
(10minutes); existing JSON values are accepted but ignored. Automatic restarts instead
wait30seconds after a phase acknowledgement or confirmed stopped/low-power state.
Time already spent stopped counts. Current-only adjustments have no stop or hold.
No new setting or mapping is needed; the persistent-wait alarm is separate and now120seconds (4.4.10).

After updating, select these go-e APIv2 Connect entities under EV fault recovery:

| Field | go-e entity | Typical suffix before HA renaming |
|---|---|---|
| Car state [CODE] | Numeric car state | `car` |
| Status [CODE] | Numeric charging-logic status | `modelstatus` |
| Error [CODE] | Numeric error;0 means none | `err` |
| Last Status change age | Age in **seconds** | `lmsc_delta` |

The three raw [CODE] sensors may need enabling in HA's device entity list; integration
2026.10.3 disables them by default. Do not select their translated text counterparts
(`*_value`). The age sensor is enabled by default. **Time since boot** is unsuitable:
the integration rounds it to whole hours. Suffixes are guidance, never a hardcoded
device identity. Select your actual entities, save and restart.

These mappings gate EV control only. They remain optional for the overall settings so
ESS can operate while EV is paused. A status line explains what EV is waiting for.
Two advancing age readings establish freshness; repeated HA reads or entity change
timestamps alone do not prove fresh device data. The device/read watchdog is30seconds.
Planning uses the intersection of the current number's min/max and configured limits;
it never raises the configured maximum. Disjoint limits pause EV.

## EV fault recovery

In Settings → EV fault recovery, select the optional charger reboot **button**. This
opts into one automatic reboot after an eligible delivery fault; leave it blank to keep the EV
stopped and escalate immediately. No installation entity ID is built in. Select the
numeric EV/charger status/error entities above and optional charging permission.
Existing EV measurements and actuator states are collected without extra mappings.
Optionally select **Vehicle charging state · FordConnect** for the car's elvehcharging
sensor. Keep the numeric go-e Car state mapping too. No vehicle entity is preselected.
Save and restart to apply this mapping. A reported FAULT read from HA stops/latches EV
immediately, not after the waiting timeout, and prohibits charger reboot. Clear the
vehicle fault before acknowledging the incident. A configured sensor becoming unavailable
is not evidence that a previously reported fault cleared. Ordinary Ford paused/scheduled states
are not themselves explicit faults. Missing/unknown/stale optional telemetry leaves
normal power-based supervision active; it cannot authorize automatic charger reboot.
Only a current recognized IN_PROGRESS value can supplement the existing reboot guards.
Cloud telemetry may arrive late; HA read/report times are recorded separately and the
actual vehicle observation time remains unknown. Selected charging attributes appear
in incident evidence; the optional sidebar row opens this sensor's native HA history.
Choose the destination under Phone notifications, then save and restart.

The90second watchdog starts only after current/force readback confirms the request and
go-e reports a charging state. Normal car waits, minimum pauses and phase transitions
do not trigger it. Persistent blocking escalates after120seconds (4.4.10); command readbacks
have30second deadlines and phase sequencing has a bounded deadline. These blocked or
failed-command cases never permit reboot. All nonzero errors, unknown values and stale
data also prohibit it. This does not prove a charger defect. Recovery requires
hardware control enabled and fresh connected
EV inputs. It stops charging, records the attempt before pressing the button, waits
60seconds and verifies actual charging through normal control. An unsuccessful attempt
leaves EV stopped and sends a timestamped alert through HA. There is no repeat reboot
for that incident, including after restart; a30minute cross-incident cooldown also applies.

Open Incident details & logs or EV → EV fault history for timestamps and a JSON export
from five minutes before detection through up to ten minutes after it. Optional raw
states are sampled every five seconds after installation/configuration; older missing
states cannot be recovered. After diagnosis, Acknowledge clears the latch only with
fresh connected inputs and requests a new plan. It does not reboot or force charging.
“Sent to Home Assistant” confirms HA accepted the alert, not delivery to the phone.
A continuing power draw after a normal stop or an unconfirmed hardware-off stop is
also escalated. Switching off never re-enables hardware for verification or recovery.

## EV calendars (4.3.0)

In Settings → EV calendars, add a label and iCalendar subscription link for each feed.
HTTPS and webcal links are accepted (webcal uses HTTPS); use the link without sentence
punctuation. Save and restart in configured mode. Demo mode does not fetch calendars.
Links stay in your installation JSON/backups, so keep those files private. No calendar
login, Google account or HA calendar entity is needed for this first integration.

At startup, every four hours or via EV → Subscribed calendars → Sync calendars, the app
imports the next90days of timed occurrences. The EV calendar shows its normal168-hour
window. Calendars without routing use provisional50km **total** distance and a four-hour
away period beginning at event start. These placeholders participate in the existing
shared charging plan; they are not measured distances or Google estimates. Location,
source and placeholder status appear in the agenda/details. Routed calendars instead
use the Maps policy above and permit local overrides. Change source events in their
calendar; remove a link and restart to remove its managed journeys.

Changed events revise requirements and reset their old peak approval. Cancelled/deleted
events disappear after a successful refresh. Failed refreshes retain last-good items
with a warning and last-sync time; cached data is marked stale after eight hours.
All-day entries are skipped with a count because there is no departure time. Repeating
events, exceptions and timezones are supported; repetitions faster than daily are not.
Use at most20 distinct links. Enable Google Maps beside a subscription to use route distance/timing with a saved Routes API key.

## Power units

Power limits and entity-state previews are displayed in W. A 2.5 kW saved limit appears
as 2500 W; saving 3100 W writes 3.1 to the existing kW field. The capacity tariff is
displayed in EUR/W/month (a saved 4 EUR/kW/month appears as 0.004 EUR/W/month).
Energy, battery capacity and energy tariffs retain kWh units. These are display/input
conversions only: existing files need no migration, and unchanged numbers are preserved.

## Immediate hardware authority switches

Overview contains the master Hardware control switch. It applies immediately and saves
its requested state in the V4 SQLite database, without restarting or rewriting the
installation JSON. Planning and measurements continue while it is off.

On first upgrade to4.0.6 the new switch starts **off**. The old commissioning checkboxes
and JSON `policy.control_enabled` flag cannot enable it. Once explicitly enabled through
the new switch, later restarts wait for valid saved/runtime settings, mapped entities
and a recent validated HA input read before resuming. The switch can always revoke a pending
request. Settings that have been saved but not loaded still require their normal restart.

Enabling validates settings, checks entity availability/units and checks the last
validated input read against the HA read watchdog. A missing EV SoC or unknown phase reading can still pause EV independently
while fresh shared measurements permit ESS balancing. Existing planner permissions,
physical limits and conditional-purchase guards continue to apply.

Disabling revokes queued/in-flight ordinary writes, requests EV stop and clears the ESS
AC setpoint. The two stop operations are attempted independently; failure is reported
and never presented as a confirmed physical stop. If saving the off state fails, the
running controller still revokes authority and attempts the stop, and reports the
persistence failure. Restore storage/communication before relying on unattended restart.

## Phone notifications

The optional Phone notifications picker lists Home Assistant notify entities and
phone-specific notify actions, such as `notify.mobile_app_your_phone`. Select the device
by name or ID, save and restart. No webhook or manually copied credential is needed.

The stored `notification_target` is either null or an object with `id` and `kind`
(`entity` or `action`). Entity destinations use `notify.send_message` with an entity ID;
legacy phone actions use their own notify action. This supports both current
[HA notify entities](https://www.home-assistant.io/integrations/notify/) and
[Companion app phone actions](https://companion.home-assistant.io/docs/notifications/basic/).

From4.3.12, demonstrated EV/ESS peak permission requests and planning rejections that
persist after one automatic retry also use this destination. The attention item shows
whether HA accepted delivery, delivery is retrying, or only a local notice was recorded.
A rejection alone never creates an approval request or grants more peak allowance.

Existing informational peak-precharge notices use this destination. Material changes
are deduplicated, failed delivery remains retryable, and changing destinations does not
reuse an old destination's delivery record. Without a destination, notices remain in
local application evidence. Development delivery uses only local fake HA endpoints;
actual phone receipt and permissions remain unverified.

## Standalone tools and rollback

Outside the HA app, advanced tools can set `ENERGY_MANAGER_HA_URL`,
`ENERGY_MANAGER_HA_TOKEN` and `ENERGY_MANAGER_ALLOW_REMOTE` in their environment.
Legacy standalone connection settings remain readable for compatibility, outside the
GUI. Development fixtures use a local fake Supervisor resolver/token and fake services.

Before rollback, switch hardware control off and verify the physical stop/handover.
Keep the V4 database and configuration backups. Versions before4.0.6 do not use the new
SQLite switch key; they use the old JSON control/commissioning flags. Restore an
appropriately disabled earlier JSON backup and review those flags before starting an
earlier image. Automatic HA connection settings and phone notification destinations
also differ in earlier versions. No live deployment or rollback was performed here.


## HA availability and connection watchdog

Available HA states are accepted even when their values and report timestamps have not
changed for hours. There are no per-entity age limits or zero-value exceptions. HA is
responsible for marking devices/entities unavailable when device communication fails.
EnergyManager still rejects required unknown/unavailable states, failed reads, invalid
numbers/units and physically inconsistent values. A missing EV-only state can pause EV
independently while valid shared states continue to support ESS.

The Advanced setting **HA connection watchdog (seconds)** defaults to 30 s and retains
the existing JSON key `policy.measurement_max_age_seconds`. The app normally gets live
states over one HA WebSocket. A failed heartbeat clears its authority and Overview
indicates that live inputs are unavailable until HA supplies a new initial state. The
API retains HA state update times and app receipt times. Some decisions, such as
increasing charging after an inverter or charger change, also need new measured evidence.

Quarter-hour accounting still uses the configured meter conversion. An unchanged zero
can span many quarters without requiring a new entity timestamp. Check that the selected
ESS number is an AC power target that can express idle as 0 W. Forecast expiry remains
independent of HA connectivity.
A working HA request proves HA is reachable; correct physical-device outage detection
still depends on the underlying integrations and must be checked during commissioning.


## Appliance-profile settings (4.5.0)

The Appliances page owns dedicated washing-machine/dishwasher power mappings, idle/start
thresholds, idle completion timeouts and provisional Mazak average loads. These persist
in the existing database, isolated by demo/configured mode, and apply to the next armed
recording without restart. They do not modify installation JSON, enable hardware or
change EV/ESS settings. An active capture snapshots its source/settings and prevents
remapping until finished/discarded. Defaults 10 W / 15 idle minutes are provisional;
choose a timeout longer than quiet phases. HA W/kW sensor discovery is read-only;
unknown/unavailable values produce gaps, never zero. Actual sensor IDs remain to be
provided/configured. Library revision checks reject concurrent overwrites.


## Bosch profile collection mappings (4.5.5)

Appliances → Bosch dishwasher → Expand stores Bosch mappings immediately in the same
mode-isolated SQLite profile library as its dedicated power sensor; installation JSON
is unchanged and no restart is required. Use Load HA entities and map the actual selected
and active program selects separately. Operation plus active program and the dedicated
Refoss W/kW sensor enable automatic observation. Power, remote permissions, door, native
start delay (seconds), finish, progress and modifier mappings supply feedback/guards for
explicit manual controls. Missing mappings are explicit, and missing command guards block
that action. Configuration/recording never grants hardware authority. See RUNBOOK.md for
manual-action prerequisites; scheduling settings are reserved for M2.


## Bosch managed queue (4.5.7)

Ready/deadline, per-run peak choice and queue revision persist in the profile evidence
SQLite database for configured mode. They are run actions on Appliances, not global
preferences or native appliance timer settings. The existing explicit Bosch and Refoss
entity mappings remain required; there are no invented/default installation entities.
Hardware control remains a separate authority switch. No usable reviewed program curve
means no optimized scheduling; use Start now and record to collect one. Background
coverage and mapping provenance are reported in forecast status, using the seven-day
constant model described in FORECASTING.md.


### EV hands-off control (4.7.2)

The EV heading has a separate Hardware control switch, styled like Manual SoC.
Off retains observation, history, actual progress and advisory planning, but vetoes all
EV/car/charger writes, including stops, recovery, native phase actions, master-off and
shutdown. Charger settings stay untouched; ESS remains available under the master.
Actual external EV demand stays in ESS/grid balancing; curtailment is not assumed.

Requested state persists separately in SQLite; absent defaults on, saved off survives
restart. On cannot enable the master or bypass fresh inputs, valid authority or faults.
Pending dispatch settles before hands-off is confirmed; accepted HA writes cannot be
recalled. Cancel queued recovery/phase work without deleting incidents, goals, progress
or Manual SoC. Failed persistence is reported; restore storage before relying on restart.
