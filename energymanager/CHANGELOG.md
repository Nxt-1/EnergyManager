## 6.2.27 - Protect Google credentials and isolate diagnostics exports

- Google credentials migrate to encrypted local storage. Save the recovery key in Settings. Existing HA database settings and older backups stay unchanged.
- Dataset preparation and history analysis run separately from the controller. Large decisions no longer trigger repeated token scans of encoded planning data.

## 6.2.26 - Restart EV charging at the requested current

- After a phase change, EnergyManager sets the permitted current before enabling charging. The 60-second confirmed stop, 6 A preparation before switching, charger readiness checks and delivery monitoring stay in place.

## 6.2.25 - Confirm a continuous stop before changing EV phases

- The go-e phase selector and dashboard now use the same confirmed stop as the planner. If the charger or car contradicts the stop, the 60-second countdown starts over once the readings agree again. The two-second wait for a restart on the same phase stays unchanged.

## 6.2.24 - Check dishwasher starts and preserve recorded timing

- Before starting a scheduled dishwasher cycle, EnergyManager checks the remaining quarter-hour allowance, connection limit and finish deadline again. This also applies when the car is idle.
- Appliance recordings with fractional timestamps now keep their timing to the microsecond. The planner can use these profiles without you having to record the cycle again.

## 6.2.23 - Plan battery use after a refill

- When the battery starts just below its automatic minimum, EnergyManager can now plan to use energy stored later in the day. For example, a battery starting at 19% with a 20% minimum can supply an evening appliance after solar charging. The plan keeps 20% in reserve. The recovery threshold and live peak protection stay the same.

## 6.2.22 - Clear battery power when live readings stop

- If the Home Assistant live connection drops, EnergyManager now requests 0 W over HTTP. Charging and discharging commands remain blocked until live readings return. The inverter's own fallback still matters if Home Assistant is unreachable.

## 6.2.21 - Stop unnecessary battery discharge after a load drops

- Quarter-hour peak protection now accounts for power already going back to the grid. When an appliance switches off, EnergyManager releases the extra battery discharge as soon as the remaining demand fits the quarter's import budget.

## 6.2.20 - Fewer database reads during forecast refresh

- EnergyManager skips an unused read of 35 days of household measurements each time it rebuilds the forecast. The seven-day household estimate and five-minute sampling schedule stay the same. No settings changes are needed.

## 6.2.19 - Google Calendar owns EV drives

- EnergyManager plans drives from your selected Google EV calendar. Cancelling one occurrence of a recurring drive in Google removes it from the charging plan on the next successful refresh. Check that the drives you need are in Google before upgrading. Existing local-only drives are ignored.
- Drive edits go directly to Google and require a connection. During an outage, EnergyManager uses confirmed drives only for the dates covered by the last successful refresh. Daily and manual charging targets still work.
- Switching calendars copies nothing. Disconnecting removes drives from the plan and leaves your Google events intact. If only one leg of a referee trip was saved, use **Regenerate drives** to complete the pair.

## 6.2.18 - More ways to schedule charging and appliances

- EnergyManager can move, combine or split charging sessions while keeping useful parts of the week. It also tries charging around fixed appliance cycles and compares alternative appliance starts with the home battery and grid in the same calculation.
- In **Settings → Advanced**, you can change **Planning budget (seconds)** and **Worker processes** for the next configured calculation without restarting. Existing budgets are preserved. The default is four solver processes, limited by available CPUs. Choose one to run sequentially.
- Each calculation keeps one deadline and can finish early. Existing priorities, scoring weights, permissions and live power limits stay in effect.

## 6.2.17 - P1 quarter resets and EV charging continuity

- When the P1 counter resets early, EnergyManager keeps protecting the closing quarter and counts the new reading in the next quarter. Schedule times stay unchanged.
- While waiting for P1 confirmation, the go-e can maintain or lower its active current on the same phase. Starts and increases still need confirmed capacity. Peak and connection limits still apply at the full current setting.
- No settings changes are required.

## 6.2.16 - Measured charging power for the Ford Puma

- Charging plans now use the power measured on the Puma and go-e at each setting from 6 to 16 A on one or three phases. At 1 phase and 6 A, for example, the planner expects 1,165.7 W. It can allow more time or choose a higher setting to meet a deadline.
- The calibration applies automatically at 230 V. Charging efficiency, metered progress, current limits and live peak protection stay unchanged.
- Upgrading from a version before 6.2.15 also brings the PostgreSQL requirement described below.

## 6.2.15 - PostgreSQL and database recovery

- EnergyManager now uses PostgreSQL throughout. Existing PostgreSQL installations keep their schema and data. Before upgrading from a file database, preserve a backup and prepare PostgreSQL. This release does not import or delete old files.
- If the connection fails, you can still open Settings, see the database error and choose **Retry connection**. Planning and hardware control stop. After recovery, check the installation and turn the master switch on manually.
- Demo mode uses a separate **Demo PostgreSQL connection string** and database. The InfluxDB add-on and its publication workflow have been removed from this repository. Installed add-ons and historical data are untouched.

## 6.2.14 - Keep battery output steady between P1 readings

- EnergyManager now pairs each P1 power reading with the inverter output at that time. A delayed grid reading can no longer make ordinary battery support increase repeatedly for the same household demand.
- No settings changes are needed. Peak protection remains independent.

## 6.2.13 - Faster daily energy totals

- Overview updates today's Solar, House, ESS and EV totals from recent readings. After a restart, it rebuilds the totals in smaller steps.
- A missing reading only affects totals that depend on it. The ◐ mark shows which rows are incomplete.
- If an update fails, the last totals stay visible. Hover over the row to see when the readings stopped. Updates retry automatically.

## 6.2.12 - Washing machine ready alerts

- EnergyManager sends one phone alert when the readings indicate that your laundry is ready, usually about three minutes after the final spin. This works even if you didn't arm a recording.
- Recorded washes still complete their full checks. Unarmed washes leave program averages and planning unchanged.
- No settings changes are needed if the washer power sensor and phone destination are already configured. Missing readings or overlapping dryer use can prevent detection.

## 6.2.11 - Reuse home coordinates for trip routing

- Trips to and from Home use the live Home Assistant coordinates once available. A failed extra lookup can no longer interrupt routing when the live coordinates are valid.
- While the live feed starts, the calendar can still request the coordinates directly. No settings changes are required.

## 6.2.10 - Local dates and times across the dashboard

- The dishwasher shows its expected finish as a local clock time, such as 11:56.
- Both dashboards use 24-hour time and day-first dates. Time ranges show the date once when both ends fall on the same day. Individual readings and fault records retain seconds.
- Saved schedules and diagnostic downloads keep their original timestamps. No settings changes are required.

## 6.2.9 - Enable hardware control without scanning Home Assistant

- Master control can start or resume without waiting for the full Home Assistant inventory. A missing Ford sensor while the EV is hands-off no longer prevents battery control. Settings validation and live device protections still apply.
- Failed commands identify the affected action and the HTTP status when available. Redirects and timeouts show that execution is unconfirmed. Live connection errors distinguish authentication, subscription and heartbeat failures.
- No settings changes are required.

## 6.2.8 - One-time shutdown and reliable alerts

- Turning off hardware control requests one EV stop and one battery reset to 0 W. EV hands-off still takes precedence. A missing charger update after shutdown can no longer create an EV incident.
- During automatic control, an accepted EV stop is sent once. A temporary rejection from Home Assistant allows another attempt after ten seconds if needed. EnergyManager still checks for continuing power draw.
- A lost Home Assistant connection pauses EV delivery checks. After reconnecting, the checks start again with live readings. A successful device command clears that device’s current error while retaining its history.
- All EnergyManager phone alerts share a persistent queue. Failed alerts retry independently of planning and control. Recovery replaces an unsent warning, and expired approval requests are discarded. Connection recovery reports the duration of the interruption.
- No settings changes are required.

## 6.2.7 - Compare battery targets with Home Assistant

- On each control pass, EnergyManager skips the battery command if Home Assistant already shows the requested AC setpoint. If the setting changes or resets, EnergyManager can restore the target even when the plan has stayed the same.
- A delayed or unavailable setpoint can lead to repeated writes. A delayed value that matches can suppress a write. Battery output and P1 measurements continue to determine available power.
- No settings changes are required.

## 6.2.6 - Keep planning when dishwasher feedback drops out

- A missing or invalid Bosch status no longer interrupts a known wash cycle. EnergyManager keeps its original start time and remaining power profile, including when you started the cycle at the dishwasher.
- When the cycle timing or profile is unknown, or the profile runs out, EnergyManager accounts for the load in household demand. The EV and home battery can still be scheduled.
- Queued washes wait for confirmed readiness and a fresh plan. EnergyManager never repeats an uncertain start. Incomplete recordings stay out of the learned profiles.
- No settings changes are required.

## 6.2.5 - Simplify go-e current changes

- EnergyManager uses the last current setting successfully sent through Home Assistant. Missing or delayed updates to that setting can no longer trigger a 30-second current fault or block the next adjustment.
- Live reductions still take one amp at a time, at least five seconds apart. Increases can be sent immediately. Start, stop, phase, power delivery and grid protection checks remain in place.
- No settings changes are required.

## 6.2.4 - Continue charging through Ford SoC interruptions

- A missing or unchanged vehicle reading can trigger a warning while charging continues from the last usable battery estimate and measured go-e energy. When the sensor comes back with the same percentage, a temporary outage clears automatically.
- If the battery estimate is unusable, for example after driving with no vehicle reading, only the affected EV work waits for usable data. Other devices can still be scheduled.
- Removed the Manual SoC override. A saved override and its prompts expire on upgrade. Charging goals and the EV hardware control switch remain available. No settings changes are required.

## 6.2.3 - Start EV charging after long idle periods

- An unchanged go-e energy total can no longer consume the car's remaining charge while the charger is idle or disconnected. This also applies to a confirmed manual SoC.
- During charging, EnergyManager allows for a short delay between measured power and the next energy reading. Unavailable inputs, stalled meters, start and stop timing, and quarter-hour limits keep their separate checks.
- No settings changes are required.

## 6.2.2 - Charger feedback and peak approvals

- Current, phase and start or stop commands can be confirmed by matching values on a newer go-e update even when individual Home Assistant timestamps stay unchanged. Current reductions and phase switches keep their physical timing limits.
- Diagnostics keeps an outstanding choice visible while EnergyManager rechecks changed readings. Approval stays disabled until the choice is verified. A moving meter can trigger one follow-up calculation.
- EV hands-off mode lets battery control start when a charger selector is unavailable. Restoring EV control checks the selectors again. Opening the dashboard no longer consumes EV permission.
- Removed automatic charger reboots, the accumulated EV write penalty and the older charger controller. Existing incidents remain available for inspection and acknowledgement. Charging permission labels now match the controller.
- A confirmed running dishwasher with unknown timing or an exhausted profile counts as household demand. Other planning can continue.
- Overlapping alerts retain their delivery records. New connected-car readings save a return timestamp without rewriting the calendar.

## 6.2.1 - Avoid repeat EV faults when the charger is already stopped

- Acknowledging a fault could immediately trigger another one while the go-e was stopped and drawing no power. EnergyManager now accepts fresh confirmation of that state even when unchanged Home Assistant settings keep their old timestamps.
- A routine current increase can also be confirmed by a later matching charger reading. Phase changes, stepped reductions and charging power remain supervised.
- No settings changes are required.

## 6.2.0 - Keep EV charging through brief changes in household demand

- Once a start has been sent to the charger, EnergyManager uses measured P1 import while battery output adjusts. A new charging session still needs the existing headroom check.
- When there is room on the grid, routine battery discharge increases wait three seconds for demand to persist. Reductions and urgent corrections remain immediate.
- No settings changes are required.

## 6.1.24 - Resume planning after a meter reset and explain EV waits

- At a quarter-hour boundary, a delayed P1 reading can leave a calculation waiting. EnergyManager resumes automatically on a usable reading and keeps the existing schedule subject to its usual limits.
- When the phase is ready and charging is held back, the EV page explains which limit or meter confirmation is blocking the start.
- No settings changes are required.

## 6.1.23 - Keep EV starts independent of battery adjustments

- EV charging can use available grid capacity while a battery adjustment is still being confirmed. Extra battery support still requires measured output and a subsequent P1 reading.
- Time spent with the charger confirmed stopped no longer consumes the remaining EV charging allowance. Uncertain intervals still reserve possible energy delivery.
- No settings changes are required.

## 6.1.22 - Keep scheduling during an appliance fault

- An EV charging fault triggers a fresh household schedule without EV charging. Charging goals stay visible and on hold. Changing charger stop confirmations can no longer invalidate that independent schedule.
- If the dishwasher needs attention after an uncertain start or interrupted cycle, EnergyManager replans for the other devices without sending another start. Measured demand and grid limits still apply.
- No settings changes are required.

## 6.1.21 - Automatic solar surplus charging

- With control enabled and a valid plan, the ESS can absorb unexpected AC solar surplus while scheduled to supply, idle or charge. This works automatically without a new setting.
- EnergyManager leaves a small export margin and protects upcoming EV and appliance demand, scheduled export, peak limits and battery space for later charging.

## 6.1.20 - EV charging between P1 readings

- A home battery update can no longer withdraw existing EV charging capacity just because it arrived after the last P1 reading. Extra battery support still needs meter confirmation.
- Charging current now uses the plan, remaining quarter budget and connection limit directly. Small differences in reconstructed household power no longer turn a permitted 6 A start into a stop.

## 6.1.19 - EV fault acknowledgement

- When the go-e has confirmed a stop, EnergyManager stops sending the same command during an EV fault. Acknowledging the incident no longer starts another fault cycle from those duplicate requests.
- Protective retries keep the original request time so delayed stop confirmations still count.

## 6.1.18 - Washing machine capacity reserve

- After a recorded wash starts, the planner uses the selected program’s history to forecast consumption and keep extra capacity available for peaks. As the wash progresses, normal planning cycles can release spare capacity.
- Selecting the program and arming the recording remain manual. A program needs a saved profile first. Required service and battery recovery still take precedence over the reserve.

## 6.1.17 - EV start and stop timing

- EV control now requires the go-e **Charging allowed** readback. Check the mapping under **Settings**. After a confirmed start, ordinary stops wait 5 seconds. A same-phase restart needs 2 seconds of continuously confirmed stop. Safety and authority stops remain immediate.
- The controller checks available capacity across quarter boundaries before starting. If power persists after a stop request, a scheduled appliance may need to wait.
- Planning uses the new confirmation and delivery times, compares later solar charging and verifies required peak allowances afresh. Plans saved under the previous timing protocol require recalculation.

## 6.1.16 - Fewer short ESS recovery charges

- The default ESS recovery hysteresis is now 2 percentage points. With a 20% automatic minimum, recovery starts at 18% or below and continues to 20%. Readings alternating between 19% and 20% no longer trigger repeated top-ups with this default.
- Upgrades preserve saved values, including 1 percentage point. To change a saved value, use **Settings** under **ESS and conversion** and restart EnergyManager.

## 6.1.15 - EV prediction comparisons after a capacity correction

- Diagnostics starts a fresh comparison automatically on upgrade from 6.1.13 or earlier, even if you already corrected EV capacity. Later capacity changes also start a fresh comparison. Earlier predictions and scores no longer affect the displayed errors.
- Existing drives, consumption history and trained models carry forward. No learning reset is needed. Planning and charging are unchanged.

## 6.1.14 - ESS recovery after standby losses

- Recovery now starts on measured low battery charge regardless of cause. With a 20% automatic minimum and the default 1 percentage point of hysteresis, recovery starts at or below 19% and continues to 20%. Ordinary discharge still stops at 20%.
- Set **ESS recovery hysteresis (percentage points)** under **ESS and conversion**. Recovery keeps its original three-hour solar window across replans and restarts. The grid can cover the forecast shortfall as soon as existing limits and required service allow.

## 6.1.13 - Automatic EV consumption recalibration

- After a change to usable EV capacity, restart EnergyManager to recalibrate existing learning. No reset is needed. The configured journey consumption still governs planning and charging.
- Diagnostics shows the capacity used for consumption totals. Older drives trained with different capacities contribute an approximation to the models. Historical errors keep their original scores.

## 6.1.12 - Laundry readiness for saved washes

- On upgrade, EnergyManager checks washing machine recordings saved manually before 6.1.11. If the measurements support a laundry-ready time, EnergyManager updates the endpoint and recalculates the program average. Otherwise it keeps the saved selection.
- Start times, raw readings, notes, inclusion choices and manual corrections made since 6.1.11 are preserved.

## 6.1.11 - Automatic washing machine recordings

- Choose a program and arm the recorder. EnergyManager detects when laundry is ready and adds usable cycles to the average automatically. It learns from confirmed cycles and updates earlier estimates.
- Interrupted runs and suspected dryer overlap stay outside the average with an explanation. You can inspect, adjust or remove recordings at any time. Existing saved trims and membership choices are preserved.

## 6.1.10 - EV consumption learning

- EnergyManager learns from FordConnect Query drives, including unscheduled journeys and available Recorder history. Diagnostics shows measurement quality and compares shadow estimates with the fixed rate.
- Planning and charging still use the configured consumption. Learning makes no additional Maps requests.

## 6.1.9 - EV status after a fault

- Clear the previous controller message on reset and hide controller messages while EV control is hands-off. Current faults and communication warnings remain visible.
- Charger diagnostics now label the seconds since the last charger status change separately from the latest device frame.

## 6.1.8 - Market headings and browser preference

- Market now centres each day above its prices. Tomorrow’s heading and Diagnostics show “expected at 13:00” until 13:30 Brussels time, then “awaiting publication” if prices are still pending. History keeps the dates.
- The browser remembers your last choice of Wholesale or My tariff.

## 6.1.7 - Electricity market and data collection

- Explore Belgian wholesale prices and the cheapest available 1, 2 and 4 hour periods in Market. Switch to My tariff for estimated import prices and edit the Energie.be preset for Fluvius Antwerpen. Planning, forecasts and control are unchanged.
- Open Diagnostics → Data collection → Details for Elia updates, gaps and the latest saved local meter readings.

## 6.1.6 - Overview and EV status

- Overview replaces Planning with Now, 24h and 7d views. Power, sessions and SoC share the same range. Seven-day costs stay at the bottom.
- Removed both goal cards. Use EV to manage SoC goals, including deadlines beyond the next seven days.
- Combined charger and controller status into one message. Live countdowns, faults and unexpected power flow remain visible.

## 6.1.5 - Heat pump power settings

- Keep only indoor and outdoor unit power under Settings → Measurements. Ignore previous whole-unit and heat pump energy mappings on startup and remove them on the next settings save. Archived readings remain available.

## 6.1.4 - Indoor and outdoor heat pump measurements

- PostgreSQL installations can record electrical power and cumulative energy separately for the indoor and outdoor heat pump units. Existing whole-unit mappings keep their original meaning. Map the sensors under Settings → Measurements and restart.

## 6.1.3 - EV targets already met

- Fixed a planning failure when converting an EV charge target from a percentage left a tiny rounding difference. Later charging requirements keep their own deadlines.

## 6.1.2 - Belgian market history

- Configured PostgreSQL installations with remote access collect Elia day-ahead prices, load, wind and solar observations and forecast revisions. Diagnostics shows backfill and missing intervals. Prices are unverified and have no effect on planning or control.
- Preserve mapped cumulative P1 and charger readings in the PostgreSQL archive. Settings also accepts optional heat pump power and energy sensors. See the [storage and setup notes](docs/RUNBOOK.md#market-history-checks).

## 6.1.1 - EV SoC on reconnection

- When go-e reports the car plugged back in, a valid Ford battery percentage can start the estimate even if it hasn't changed. With a healthy energy counter, this also clears an existing pause caused by the unchanged reading.
- EnergyManager keeps measured charging progress and warns if the vehicle may have stopped reporting SoC. Manual charging limits still apply.

## 6.1.0 - Fewer EV charging interruptions

- When a plan stops and restarts EV charging, the planner now checks whether it can deliver the same energy in longer runs. This also applies when daily goals are already met.
- A pause can still win when it protects a deadline, reserve recovery or another appliance, or when the electricity savings justify restarting. Calculation budgets and peak permissions stay unchanged.

## 6.0.19 - Automatic dishwasher recordings

- Complete Bosch cycles now join the program average without confirmation. Bosch reports the start and finish. The power meter records the entire cycle, including quiet drying phases.
- You can inspect recordings and remove them from the average. Interrupted cycles and recordings with missing measurements stay out of the average.
- Connecting Bosch hides manual idle settings for the dishwasher. Washing machine recording is unchanged.

## 6.0.18 - Clearer messages and notifications

- EV and Diagnostics explain why charging paused and which reading to check. The EV tab combines repeated stop messages. Manual SoC now distinguishes a missing goal from an invalid percentage.
- Dashboard errors and phone alerts use shorter language. Pending decisions link back to Diagnostics by name, with local times. Technical details remain in diagnostic reports and copied connection errors.
- Calendar updates, appliance commands and save failures distinguish a confirmed result from a missing reply.

## 6.0.17 - Keep planning during dishwasher recordings

- When a dishwasher programme runs without a reviewed power profile, EV and battery planning continues. The household forecast can adapt to sustained measured demand. The dishwasher panel explains how the load is handled.
- Recording continues for review. Automatic scheduling still requires a reviewed profile.

## 6.0.16 - Diagnostics dates and dataset downloads

- Type installation-local dates and times as DD/MM/YYYY HH:mm or use the calendar and clock. Each dataset keeps its own period, duration and coverage download when you change the selection.
- Diagnostics now highlights omitted decisions, missing context and sampling gaps. Field exclusions and archive details stay in the coverage file.

## 6.0.15 - Referee departure reminders

- New outbound referee drives get a Google Calendar popup 15 minutes before departure. It moves with the drive. If you change or remove the reminder in Google Calendar, later syncs keep your choice. Existing drives, returns and manual drives stay unchanged.

## 6.0.14 - Planning failure diagnostics and faster history exports

- Failed calculations now keep their reason and a downloadable attempt even when input capture fails. The dashboard shows which parts of the previous schedule remain active.
- Download the last 30 minutes of planning events directly from Diagnostics. Choose a dataset period immediately and follow progress through export. Full history analysis is optional.

## 6.0.13 - ESS strategy comparisons

- Fixed gaps in the battery strategy timeline caused by rounding when an EV charge ended at its normal target. The schedule and controller instructions stay unchanged.

## 6.0.12 - ESS strategy history

- Overview and Planning show the battery strategy the controller requested, including peak protection and charging pauses. Missing or different meter readings no longer erase known intent. Check the Power viewer for actual delivery.
- New history stores compact strategy changes across recalculations and restarts. Earlier history uses available archived commands and reviews.

## 6.0.11 - Diagnostics and local clock display

- Review decisions and errors in Diagnostics. The Diagnostics tab turns orange for a pending choice and slowly pulses red for an active error. Reduced motion keeps the red steady.
- Times use the installation clock without timezone labels. Newly entered times during the repeated autumn hour use the earlier match. Existing saved times retain their exact instant. The timezone stays in installation configuration and is hidden in Settings.
- Removed the duplicate EV date range and moved EV fault history beside the charger controls.

## 6.0.10 - Car calendar issue history

- Three hours after kickoff, a referee match routing failure leaves the Issues list and count. Event details keep the diagnosis and explain why regeneration is closed. Separate problems such as failed exports and missing matches remain visible.

## 6.0.9 - Shared dashboard banner

- All six tabs share a left-aligned planning icon, page title, EV status, hardware switch, Recalculate and Add goal. The EV tab keeps its separate EV hardware switch. The graph date range now sits under Power viewer.
- Planning no longer adds a progress row. Hover, focus or tap the icon for the stage, elapsed time, acceptance time when known and failure details. During calculation, Restart replaces the current calculation.

## 6.0.8 - EV calendar labels and match routing

- Compact events keep their labels and issue markers inside the slot. Open an event for its full time, title and issue.
- Issues and match details identify which route failed, what to check, when it will retry and which drives still contribute to planning. Regeneration shows the worker result and closes three hours after kickoff.
- A failed Places name lookup keeps the city or venue label. Both routes must succeed before either drive is replaced.

## 6.0.7 - Schedule downloads in Diagnostics

- Overview and Planning no longer show the generic plan explanation, session list or decision history. Select EV and ESS segments directly in Scheduled sessions. EV fault history remains on the EV page.
- Download the current schedule or an open planning failure from Diagnostics. Recent calculations lists earlier schedules, candidates and attempts on request. JSON filenames include local recording time and UTC offset. The planning dataset ZIP remains available.

## 6.0.6 - Faster dashboard navigation

- Home Assistant tabs reuse the current plan, recent graph history and daily totals. Recent data appears immediately while EnergyManager checks for updates. Settings, Diagnostics and other specialised views still load their own data on demand.
- Larger dashboard assets, state and history responses use gzip when supported.

## 6.0.5 - Graph and session updates

- The graphs and scheduled sessions now switch plans together when the battery strategy review finishes. An incomplete or failed review still releases the new plan. Live readings and battery control continue immediately.

## 6.0.4 - ESS timeline coverage

- An unchecked battery activity no longer turns the rest of the week white. New reviews keep ordinary periods blue and show confirmed strategies in their own colours. Older incomplete reviews lack the timing needed to fill in the gaps.
- Battery planning, control and the comparison limit are unchanged.

## 6.0.3 - Power viewer and battery strategy

- The Power viewer labels both axes and keeps the five series in the legend. Use the arrows, Now, pan or zoom to explore history. The date picker and extra captions are gone.
- Scheduled sessions shows a continuous, colour-coded battery strategy. Select a period to see its time range and a short explanation for each purpose. White marks periods without enough evidence.
- The planning timer shows elapsed time without the stray character or configured limit. Timeout messages and calculation limits are unchanged.

## 6.0.2 - ESS delivery after measurement gaps

- After measurements recover, the battery can resume supplying or charging within its existing allowance. Each timed gap consumes the maximum possible AC energy for its duration. Missing history still blocks the affected allowance.

## 6.0.1 - Strategic battery explanations

- Fixed “Unknown evidence record Intervention” when saving a battery explanation after plan acceptance. The dashboard can show the activity and the decision download retains the comparison. Previously missing explanations are not reconstructed.

## 6.0.0 - Joint household planning

- Plan EV charging, home battery dispatch and appliance work together. Exact switching times and native measurement boundaries can produce intervals of different lengths.
- Retain verified work during recalculation. Admission checks measured progress, pending charger changes and remaining battery delivery before replacing the active plan.
- Reserve recovery, readiness, battery care, continuity and peak pressure influence schedule selection. Charging above the normal limit may serve known later trips. Purely optional charging stays within the limit.
- Extra peak capacity needs evidence of required service. Approval applies to the supporting work and certified quarters. Capacity can be shared without stacking permissions. A measured monthly peak remains independent.
- Review competing service options and time-sensitive decisions on the phone. Inspect strategic battery activity and the evidence behind the selected plan. Incomplete analysis is identified separately.
- The V6 joint linear planner replaces the former integer planner. There is no planner switch. Existing configuration and storage paths remain unchanged. Preserve a matching image, configuration and consistent database backup before upgrading. See [upgrade safeguards](DOCS.md#upgrading-from-v5).

## 5.0.12 - EV calendar workspace

- Create drives and timed SoC goals from the shared EV calendar toolbar. Use the Calendars sidebar to manage visibility, colors and the Google connection.
- Review failed exports, unresolved routes and missing matches from calendar events and the Issues panel. Calendar visibility leaves referee trip generation active.

## 5.0.11 - Google referee calendars and the Drive editor

- Select Google referee calendars separately from appointment visibility. EnergyManager syncs referee fixtures in the background and generates two drives per match in the existing dedicated EV calendar. Matching drives and Google events keep their IDs during the cutover.
- Use Drive for routed and distance-only trips and SoC goal for timed battery targets. The direct iCalendar importer and separate Journey editor have been retired.
- Reject stale P1 quarter measurements at the quarter boundary so grid protection does not act on the preceding quarter's import.

## 5.0.10 - ESS reserve refill with EV goals met

- Allow the checked ESS refill starting plan to leave the EV idle when all required EV charging is already satisfied. The ordinary optimizer still considers EV charging.

## 5.0.9 - ESS reserve refill timeout

- On large planning grids without forecast solar in the wait window, use a checked starting plan when it proves the earliest authorized grid refill. Retain the checked plan during the ordinary search so it can be used if the search times out.

## 5.0.8 - Configurable planning budget

- Use the configured planning budget through snapshot construction, the solver and admission. In configured mode, edit the limit in Advanced Settings and restart. The Home Assistant add-on option applies in demo mode.
- Show the limit for each request in planning activity and diagnostics. Keep late or superseded candidates as diagnostic evidence and preserve a previous plan while its authority is valid.

## 5.0.7 - Dedicated calendar switching

- Accept a different writable Google calendar and publish future EV trips there. Keep local trip and recurrence history and leave the previous calendar's events untouched.

## 5.0.6 - V5 warm-start correctness

- Preserve solver feasibility when canonicalizing EV and ESS quarter controls and scoped peak grants.
- Pass verified native seed values to the unrestricted planner by matching column meaning, and retain the independently checked fallback within the request deadline.

## 5.0.5 - Personal Google Calendar labels

- Show personal Google Calendar titles in both EV calendar pickers when set, with the original title as fallback.

## 5.0.4 - Shared EV forecast timing

- Use one EV timing forecast for V5, manual completion and advisory, and guarded planning. Forecast 95 seconds for a fresh phase change and 35 seconds from a same-phase start request to measured delivery after restart settling.
- Require a fresh accepted plan after upgrading from EV execution protocols 1 or 2. Live acknowledgement, measured-delivery and watchdog rules continue to govern charging.

## 5.0.3 - Calendar proxy port and log privacy

- Offer an optional host-port mapping for the calendar proxy on container port 8099. The mapping is disabled by default and Supervisor ingress remains available.
- Keep request queries and headers out of access logs and omit sensitive exception details from calendar receiver and HTTP parser diagnostics.

## 5.0.2 - Independent live measurements

- Update the House estimate from the latest valid readings and preserve independent power traces during gaps.
- Require direct P1 evidence after measured ESS response before increasing EV power using the freed headroom.
- Preserve archived source identity and local history gaps in both dashboards.

## 5.0.1 - Checked starting plan for late EV service

- Retain a checked continuation on large cold-start grids with late required EV service while the joint optimizer searches the full grid.

## 5.0.0 - Joint planning, pushed inputs and shared storage

- Use the V5 EV, ESS and appliance planner for ordinary runs. Keep manual charging and approval workflows.
- Use pushed Home Assistant inputs for responsive control and keep plan evidence and activation separate.
- Track ESS delivery and peak reserve refill against measured energy and existing permissions.
- Add optional shared PostgreSQL storage alongside Home Assistant Recorder. Configure it with the app's
  PostgreSQL connection string field or the standalone environment setting. SQLite remains available.

## 4.7.4 — Guarded EV setpoint actuator

- Ramp live current reductions through acknowledged1A steps at least5s apart; allow direct increases and stopped settings.
- Stop before phase changes, confirm60s stopped at6A, confirm fixed phase, restart at6A and verify actual delivery.
- Coalesce targets, pre-empt with OFF, guard expiry/revocation across writes and preserve EV hands-off with independent ESS.
- Route both dashboards' one-time phase actions through existing power/quantity/source/peak authority; remove Auto and raw selector writes.
- Integrate transition/quantity events and independently audit joint allocation within existing planning budgets; retain bounded recovery.

## 4.7.3 — Preserve acknowledged EV switch state

- Show a saved EV control response immediately when a later status refresh times out.
- Prevent an older in-flight read from replacing the acknowledged switch state.

## 4.7.2 — EV hands-off control

- Add a persisted EV-only hardware switch; off observes without charger writes or a takeover stop.
- Keep ESS independent and account for external EV demand in live peak balancing.
- Revoke queued EV phase/recovery work and guard native phase actions server-side.

## 4.7.1 — Browser planning dataset export




- Add Diagnostics to the shared standalone and native HA dashboards: check history,
  download coverage, select installation-local dates and prepare/download a consistent ZIP.
- Preserve original planning snapshots/digests, results, selected events and samples,
  with labelled boundary context, gaps, exclusions and completeness limitations.
- Run capture/export outside control with cancellation, bounded resources, private
  artifacts, protected downloads and 24-hour retention. No installation deployment.

## 4.7.0 — Local EV trips and Google Calendar editing

- Own FullCalendar Standard workspace with read-only appointments, editable drives,
  endpoint search, the shared date/time picker, weekly recurrence and independent reverse drives.
- Durable local trip ownership, queued bidirectional Google changes, OAuth setup,
  validated push/channel renewal and periodic reconciliation without requiring connectivity for local edits.
- Separate referee outward/return legs, source-change regeneration, deletion suppression
  and confirmed removal after source disappearance; existing referee withdrawals are replaced once.
- Preserve manual times/km, last-good invalid-route projections, warning deduplication
  and existing control gates. Planned absence continues until home return; observed home plug-in overrides it.
- Calendar/account, billing, OAuth and reverse-proxy installation verification remain separate from offline release checks.

## 4.6.12 — EV stock continuity and running-task corrections

- Accept changed valid vehicle SoC and replan remaining work while preserving valid charging and pending charger acknowledgements.
- Keep completed work completed and retain normal source, fault, peak, permission and expiry stops.
- Prefer finish changes, then same-phase current changes from the tail; permit a phase switch only after required-service infeasibility is established.
- Allow earlier current changes for checked whole-system benefit outside the existing shared EUR0.02 envelope, carried across updates.
- Fit replacement search and independent checks inside the existing solve budget. Verified offline with synthetic/fake endpoints; no installation deployment.

## 4.6.11 — EV page cleanup

- Keep one full diagnosis beside the original car/sensor display, with a brief global banner and independent fault/countdown evidence retained.
- Stack matching Hardware control and small Manual SoC controls; apply a human SoC edit on Enter or blur without a separate form.
- Display current manual estimates without renewing authority; preserve focused drafts and reject stale goal/source/recovery edits.
- Move structured Battery source/reference/counter details behind its info control, retaining actual HA history actions.
- Preserve A010 charging/recovery rules. Verified offline on both dashboards and desktop/mobile; installation deployment remains separate.

## 4.6.10 — Explicit recovery from unreliable EV feedback

- Detect suspected stuck battery feedback from measured charging and show one actionable incident, while ESS continues.
- Confirm an actual current Manual SoC for one existing charging goal; retain it through waiting/restart and stop at the measured quantity without automatic renewal.
- Return automatically on a changed valid vehicle reading, correct stock once and deduplicate recovery/refresh notifications.
- Show manual reference age and request a new reference only for checked additional charging due now. Preserve source, charger and peak guards.
- Verify full joint manual completion, offline failure/recovery cases and both dashboards on desktop/mobile. Installation deployment remains separate.

## 4.6.9 — Correct EV stock after driving

- Require stock reconciliation after observed returns, including unplanned trips, while retaining measured charging credit.
- Accept genuinely changed lower vehicle SoC without fabricating its measurement time. Anchor later charging to the current total-energy counter once and retain unknown-overlap uncertainty.
- Recalculate EV requirements when stock changes; prevent retained high stock from falsely satisfying daily goals. Preserve ESS independence and existing charger/error/permission guards.
- Verified offline with synthetic ledgers and the supplied frozen export; no installation deployment.

## 4.6.8 — Shared EV progress warnings and independent grid forecasts

- Show one actionable warning per current EV-progress source fault, with affected goals and deadlines in expandable details.
- Update that warning on source recovery while preserving pending goal results, separate shortfalls/approvals and notification behavior.
- Keep measured quarter data independent of EV availability. Show the grid prediction only where the complete joint instructions have usable resource authority and coverage, including EV-disabled plans.
- Preserve EV-A008 safeguards, gross-import accounting, measured prefix, peak styling and appliance behavior. Verified offline; installation deployment is separate.

## 4.6.7 — Manual recorder readiness and power

- Show the active capture's program, waiting/confirmed idle readiness/recording and latest watts beneath Record next cycle.
- Withdraw Ready on missing, failed or stale evidence; recover from fresh reads and retain existing restart/detection rules.
- Preserve input/trim drafts, Bosch automatic capture and released EV behavior. Verified with local synthetic endpoints.

## 4.6.6 — EV execution and measured charging progress

- Follow the accepted charging trajectory during recalculation and handover; avoid returning to an obsolete phase prefix.
- Account for phase-switch stop, acknowledgement and restart time in delivered energy, candidates and independent audits.
- Add the actual go-e Total energy (`eto`) sensor selector, accepting Wh/kWh, and persist credited battery gain across replans, reconnects and restarts.
- Distinguish reported vehicle SoC from estimated progress. Retain counter references through gaps/resets and reconcile genuinely fresh SoC without double credit.
- Pause EV when charging progress is unavailable after the existing watchdog; retain the task and keep ESS independent. Existing source, peak, permission and charger guards remain active.

## 4.6.5 — Inline washing-machine program actions

- Put Add/Rename icons beside the recording program selector, with one replacement name field and Save/Cancel.
- Rename the selected program directly, select newly created programs and support Enter/Escape.
- Preserve existing metadata validation/identities, name/recording/trim drafts and Bosch's HA catalogue. Verified offline in both dashboards.

## 4.6.4 — Compact peak display and native source history

- Use a heavier long-dash red monthly peak, preserving the forecast, label and quarter shading/marker.
- Keep the quarter value beside monthly peak and give it a red icon and the actual mapped HA quarter-sensor history action.
- Keep the cursor to its actual/planned table, with measured values opening genuine source history and forecast values remaining distinct.
- Repair native history actions for live/daily readings, configured household/grid contributors and appliance feedback/captured sources; standalone/demo and missing mappings remain explicit.
- Preserve EV/deadline safeguards, appliance controls, permissions and peak notifications. Verified offline; installation deployment is separate.

## 4.6.3 — Peak forecast and current-quarter display

- Extend recorded monthly peak history with a distinct forecast from the accepted plan's quarter-average imports, including measured prefix and local month resets.
- Keep the Grid-box monthly peak in place and show the fixed-denominator current-quarter meter value immediately to its right.
- Use the same red for grid and peak, a heavier dotted peak, lighter power traces, alternating quarter backgrounds and a projected quarter-end marker with cursor details.
- Preserve EV continuity/deadline safeguards, appliance features, control permissions and peak notifications. Verified offline; installation deployment is separate.

## 4.6.2 — Washing-machine program names

- Add and rename washing-machine programs from the expanded appliance card.
- Preserve stable IDs, recordings, average membership and original trim controls.
- Keep Bosch programs supplied by HA and reject duplicate or stale metadata edits.

## 4.6.1 — EV continuity and cautious deadline protection

- Continue accepted EV work to its own energy endpoint despite forecast progress leads, and review near-term replacement pauses within the same outcome and cost limits.
- Protect the measured quarter by reducing EV first, then using physically available ESS reserve; include sustained load, delayed response and quarter boundaries in the projection.
- Offer coherent charging candidates before the wider joint search and retain independently checked deadline fallbacks using80% of future usable PV, with initial stored energy at normal credit.
- Show a persistent PV safety-margin warning and deduplicate its mobile notice when only the cautious deadline is infeasible; retain existing peak authority and nominal-shortfall approvals.
- Preserve measured monthly-peak alerts and graph history from4.6.0. Verified offline with synthetic endpoints and private archived replays; installation deployment is separate.

## 4.6.0 — Measured monthly peak alerts and history

- Alert once per measured billable peak episode, retaining restart deduplication and delivery retries.
- Show recorded monthly-peak steps, resets and missing history on the Overview graph.
- Retain V4.5.8 Bosch scheduling and recording behavior.

## 4.5.8 — Compact recording library and in-place trims

- Group compact recording entries under foldable programs, retaining average/count summaries.
- Expand one recording editor in place with the existing graph handles and linked seconds fields.
- Save trims on the same recording and consolidate historical copies to the latest saved trim.
- Preserve raw measurements, inclusion and immutable accepted-plan evidence.

## 4.5.7 — Bosch managed scheduling

- Add persistent Ready/deadline controls and explicit per-run timing/peak choices.
- Jointly plan reviewed Bosch curves with EV/ESS and reconcile guarded scheduled starts.
- Use a measured seven-day constant background with dishwasher/standby separation.
- Keep recording-list/trim cleanup as a separate follow-up.

## 4.5.6 — Bosch idle start capability fix

- Retain available start programs when Home Connect reports no current active program.
- Keep unavailable/failed/malformed capabilities blocked and preserve all start guards.

## 4.5.5 — Appliance cards and Bosch profile collection

- Add shared appliance cards with in-place details in both dashboards.
- Capture mapped Bosch runs automatically and retain review before averaging.
- Add explicit Bosch program/modifier/start controls and permanent recording deletion.
- Managed scheduling remains a later milestone.

## 4.5.4 — Editable saved recording trims

- Make saved recording ranges editable with larger Start/End grips.
- Retain trim revisions and count each captured cycle once in the average.

## 4.5.3 — Appliance recording review and average profiles

- Add power/time cursors, draggable trim handles and zoom/pan to appliance graphs.
- Combine reviewed recordings into explicit per-program averages.
- Make power graph lines thinner across the dashboards.

## 4.5.2 — P1 grid energy counters

- Use P1 cumulative import/export energy sensors for today's grid totals.
- Add both energy-sensor mappings to Settings.

## 4.5.1 — Planned power profiles in task details

- Added planned power profiles to EV and ESS session details and EV goal details.
- Showed planned pauses, power changes and exact time ranges.

## 4.5.0 — Appliance power-profile recording

- Added appliance cycle recording and profile management to both dashboards.
- Added configurable machine sensors, thresholds and idle timeouts.
- Added cycle review, trimming and representative profile selection, plus editable Mazak power estimates.

## 4.4.17 — Joint source allocation during charging refinement

- Let sources and ESS dispatch redistribute across the whole horizon while smoothing one EV window.
- Remove incidental ESS stock targets, frozen future source dispatch and per-window import caps that could exclude valid continuous charging over tiny conversion losses.
- Reserve useful global refinement time inside the existing planning budget, account for measured solver overrun and skip exhausted solver stages with checked fallbacks.

## 4.4.16 — Charging continuity across the full forecast

- Apply one bounded continuity procedure to every forecast day and availability window, across inherited charging limits, instead of repeatedly targeting the first work.
- Offer compact checked charging profiles, a one-session alternative and flexible transition minimization.
- Refine sources/ESS for the selected EV schedule before window preservation, preventing a weak dispatch candidate from locking in unnecessary household imports.

## 4.4.15 — Continuous charging across active limits

- Try a continuous candidate for selected optional and required charging, even when named targets are already satisfied or absent.
- Reserve part of each solar-refinement allowance for a bounded continuity candidate, preserving future ESS supply.

## 4.4.14 — Consistent energy direction arrows

- Use → for grid import and ESS charging, and ← for grid export and ESS discharging, consistently in native and standalone summaries.

## 4.4.13 — Reliable solar-allocation candidates

- Try bounded EV/solar/ESS allocation candidates before the full optional search, and reserve part of the existing budget for refinement before source certification.
- Route otherwise unused DC solar through spare inverter capacity.

## 4.4.12 — ESS display direction

- Show ESS AC charging above zero and discharge below zero in live cards and actual, planned and archived charts.

## 4.4.11 — Resume saved schedules after startup checks

- Restore compatible accepted instructions after fresh input/charger and current settings/goal/permission checks, without waiting for a new optimization.
- Older plans without recovery metadata require one fresh calculation; subsequently accepted plans can recover on later restarts.

## 4.4.10 — Faster EV failure alerts and vehicle charging status

- Shortened charging-wait alerts from 15 to 2 minutes.
- Added optional FordConnect charging-state monitoring and fault alerts.

## 4.4.9 — Earlier required charging when waiting has no benefit

- Restore the existing preference for early required charging after joint economic and continuity selection, before final grid certification.

## 4.4.8 — Compact EV session details

- Remove generic reasons, repeated target capacity and accounting explanations from normal EV details.

## 4.4.7 — Near-term goals on Overview

- Replace the Overview forecast-cost card with chronological goals due in the next 24 elapsed hours, including morning requirements and an explicit empty-window message.

## 4.4.6 — Meaningful EV session contributions

- Replace the all-future-goals count with named trips and planned driving kWh, accounting for initial battery charge, intervening travel and other charging sessions.
- Show retained energy and unknown future use explicitly.

## 4.4.5 — Focused, chronological goal details

- Remove goal cards from Overview; show all Planning goals in deadline order, with morning requirements interleaved with journeys.
- Show trip driving energy in kWh alongside distance and departure SoC, consistently in Planning, EV agenda and goal details.

## 4.4.4 — Snapshot schedules with adaptive live control

- Validate each schedule and its economic reference against the optimizer's original snapshot.
- Removed fresh-stock publication revalidation and the 4.4.1 session-extension repair.
- Queue forecast updates and measured bias corrections for the next periodic calculation.

## 4.4.3 — Stable traffic routing and useful failure reasons

- Added a 60-second margin when selecting traffic-aware departure times.
- Show safe failure reasons for access denial, rate/quota limits, provider/connection/ timeout/response problems, missing home/destination and past/invalid timing.
- Archive only journey ID, fixed error category, numeric HTTP status and time.

## 4.4.2 — Retire elapsed manual goals

- Remove elapsed manual SoC requirements and finished manual journeys from active goals.
- Hide elapsed source-managed journeys from active views without deleting source records.

## 4.4.1 — Reconcile unconfirmed charging during calculation

- Recover a required-goal shortfall caused by elapsed charging that the latest battery reading has not confirmed.
- Reconcile the economic reference on the same time boundaries and recheck all physical, source, grid-purchase, peak-permission and rolling-economic limits.
- Reuse cumulative arithmetic in the independent audit instead of repeatedly scanning seven-day inputs.

## 4.4.0 — Google Maps journeys for EV charging

- Route selected calendars and destination-based manual journeys using predicted traffic and separate home-to-venue/return legs.
- Activate immediately when a Routes API key is saved in Settings.
- Refresh the next seven days daily, after event changes and on demand.

## 4.3.20 — Joint charging continuity and evidence-based recalculation

- Improved charging continuity within joint EV/ESS optimization.
- Accounted for phase changes and supported fixed-phase charging sessions.
- Replaced frequent mismatch replans with evidence-based forecast corrections.

## 4.3.19 — Overview EV power and native sensor history

- Show actual measured EV charging power in the Overview EV box, including zero and signed readings.
- Open mapped HA entity histories from the EV visualization's readings and diagnostics.

## 4.3.18 — Accept signed EV power and explain invalid inputs

- Accept finite negative EV power readings without rejecting inputs or invalidating control.
- Identify rejected sensors with their entity ID, original value/unit and read time.

## 4.3.17 — Include incident onset in EV reports

- Export from five minutes before the incident began through ten minutes after fault detection (or now, if earlier), so long waits include their initial charging sequence.

## 4.3.16 — Preserve EV starts across control revisions

- Preserved pending EV starts across control revisions.
- Discarded acknowledgements for revoked, unsent commands.

## 4.3.15 — Visible EV controller actions

- Show what EnergyManager is doing separately from the car/charger's reported state.

## 4.3.14 — Immediate recalculation and visual activity

- Make Recalculate cancel the current solver process and start a fresh calculation with current inputs.
- Replace work on material input changes; ignore routine same-revision requests while busy.
- Show immediate button feedback, a restart action, an animated stage/elapsed-time bar and a brief success confirmation in native and standalone dashboards.

## 4.3.13 — EV restart settling

- Hold charging off for 30 seconds after a confirmed phase setting change in either direction, and after a confirmed stopped/low-power state before restarting.
- Change current limits without stopping or adding a pause.
- Remove the configurable phase-switch cooldown from control, planning and validation.

## 4.3.12 — Smoother EV plans and visible planning failures

- Reserve continuity work within each economic stage and try a constant-current session for the next grid-only requirement.
- Prevent the final minimum-grid calculation from worsening charger transitions.
- Show rejected plans under Decisions needing attention with a timestamp, the quarter-hour peak/allowance where relevant, and direct decision evidence.

## 4.3.11 — Planner timeout recovery and accessible failure evidence

- Correct starting-schedule allowances across billing months: an incurred peak in the current month cannot authorize grid charging in the next month.
- Retry the required-schedule search once with the remaining global budget (reserving two seconds for validation) when its initial allowance expires without a candidate.
- Show rejected decision status, reason, timings and solver stages in the dashboard.

## 4.3.10 — Wheel zoom, Grid peak history and EV controls

- Correct mouse-wheel behavior to zoom the time axis around the pointer: up zooms in, down zooms out.
- Draw the monthly peak with red long dashes.
- Add a peak-chart icon and recorded peak value to the Grid box.

## 4.3.9 — Wheel, mobile time navigation and monthly peak

- Scroll either Overview graph through time with the mouse wheel.
- Bound time zoom to 15 minutes–7 days and move the current window width with arrows.
- Show the recorded monthly grid-import peak as a dotted line, labelled as a 15-minute average.

## 4.3.8 — Drag Overview graphs through time

- Drag either Overview graph left/right with the primary mouse button to move the shared time window, with power, SoC and session bars staying aligned.
- Redraw once per animation frame and load newly requested history after release.

## 4.3.7 — Six-hour Overview graphs

- Show two hours of history and four hours ahead on Overview, sharing the same six-hour range across power, battery SoC and session bars for more horizontal detail.
- Move six hours with the navigation arrows; a history date opens its first six hours.

## 4.3.6 — Annotated EV drawing and status colors

- Put measured power, battery level, current limit, phase setting and controller request around the charger/car drawing, with diagnostic states beside it.
- Show errors in red, confirmed OK states in green and neutral states in the normal theme text color (white in a dark dashboard).

## 4.3.5 — EV charger visualization

- Add an EV-tab charger-to-car visualization with battery level, measured/requested power, current limit, phase selector mode, connection, waiting and fault/recovery state.
- Update native EV power/battery values as HA states arrive without rebuilding the calendar.

## 4.3.4 — Dashboard request recovery and copyable text

- Reduce polling payloads by sending display-only plan data once per accepted plan, then reusing it while polling live status and a bounded recent-sample window.
- Identify timed-out requests, retain useful data, back off failed state polls and clear connection warnings after recovery.
- Enable text selection inside HA, retain selections during automatic refreshes and keep source-history clicks from interrupting a selection gesture.

## 4.3.3 — Stable graphs and fixed daily energy estimates

- Save one fixed midnight energy estimate per local day and operating mode, surviving restarts and replans.
- Load recorded daily totals independently of live updates; coalesce archive reads, bound queries and retain dated subtotals through temporary read failures.
- Allow derived negative household balances to settle for the input watchdog period without a global error or plan invalidation.

## 4.3.2 — go-e charging supervision

- Interpret numeric car/status/error readings before timing non-delivery; require an advancing seconds heartbeat for EV authority while ESS remains available.
- Confirm current/force/phase readbacks without control-loop sleeps; bound failed commands and phase transitions.
- Reboot only confirmed healthy non-delivery, never reported errors, waiting states, stale/unknown inputs or failed commands.

## 4.3.1 — EV fault evidence and one-attempt recovery

- Timestamp EV non-delivery incidents and retain them across restarts.
- Record EV/go-e states every five seconds, with optional status/error entity mappings.
- Add an optional charger reboot-button picker.

## 4.3.0 — Subscribed EV calendars

- Add multiple labelled iCalendar links in Settings; sync at startup, every four hours and from the EV page after saving/restarting in configured mode.
- Import timed events, recurring instances and changes/cancellations into the EV schedule and joint plan.
- Clearly label provisional journeys:50km total, departure at event start and return four hours later.

## 4.2.3 — Compact dashboard and graph cursors

- Pair compact daily energy values with expected totals at today's end: recorded energy so far plus the current plan until local midnight.
- Inspect power and battery SoC values with a shared pointer, touch or keyboard cursor.
- Enlarge the power graph, align both graphs with session bars, combine time/plan metadata and move normal provenance/history details into diagnostics.

## 4.2.2 — Archived graph history

- Load older power and battery measurements for the visible graph range from SQLite.
- Bound archive queries and plotted detail, retain extrema and leave missing/invalid measurements blank.
- Record capacities for future historical SoC; explicitly label the current-capacity assumption used for older records.

## 4.2.1 — Daily energy in the live boxes

- Remove the duplicate sensor strip from the native dashboard.
- Show today's estimated grid import/export, AC/DC solar, household demand, EV charging and ESS charge/discharge energy in those boxes.
- Query the existing indexed measurement archive through a read-only worker connection; update energy summaries every 30 seconds without changing controller behavior.

## 4.2.0 — Native, managed Home Assistant dashboard

- Replace the iframe wrapper with actual HA views, live sensor tiles, native history actions and custom planning/EV/settings cards.
- Install one small resource and dashboard strategy once; subsequent add-on updates deliver versioned layouts/cards/styles on HA page reload, without copying new YAML.
- Receive current live values from HA state changes.

## 4.1.0 — Visual EV schedule

- Dedicated EV page with a seven-day calendar, expected away periods, charging sessions and morning/manual/departure SoC requirements.
- Add, inspect, edit and remove journeys and timed goals using the existing forms.
- Installation-local calendar boundaries handle clock changes and overnight events.

## 4.0.10 — Journey pickers and watt display

- Choose journey/SoC dates with a calendar and 24-hour clock, or type them; use the installation timezone and handle clock changes explicitly.
- Display power in W across charts, live cards, peak permissions, settings and entity previews; retain kWh for energy and existing API/configuration units.

## 4.0.9 — Trust HA availability and watch successful input reads

- Use Home Assistant's current available states without per-entity timestamp expiry or zero-value exceptions.
- Clarify the existing timeout setting as the HA input-read watchdog; no configuration migration required.

## 4.0.8 — Independent live values and per-input freshness

- Validate power, battery and status readings separately instead of giving every value the oldest sensor timestamp.
- Anchor quarter energy to its meter timestamp; require a current-quarter counter while allowing fresh power from just before a reset.
- Name the affected entity and report its age/limit or specific read/validation problem.

## 4.0.7 — Keep disabled control responsive during stop

- Return immediately from disabled actuator dispatch instead of waiting behind a slow stop request.
- Add a slow-stop responsiveness regression and separate baseline/switch timing evidence.

## 4.0.6 — Automatic HA connection and one hardware switch

- Remove connection and commissioning options; use the built-in HA Supervisor connection automatically.
- Replace notification webhooks with a phone destination picker supporting notify entities and phone notification actions.
- Add one immediate, persisted hardware-control switch to Overview, with input checks and stop/clear behavior on disable.

## 4.0.5 — Restore built-in installation forecasts

- Fetch the original Open-Meteo KNMI weather at the HA home location; no prepared forecast service is needed.
- Restore all four installed PV planes, original front/rear corrections and separate roof AC / shed DC forecasts.
- Restore household pattern learning from persisted measured background demand, with the original recent-history baseline.

## 4.0.4 — Configure the confirmed installation directly

- Remove the house-demand source, quarter-hour type and charger-phase information dropdowns.
- Calculate house demand and P1 quarter-hour energy internally, and read phases from the existing charger selector.
- Remove house-demand and phase-count sensor fields, including when loading old configurations.

## 4.0.3 — Existing P1 and go-e measurement support

- Accept P1 quarter-hour demand in W/kW with explicit conversion to imported energy.
- Calculate house demand from separate import/export, signed grid power or total consumption.
- Reuse the go-e phase selector without an extra phase-count sensor; wait for mode readback after switching.

## 4.0.2 — Visual settings and Home Assistant entity pickers

- Add a Settings page with searchable entity selectors, friendly names, current states, units and compatible-domain filtering.
- Configure connections, measurements, actuators, physical limits, readiness and tariffs through forms backed by the existing JSON file.
- Discover HA entities through the server-side Supervisor proxy, including in demo mode; credentials stay on the server.

## 4.0.1 — Automatic starter configuration

- Create the selected JSON configuration file on add-on startup if it is missing, including in demo mode.
- Bundle the complete example in the installed package and enable writes to the app configuration folder.
- Support the same first-file creation for standalone `--config` use; document where to edit it on HA.

## 4.0.0 — Joint EV/ESS architecture

- Replace the V3 application with the fresh joint seven-day EV/ESS MILP and independent responsive control.
- Add causal source accounting, scoped peak approvals, conditional solar tasks and explicit best-effort outcomes.
- Persist immutable decisions and observations; validate current state before publication and reconcile after restart.

## 3.0.0b3 — Dashboard explanations and measured planning quality

- Integrate archived history, EV/ESS/requirement/job selection, stage schedules, input changes and energy/cost evidence into Overview and Planning through authenticated Home Assistant ingress.
- Add isolated, bounded GUI counterfactual jobs, including ESS charging/discharging restrictions; preserve per-device control permissions and prevent diagnostics from changing live plans.
- Record objective improvements, solver node counts, warm-start results and stage quality metrics.

## 3.0.0b2 — Focused V3 corrections

- Correct non-quarter-hour trip withdrawals; keep conservative departure constraints.
- Add explicit storage charging windows separate from state requirements.
- Report economic counterfactual bounds, gaps and incomplete-solve limitations.

## 3.0.0b1 — Initial V3 preview

- Replace weighted scheduling refinement with bounded economic, robustness, operating-quality, stability and deterministic stages; retain the electrical model and fast safety controls.
- Add structured EV requirement provenance, generic jobs/storage, checksummed snapshots, decision diffs, offline replay/counterfactual CLI and focused dashboard evidence/session inspection.
- Initial preview hardware authorization was superseded by the per-device permissions in 3.0.0b2.

## 0.31.16 — Optional one-shot go-e charger reset

- Optional EV charging-fault reset after a confirmed no-power episode; reset at most once before a supervised charging retry.
- Persistent charging failure prevents further automated retries; no recovery notification is emitted.
- All reset settings are in the existing EV configuration group.

## 0.31.15

- Remove one-off MILP limit/thread benchmarks, their add-on options, background worker and diagnostic sensor publishing.
- Revert HiGHS to a fixed single-thread setting based on the 1/2/4-thread benchmark results.

## 0.31.14

- Verify EV charging is stopped using go-e power measurements before sending a phase-mode change.
- Wait 10 seconds after a phase-mode change before resuming charging, and block another physical change for 10 minutes.
- Hold the current phase at a safe current where possible during the lockout; otherwise stop charging.

## 0.31.13

- Shift the secondary MILP preferences toward delaying discretionary grid imports, while retaining EV session consolidation.
- Set default secondary solve limit to 30 seconds, with configurable 5–120 seconds; keep 30-second economic solve.
- Compare seven-day monetary accounting for economic and selected solutions, including import/export and ESS terminal value.

## 0.31.12

- Add an opt-in, one-shot benchmark of MILP tie-break limits at 10, 30, 60 and 120 seconds.
- Run the fixed planning snapshot in a separate, terminate-on-shutdown process and report the four outcomes.

## 0.31.11

- Limit the EV scheduling tie-break to 10 seconds within the existing 30-second overall solver budget.
- Add EV session-start variables only after the economic solution has been computed.
- Report separate economic and selected schedules (charging, starts, early-grid use and SoC ranges).

## 0.31.10

- Prefer fewer EV charging sessions within the existing €0.01 near-optimal economic band.
- Prefer earlier EV charging when equivalent; retain a weak tie-break for postponing grid imports.
- Use continuous EV session-start variables without additional binary variables.

## 0.31.9

- Treat configured EV charging-power loss as an EV availability fault after grace expires while connected.
- Isolate fast-dispatch and control-health diagnostic HTTP failures from hardware commands and retry failed dispatch cycles.
- Fix cooldown event spam; suppress repeat alerts once per episode and record recoveries without phone notifications.

## 0.31.8

- Add optional daily energy monitoring and two P1 capacity-peak inputs.
- Read configured daily or cumulative counters; use a persisted power-derived estimate when absent.
- Publish dashboard-only energy and peak sensors without modifying planner or control health.

## 0.31.7

- Export planned background and scheduled EV power separately for stacked-area dashboard charts.

## 0.31.6

- Publish the contiguous EV charging execution segments for the HA timeline, with energy and peak power.

## 0.31.5

- Renames internal planner types and methods to remove obsolete shadow terminology.
- Renames the plan status display name and corrects planner-only diagnostic metadata.
- Retains legacy Home Assistant entity IDs and stored InfluxDB schemas for compatibility.

## 0.31.4

- Fixes two Ruff E501 line-length violations in notification diagnostics; no runtime behavior changes.

## 0.31.3

- Stops treating delayed HA setpoint echoes as ESS write failures; retains service-call error and safety handling.
- Diagnoses an EV that remains plugged in, commanded to charge and below 100 W for 90 seconds.
- Suppresses phone alerts for brief health transients; exposes a bounded recent-event history for dashboard diagnostics.

## 0.31.2

- Adds pytest-asyncio to development dependencies so CI can execute the new async dashboard tests.

## 0.31.1

- Fixes Ruff UP037 in the MILP history writer annotation.

## 0.31.0

- Exports all 672 MILP intervals across seven Home Assistant daily plan entities for the full schedule view.
- Archives each adopted plan interval in InfluxDB 3 for historical plan-versus-actual comparisons.
- Historical writes run outside the MILP execution path, and database failures do not interrupt live control.

## 0.30.3

- Suppresses transient startup control notifications until the initial MILP attempt finishes.
- Evaluates current health at startup completion and reports persistent failures and later recovery.
- Exposes startup completion and startup-specific suppression count in notification diagnostics.

## 0.30.2

- Fixes the v0.30.1 CI Ruff failure by ordering the notification-test imports correctly.

## 0.30.1

- Adds optional Home Assistant notifications for live-control health transitions, including degraded operation, ESS safe fallback and recovery.
- Supports direct mobile-app notification services such as `notify.mobile_app_phone` through app configuration.
- Sends notifications only for alert-worthy health failures and recovery; a normal EV disconnect is not treated as a phone alert.

## 0.30.0

- Adds a 45-second live-input freshness watchdog for the grid, ESS and EV state used by hardware control.
- Drives the ESS to 0 W when critical ESS/grid inputs are stale or unavailable and stops the EV when its live state is unsafe.
- Adds bounded ESS setpoint acknowledgement retries and bounded go-e command retries, followed by a 10-second safe fallback.

## 0.29.0

- Adds guarded real EV charger control through configurable go-e current, phase-mode and force-state entities.
- Applies MILP EV commands as whole-ampere 1-phase/3-phase charging states and keeps EV control disabled unless explicitly enabled.
- Preserves the previous safe phase-switch sequence: stop charging, change phase mode, wait 3 seconds, set current, then resume.

## 0.28.1

- Changes whole-number Supervisor options to integer schema types to avoid silent numeric drift in the app UI.
- Adds `sensor.energy_manager_configuration_status` with the effective loaded ESS/EV whole-number options.
- Keeps runtime numeric handling and ESS/EV control behavior unchanged.

## 0.28.0

- Adds guarded real ESS hardware control through a configurable Home Assistant number setpoint entity.
- Converts the canonical ESS sign (positive discharge) to the Victron setpoint sign (negative discharge), clamps to the configured charge/discharge limits and rounds to the existing 10 W setpoint step.
- Uses the live P1 grid deviation for real ESS feedback, with a 100 W deadband, instead of the shadow-only EV-load substitution used before hardware control.

## 0.27.2

- Fixes the remaining v0.27 CI failure by aligning the planner cadence test with the asynchronous fast-dispatch architecture.
- Actuator-command publication remains covered by the dedicated fast-dispatch tests.

## 0.27.1

- Fixes the v0.27 CI Ruff failure by removing an unused `FastDispatchResult` import.

## 0.27.0

- Decouples MILP solving from live Home Assistant input processing so a 7-day replan no longer blocks fast dispatch updates.
- Runs fast shadow dispatch on an independent 1 Hz control loop using the latest coalesced Home Assistant state.
- Publishes the fast-dispatch sequence number, configured control interval and whether a MILP solve is in progress.

## 0.26.0

- Adds a fast shadow dispatch layer that tracks the current MILP grid-power target on every live Home Assistant state update.
- Replaces the measured EV load with the MILP-planned EV load when evaluating shadow dispatch, so a not-yet-controlled EV does not create a false ESS correction.
- Calculates the ESS power needed to absorb live grid/load/PV deviations and clamps it through the existing ESS actuator limits.

## 0.25.1

- Clarifies multi-trip EV validation diagnostics by replacing the misleading `outside_window_energy_kwh` field with `scheduled_after_deadline_kwh`.
- Adds `charging_during_away_windows_kwh` as a separate validation metric for actual charging while the EV is unavailable.

## 0.25.0

- Adds a recurring weekly EV trip schedule with configurable weekdays, departure/return times, hard departure SoC and expected trip energy.
- Generates every matching hard departure milestone inside the seven-day planning horizon plus one soft terminal preferred-SoC target.
- Models EV battery energy explicitly in MILP, including charge efficiency, battery-capacity bounds and expected trip-energy withdrawals at departure.

## 0.24.2

- Clarifies EV task diagnostics by publishing the hard minimum SoC and the soft preferred SoC separately.
- Publishes preferred AC/battery energy alongside the hard energy-by-deadline requirement.
- Keeps `target_soc_percent` as a compatibility alias and explicitly marks its role as `preferred`.

## 0.24.1

- Fixes the v0.24 CI Ruff failure by wrapping the EV minimum-runtime expression to the configured line-length limit.

## 0.24.0

- Splits the EV policy into a hard minimum SoC by departure and a soft preferred SoC target.
- Keeps the existing `target_soc_percent` as the preferred target and adds optional `minimum_soc_percent`; when omitted, the minimum defaults to the preferred target so existing installations preserve their current behavior.
- Lets MILP satisfy multiple cumulative EV energy-by-deadline milestones in one seven-day plan.

## 0.23.0

- Makes the HiGHS MILP the sole authoritative shadow planner and removes the portfolio/deadline scheduler from planning.
- Uses a 10-minute normal replan cadence with immediate replans for forecast/task/actuator changes, material ESS SoC deviation and significant unexpected background-load changes.
- Gives MILP a 30-second total solve budget: the economic stage has first claim on the full budget and the early-value tie-break receives whatever wall-clock budget remains.

## 0.22.1

- Warm-starts the second-stage early-value MILP from the complete feasible first-stage economic solution.
- Adds diagnostics showing whether the warm start was accepted and whether the published result came from the economic stage or the early-value tie-break stage.
- Keeps the economic objective, EUR 0.01 tolerance, three-day time-preference half-life, validation rules and planner authority unchanged.

## 0.22.0

- Adds independent post-solve validation for MILP interval timing, AC balance, ESS SoC/power limits, DC curtailment, discrete EV charging states and energy-by-deadline task fulfilment.
- Adds a second MILP pass that keeps the economic objective within EUR 0.01 of the first-stage economic result and then prefers earlier realized energy savings using an exponential three-day time-preference half-life.
- Publishes separate first-stage/tie-break solve times, validation results, task fulfilment checks and seven-day cost breakdowns for both the existing v0.20 reference plan and the MILP result.

## 0.21.0

- Adds a non-authoritative seven-day MILP evaluation using HiGHS/highspy alongside the existing v0.20 scheduler.
- Jointly models the current EV deadline task, ESS charge/discharge, grid import/export, AC/DC PV allocation, ESS SoC and monthly capacity-tariff peak while using the same economic objective as the active shadow planner.
- Keeps discrete EV whole-ampere 1-phase/3-phase operating states and configured ESS power/SoC limits as hard constraints.

## 0.20.0

- Extends the internal shadow planning horizon from 48 hours to 7 days while retaining the existing 24 h and 48 h views.
- Changes the economic objective and terminal ESS valuation to use the full 7-day horizon and adds 7-day plan-cost diagnostics.
- Replaces the v0.19 per-increment greedy EV search with a bounded portfolio search whose candidate count does not grow proportionally with every 15-minute slot in the horizon.

## 0.19.1

- Fixes the v0.19 CI lint failure by importing `Callable` from `collections.abc` on Python 3.13.

## 0.19.0

- Makes the configured economics influence the shadow EV schedule for the first time.
- Scores candidate EV charge allocations in EUR using projected import cost, export revenue and incremental capacity-tariff exposure while preserving the EV energy-by-deadline requirement as a hard constraint.
- Adds terminal ESS value to the optimizer objective so a candidate is not rewarded for ending the 48-hour horizon with an artificially depleted battery; usable terminal energy is valued at the import cost it can subsequently avoid.

## 0.18.2

- Separates tariff effective time from the time a tariff revision is recorded, so backdated tariff profiles can be stored safely.
- Reuses tariff revisions by profile ID instead of assuming the newest database timestamp is the configured profile.
- Adds historical tariff lookup by effective time and preserves later genuine tariff changes.

## 0.18.1

- Fixes CI lint failures in the v0.18 economic-accounting test suite by keeping module imports at the top of the test module.

## 0.18.0

- Adds read-only economic accounting for the existing shadow plan without changing task or ESS scheduling behavior.
- Tracks the current billing month's 15-minute grid-import peak using legacy five-minute history as an estimate and higher-resolution live observations for newly completed quarter-hour windows.
- Persists completed live capacity windows in InfluxDB so later restarts can retain the higher-resolution result.

## 0.17.1

- Adds an explicit `valid_from_utc` setting to tariff profiles so historical economics use the tariff's real effective date instead of merely the time Energy Manager first observed the configuration.
- Keeps first activation as a fallback only when no explicit effective timestamp is configured.

## 0.17.0

- Adds the first planner economics foundation without changing the v0.16.1 shadow scheduling behavior.
- Adds configurable marginal import energy cost, export revenue, capacity-tariff rate and capacity-tariff billing floor.
- Keeps economics disabled until all planner-relevant tariff values are configured; no placeholder prices affect planning.

## 0.16.1

- Fixes pre-control net-power diagnostics so scheduled task load is included in interval net power, deficit energy and peak deficit.
- Keeps the ESS/grid projection behavior unchanged; it already included scheduled load correctly.
- Adds regression coverage that a feasible EV task is never under-allocated after discrete charger-step quantization, including at 226 V.

## 0.16.0

- Adds the first shadow task scheduler: planner tasks can now contribute scheduled load to the 15-minute planning horizon.
- Schedules the current EV energy-by-deadline task from its earliest start using physically feasible whole-ampere 1P/3P charging steps; this is a deadline-feasibility baseline, not an economic optimizer.
- Keeps the existing raw background/PV deficit metric unchanged while exposing task energy through `scheduled_load_kwh`.

## 0.15.0

- Adds the first generic planner task model while keeping scheduling and hardware control disabled.
- Adds an EV target-by-departure task generated from live connection/SoC state and runtime policy settings.
- The EV task exposes earliest start, departure deadline, target SoC, required battery/AC energy, interruptibility and simple max-power feasibility.

## 0.14.0

- Adds the first generic actuator power-command contract while keeping all hardware writes disabled.
- Planner requests use actuator IDs plus requested power; actuator-specific code translates them into feasible dry-run commands.
- ESS dry-run commands enforce configured charge/discharge power limits and SoC boundaries.

## 0.13.0

- Adds the first generic read-only actuator registry for planner-facing device capabilities.
- Moves the ESS planning envelope behind an ESS actuator snapshot instead of passing ESS configuration directly into the planner.
- Adds an EV actuator snapshot with connection state, SoC, present charging power and configurable 1-phase/3-phase charge limits.

## 0.12.0

- Adds the first read-only ESS resource projection to the shadow planner.
- Uses current ESS SoC plus configurable capacity, SoC limits, charge/discharge power limits and efficiencies.
- Separates AC-coupled roof PV from DC-coupled shed PV so shed energy must pass through the ESS/inverter path before serving AC loads.

## 0.11.0

- Adds the first read-only shadow planner foundation.
- Aligns the rolling background-load forecast and PV-potential forecast onto one 15-minute timeline.
- Keeps a 48-hour internal horizon and publishes compact 24/48-hour summaries plus the next three hours of intervals.

## 0.10.2

- Scores all candidate load models on the same common set of valid forecast intervals for each horizon.
- Keeps one accuracy score set; no duplicate native/common model scores are exposed.
- Keeps `coverage` and `issue_coverage` as separate availability diagnostics for each model.

## 0.10.1

- Makes horizon energy accuracy the primary background-load backtest criterion instead of pointwise wattage MAE.
- Adds mean absolute total-energy error, signed energy bias and integrated absolute timing mismatch in kWh.
- Adds mean and p90 15-minute peak-load underprediction diagnostics for capacity-tariff risk.

## 0.10.0

- Added a runtime rolling-origin backtest for the background-load predictor; no household-specific correction constants are compiled into the application.
- Evaluates the current EnergyManager model against three simple baselines: persistence, same time yesterday and same time last week.
- Measures 1 h, 3 h, 6 h, 12 h and 24 h forecast MAE, bias, p90 absolute error, energy MAE and coverage.

## 0.9.3

- Treats stale EV charging-power history as 0 W after the existing 15-minute freshness window, instead of dropping the entire background-load sample.
- Keeps the stricter stale-value rules for grid, ESS and PV sources so sensor outages are not silently stretched into fake historical power.
- Uses a new derived-history recipe ID so the full archived source range is rebuilt automatically without re-importing the legacy source rows.

## 0.9.2

- Rebuilds legacy house/background history on a complete five-minute timeline instead of requiring every source to have written in the same bucket.
- Carries recent historical source values forward for up to 15 minutes to bridge normal sparse Home Assistant state updates.
- Treats stale values within ±50 W as inactive and resolves them to 0 W, allowing long zero periods such as PV at night, no export, idle ESS and an unplugged/idle EV to remain reconstructable.

## 0.9.1

- Added optional username/password authentication for the legacy InfluxDB 1.x backfill source.
- Uses HTTP Basic authentication when legacy credentials are configured.
- Keeps unauthenticated legacy sources supported by leaving both credential fields empty.

## 0.9.0

- Added incremental historical backfill from the legacy Home Assistant InfluxDB 1.x database into EnergyManager's InfluxDB 3 database.
- Reuses configured Grid, ESS, Solax PV and EV charging entity mappings; source entity IDs are never hardcoded.
- Archives only signals EnergyManager currently uses, as normalized five-minute source history in `legacy_power_source`.

## 0.8.0

- Added optional InfluxDB 3 persistence using a restricted database read/write token.
- Added `sensor.energy_manager_database_status` for connection and migration health.
- Background-load samples now persist indefinitely in InfluxDB while the current baseline model keeps a 35-day active training window.

## 0.7.0

- Added persistent sampling of canonical background-load power every five minutes.
- Added a 15-minute rolling background-load forecast for the future planner.
- The baseline model learns robust time-of-day patterns, then weekday/weekend and same-weekday behavior as history grows.

## 0.6.0

- Added canonical instantaneous AC house-load power derived from grid net power, Solax AC PV and normalized ESS AC power.
- Explicitly excludes the DC-coupled shed MPPT from the house-load balance so shed PV is not double-counted.
- Added known controllable-load power; v0.6 starts with measured EV charging power.

## 0.5.1

- Clamp small negative EV charging-power readings between -100 W and 0 W to zero.

## 0.5.0

- Replaced the fixed 20:15 day-ahead snapshot workflow with a continuously refreshed rolling forecast.
- Extended the PV horizon to today plus seven full future calendar days.
- Switched Open-Meteo to `knmi_seamless`, using KNMI HARMONIE AROME in the near term and ECMWF beyond it.

## 0.4.1

- Fixed Python 3.13/Ruff import placement for `Mapping`.
- Re-published the v0.4 predictor release under 0.4.1 after the 0.4.0 CI failure.

## 0.4.0

- Added the first Python predictor: a four-plane Open-Meteo PV forecast.
- Migrated the existing three-plane physical PV calculation into the app and added the 6.18 kWp shed plane.
- Added separate front/rear group calibration seeded from August-October 2026 production history.

## 0.3.1

- Re-published the v0.3 house-state release after missing source files were added to the repository.

## 0.3.0

- Added grouped runtime configuration for Grid, ESS, PV and EV inputs.
- Added a normalized internal House State with per-input validity, observation time and source metadata.
- Added ESS SoC/power, separate PV powers, EV SoC/connection/charging-power inputs.

## 0.2.0

- Replaced the single grid-power input with separate momentary import and export entities.
- Added canonical net grid power (`import - export`), with positive values meaning import and negative values meaning export.
- Added separate normalized import/export diagnostic sensors.

## 0.1.0

- Initial Home Assistant app skeleton.
- Internal Home Assistant REST API access through the Supervisor proxy.
- Home Assistant WebSocket state subscription for one configured grid-power entity.
