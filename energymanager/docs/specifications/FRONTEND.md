# Frontend

**Approved V6 target · [F6 closed 15 December 2026](../research/V6_PACKAGE_4.md).** The published [V5 contracts](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) remain in force. Implementation and verification are pending.

This specification owns shared presentation and interaction. The feature owner defines data meaning and write authority. Read [Inputs](INPUTS.md) for measurement provenance, [EV](EV.md) for EV/calendar actions, [Appliances](APPLIANCES.md) for recording/managed runs and [Diagnostics](DIAGNOSTICS.md) for the dataset.

## Native and standalone clients

Both clients remind the operator to save the credential recovery key until confirmation in Settings. Reveal it only on an explicit protected action. When restored encrypted credentials cannot be opened, offer recovery or confirmed manual setup before starting the controller. See [credential ownership](PERSISTENCE.md#credential-ownership).

The native HA dashboard strategy uses the installed loader and release-owned frontend assets. The loader discovers the app through the authenticated Supervisor API, establishes or renews standard ingress and reads `/api/dashboard` for bootstrap protocol, version, mode and active mappings. Serve dependent assets consistently under the release version. Keep credentials and unsaved installation data out of the response. The standalone dashboard shares implementation with native Overview, EV, Appliances, Market, Diagnostics and Settings. Follow the [native dashboard setup](https://github.com/Nxt-1/EnergyManager/blob/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager-dashboard/README.md) and preserve personal dashboards.

When PostgreSQL is unavailable, both clients show a database error, **Retry connection** and the file settings editor. Keep secrets server-side. Disable live discovery, history, planning, hardware and external actions. Reject requests from an older dashboard with a prompt to reload. Successful recovery returns to the ordinary dashboard with master control off.

Keep interactive state while refreshing data. Compact polling/live transport must respect focused editors, graph engagement, selected history, active dialogs and unsaved settings. Handle out-of-order responses and preserve acknowledged writes. Routine state reads do not start diagnostics jobs. The app owns dispatch/permission state. Native sensor transport supports HA history and genuine exposed readings. Rendering a widget cannot bypass guarded actions.

Share recent dashboard data across native tabs in memory for the same HA connection, user and add-on runtime. Reuse the view markup and immutable accepted plan by ID. Show recent state immediately with current HA readings and revalidate in the background. Preserve the displayed graph and session pair during a strategy review. Share bounded, time-scoped history and dated daily totals. Keep editor drafts and specialised page requests local to their views. Invalidate previous state reads on writes. Never persist dashboard responses in browser storage.

## Browser requests and mutations

Offer gzip for larger state, graph history and static dashboard responses when the client accepts it. Preserve cache directives and vary by accepted encoding. Keep compression off the control loop.

Use a 15-second request deadline in both clients. Failed automatic state reads back off by 2, 4, 8, 16, then 30 seconds. An explicit read refresh may bypass that delay. The native loader may renew ingress and retry a GET on 401. Never automatically replay a browser mutation, including manual recalculate, a settings or permission change and a device action. A timeout, lost network response or unreadable response can mean that the server already applied it. Preserve any applicable edit draft and direct the user to check current state before manually retrying. A later failed read must not undo an acknowledged mutation. Server-side reconciliation and planning retries follow their own contracts.

## Messages and errors

Use short, neutral wording in both dashboards and phone alerts. Keep familiar terms such as EV, ESS, SoC, W and kWh. Start with the outcome, then give a specific action or say what is waiting or retrying. Avoid first-person wording, internal identifiers, API paths and raw exception names in user messages. Retain the relevant details in diagnostic evidence. The connection error copy action includes the operation without the query string. Distinguish an unconfirmed action from failure and check the current state before retrying.

Show an EV pause once when the charger and controller report the same stop. Keep independent faults, actual power and active transitions visible. Name the missing reading. Show a [vehicle SoC warning](EV.md#vehicle-soc-warnings) alongside measured charging when the estimate remains usable. The upcoming goals list does not imply a forecast shortfall.

Direct decisions and failed plan updates to Diagnostics. Show the scope, local deadline, peak and cost when available. Do not imply approval or confirmed delivery from a request.

## Display and source attribution

Show concise labels, units, accessible names and status evidence. On Overview, use blue for ESS, green for EV and the same red for grid power and the monthly peak. Keep text, legends or other cues alongside colour. In charger diagnostics, colour each field independently. Red denotes a reported fault, green a confirmed OK state, and the normal theme text colour denotes neutral settings, waits or stops. Mark stale and unknown values unverified. A latched incident can be red while fresh charger error code 0 is green. Use W for displayed instantaneous power and kWh for energy. Plot ESS charge positive and discharge negative, with backend AC sign described in [Inputs](INPUTS.md#meter-boundaries). Distinguish actual measurements, derived estimates, accepted plans and intended commands. A measured value/state with a mapped HA source opens its genuine standard more-info/history action by mouse, keyboard or touch. Route derived values to genuine contributors when applicable. Estimates and requests have no invented sensor history. Standalone explains history availability.

Show current readings independently when another tile has unavailable inputs. Distinguish stale and unavailable readings. Label House as a derived estimate. Show actual local-day totals when their measured baselines are valid. Label frozen estimates.

For each [daily total](INPUTS.md#meter-boundaries), show the measured subtotal even with gaps. Use a dash when there is no usable reading. Mark a gap of more than one second in total with ◐. A failed refresh keeps previous values from the same day and mode, marked ◐ with their original times and a retry message. Show the last covered time and any gap or update issue on hover and in the accessible label. Keep P1 meter validity independent. Never freeze stale readings into the first day-end estimate.

Both dashboards show installation-local times on a 24-hour clock (HH:mm), regardless of browser language or timezone. Use DD/MM/YYYY when the day matters, including history, deadlines and date entry. A current or clearly dated context only needs the time. For a range, show the date once within a day and include both dates across midnight. Calendar grids and axis ticks may use shorter labels when the surrounding view supplies the date. Market delivery slots follow the Brussels market calendar.

Use seconds for individual diagnostic records, reading freshness, fault times, precise graph inspection and short intervals where minutes would hide the boundary. Keep elapsed durations separate. Omit raw timestamps, zone names, offsets and repeated-hour labels in visible text, including tooltips, dialogs and sensor lists. Preserve the original precision and offsets in the stored data, API and downloads.

Keep calendar dates independent of timezone conversion. Omit the installation timezone field from Settings and leave its configuration unchanged when saving. Preserve the exact instant for unchanged values. For new entries choose the earlier matching instant in a repeated hour and reject nonexistent local times. Support direct entry, the shared calendar and clock, cancel, clear and focus return for [dataset periods](DIAGNOSTICS.md#workflow). [ARCH-031](../BACKLOG.md#arch-031--date-and-time-retrofit) tracks the remaining scope outside the dashboards.

## Overview and EV

Overview shows live measurements, Power viewer, Scheduled sessions, battery SoC and Forecast costs & energy assets in that order. Use the full content width. Keep the seven-day cost breakdown at the bottom, independent of graph navigation. Omit the separate Planning tab and both goal cards. Keep drive and timed SoC goal management in EV, including editing and removal beyond the seven-day schedule. Distinguish estimated trip energy from readiness including reserve.

Keep explanations with the relevant task or session. Omit the generic plan explanation, separate session and pause list and decision history from Overview. Select EV and ESS segments directly on the timeline. Omit the separate EV schedule range under the banner. Keep fault history in the EV and charger card and [schedule downloads](DIAGNOSTICS.md#schedule-downloads) in Diagnostics. A planning attention item retains its direct evidence download.

Show forecast cash, stock-adjusted comparison and preferences separately. A task reason identifies its origin and goal. Timing/source/permission explanations describe the accepted evidence. Coincident traces alone do not establish causality. EV task details show planned power over actual intervals, with measured and planned series differentiated. Preserve EV/ESS charge contributions with quantities, uncertainty and provenance: direct measurement, allocated source, estimate or unknown. Keep valid capacity-version provenance when converting old kWh to SoC.

### Diagnostics attention

Keep outstanding decisions, shortfalls, shared EV progress warnings and planning failures in Diagnostics. Omit the attention card from Overview. Keep approval actions, expiry checks, incident details and evidence downloads available. Show a failed attempt once with the current schedule. Preserve dedicated hardware, connection and EV incident alerts.

Use the existing Diagnostics navigation icon or standalone tab label. Show steady orange for a pending choice and slowly pulse red for active errors, including unresolved EV incidents. Errors take precedence. Keep red steady with reduced motion. Restore the theme when clear. Limit native styling to the active EnergyManager dashboard. The planning icon is independent.

### Shared planning banner

On all six tabs of both dashboards, show the planning icon at the far left before the page title and any EV status. Keep the master hardware switch, Recalculate and Add goal in the same positions. On narrow screens the actions share a second row. Keep the separate EV hardware switch on the EV tab. Show the selected date range under the Power viewer title. Preserve hardware readiness, error and incident messages. Show each [HA command error](INPUTS.md#home-assistant-responses) alongside any unrelated warning.

Use an outlined circle with a green check for an accepted usable plan, a rotating orange arrow during calculation or replacement, a red exclamation mark for failure or no usable plan and grey dots while waiting for initial data or startup checks. Respect reduced motion. Changes to planning activity and the icon details must not move page content. The icon reports planning status independently of the hardware switch.

Hover, keyboard focus or tap reveals details. Show the current stage and elapsed time once started. Omit the configured limit. Show local acceptance time and calculation duration when available, including the previous acceptance time during calculation. Set `plan_accepted_at` on successful runtime handover. Never infer it from the schedule start, archive write or restoration time. Label a restored plan separately. Distinguish an actual planning timeout from an unresolved result. Show the retained failure reason and whether the previous schedule remains active for the EV or ESS, including expiry and disabled hardware control. Keep the attempt download separate from the current schedule in [Diagnostics](DIAGNOSTICS.md#schedule-downloads).

Keep the [manual replacement action](PLANNING.md#requests-and-prior-authority) available as Restart during calculation. Preserve usable accepted progress during calculation. Distinguish a checked time-limited result, planned service, approval and measured delivery. See the [EV page contract](EV.md#ev-page-and-charging-status) for device-specific controls.

Show replacement and cancellation separately from failure. Keep the operating plan distinct from a staged candidate, a pending confirmation, an unconfirmed activation and a historical result. Show the applicable [rejection incident](PLANNING.md#rejection-retry-and-escalation), reason, retry or escalation and recovery. If saved instructions cannot be restored, show why and whether fresh acceptance is needed.

The shared [EV trip calendar](EV.md#trip-calendar-and-synchronization) reflows its toolbar and calendar sidebar on narrow displays. Calendar events and issue entries open the same details by pointer or keyboard. Keep time-grid labels inside the colored event, truncating as needed with a visible issue marker. Preserve event position, duration, drag and resize targets. Include the full title, time range and issues in accessible names and details, including on touch screens. When Google is unavailable, show the last complete read and the end of its coverage. Keep cached events readable, disable editing and identify incomplete referee pairs. Closing details returns focus to the originating event or issue entry when available. The **Issues** controls provide a focus target when the originating item has disappeared.

### Strategic ESS timeline

On Overview, keep the previous plotted plan, scheduled sessions and their details together while the new plan's strategy review task is running. With no previous pair, wait for the review before showing the new forecast. Publish the pair on the next refresh after the task ends, including partial results, timeout, cancellation or failure. Only the latest accepted plan can replace the pair. Clear it if the plan is removed. Use the current task's lifetime for `strategic_pending`, independent of the stored review status. Keep live observations, other dashboard data and control current.

On both dashboards fill the ESS lane in Scheduled sessions across the visible power graph range. Follow navigation, zoom and plan changes. Split history from the future at the current instant. Use the actual constituent periods of [supported strategic groups](ESS.md#strategic-activity-evidence), including gaps. Show one primary colour per period. Identify it through the accessible name, tooltip and segment details. Omit the legend beneath the lane. Resolve overlaps in the order below for display only.

| Label | Colour | Evidence |
|---|---|---|
| Peak protection | Red | Controller request for peak support or a protective charging pause |
| Reserve recovery | Diagonally striped red | Recovery from a measured reserve deficit |
| Peak preparation | Orange | Advance charging for a later quarter, including both `anticipatory_quarter_reduction` and `quarter_protection` |
| Creating solar headroom | Yellow | Releasing capacity for forecast solar production |
| Economic charging | Green | Tariff shifting |
| Preserving energy | Purple | Holding energy for later use |
| Normal operation | ESS blue #007ac2 | Routine solar charging, household supply or idle time within confirmed coverage |
| Unavailable | White with a subtle outline | Missing, restricted or inconclusive evidence |

Use the displayed accepted plan and its matching review for future activity. Split the timeline at reviewed interval boundaries. Within reviewed periods, show normal operation wherever no relevant strategy applies. Outside those periods, retain supported purposes and leave the rest unavailable. Limit incomplete review notices to the affected periods. For older reviews without interval coverage, only a completed review establishes normal operation.

Show [recorded controller intent](ESS.md#strategic-activity-evidence) up to the current instant. Join adjacent periods with the same strategy and purposes across plan changes. Include recent changes while the graph archive is cached. Use the same coverage rule for historical plan purposes. An explicit peak override remains visible even without a review. Leave only unknown strategy white and explain restrictions in details. The Power viewer shows actual execution independently.

Support tap, click and keyboard access to the segments. Start the compact dialog with Planned or History and the local time range. List each strategy once, with a square matching its lane colour and pattern before the name. Place its short explanation and supported energy or state of charge directly underneath. Stack overlapping purposes in display order and show each shared quantity once. In history, identify controller intent and distinguish additional planned purposes. Any recorded state of charge is independent of intent. Never imply confirmed execution. Leave the power profile and Power levels dropdown out of ESS details. Distinguish energy retained, released and stored. Keep financial results, alternative schedules and raw technical data out of these details. Retain technical evidence in Diagnostics. No additional graph annotations or default notifications.

## Market

Show two Brussels delivery days starting today or earlier. Provide previous, next and return-to-today actions. Plot signed [Elia](PERSISTENCE.md#belgian-market-archive) steps in c€/kWh at archived resolution with touch, pointer and keyboard inspection. Keep gaps open. Distinguish pending publication from retries. Mark now when visible.

Centre headings over the plotted days. Use Today and Tomorrow without dates in the current view and dates in history and tooltips. While tomorrow’s publication is pending, show **Tomorrow · expected at 13:00** before 13:30 Brussels time and **Tomorrow · awaiting publication** from 13:30. Use the same wording in the Diagnostics summary. When complete, show **Tomorrow** above the chart and **Tomorrow published** in Diagnostics. Keep missing counts, partial data, retries and unavailability distinct. Omit publication status from the legend.

Remember Wholesale or My tariff ([estimated import](ECONOMICS.md#informational-import-estimate)) in browser-local storage only. Default to Wholesale without a valid preference and keep switching available if storage fails.

Show the first day's low, average and high over known intervals with partial counts, plus current price or, in history, next-day average. Highlight the selected cheapest contiguous 1, 2 or 4 elapsed hours by duration-weighted average across both days. Start at interval boundaries, from now for today's view. Skip incomplete windows. Prefer the earliest tie. Show unavailability explicitly. Preview tariff edits in the inspected interval's breakdown.

## Graph history and quarter peaks

Title the power chart **Power viewer**. Power, Scheduled sessions and battery SoC share the same range. **Now** follows the two preceding and four upcoming hours. **24h** follows the next 24 elapsed hours. **7d** fits the displayed plan from its first interval through its last, or the next 168 hours without a plan. Previous and next shift by the displayed span. Manual navigation clears the active preset. Label the horizontal axis **Time** and the vertical axis **Power · W**. The legend identifies the five power series. Show a peak forecast warning only when applicable. Overview supports previous and next range buttons, Now, horizontal pan, wheel zoom, mobile/touch inspection and selectable text. Preserve series identity, readable legends, current-quarter shading, actual gaps and cursor interactions. Show history times in the installation time zone. Historical points retain measurement sources. Keep gaps local to the affected series and interval. Retain valid neighbours and break the line when a plotted bucket contains both observations and a gap. The continuous-trace point budget can be exceeded by these run boundaries within the bounded history range. Never fabricate zero for gaps or interpolate unavailable battery stock. Old records use archived capacity where possible, with labelled fallback. Archive queries remain bounded and independent of control.

The measured monthly peak is a step series from its mapped source, including zeros, month resets and missing history. Apply each reading at its recorded timestamp. When a bounded graph bucket cannot preserve all transitions, leave a gap rather than shifting or inventing steps. Keep the recorded peak independent of the [billable notice baseline](ECONOMICS.md#measured-monthly-peak-notices). Draw the peak in heavier long red dashes (17 px / 9 px at 3 px) with lighter normal power traces and a faded forecast segment. Keep its monthly label. Forecast peak starts at the recorded peak and rises when a planned quarter average exceeds it. Show current-quarter average and its projection separately. Use actual energy/prefix and independent P1 projection where available. Keep alternating quarter shading, current-quarter emphasis and the quarter-end marker. The current-quarter reading belongs to the right of the monthly peak in the Grid box, with a red icon and native history for the genuine mapped quarter sensor. Valid grid figures remain visible when EV values are unknown.

## Notifications

Apply notification configuration on restart. The optional HA destination supports notify entities or phone-specific actions. All EnergyManager phone alerts enter the [persistent queue](PERSISTENCE.md#incident-continuity). Attempt delivery immediately in a background task and revisit failed alerts every five seconds independently of planning and control. Without a destination retain local evidence and mark phone delivery unconfigured. Count only HA service acceptance as handoff. Receipt on the phone remains unknown.

Recheck actionable alerts against the current incident, calendar issue or verified choice. Withdraw superseded, dismissed and expired requests. Replace unsent EV feedback and planning warnings with their recovery messages. For a lost HA connection report the local loss and restoration times and duration on recovery. If the warning is still queued, send only the summary. Preserve measured peak episodes even across month boundaries. Deliver each [washer ready alert](APPLIANCES.md#washer-ready-alert) through the same queue, including when no program was armed. Google Calendar schedules its own event reminders.

For a [proven conflict](PLANNING.md#conflicts-and-pending-decisions) notify the configured phone and expose the same evidence in the application. Identify the affected requests, deadlines and incompatible conditions. Show verified alternatives, each change, completion or residual shortfall, forecast cost and applicable quarter limits. Keep pending choices current. Show time remaining to act where known, consequences of waiting and any changed or withdrawn options. State when no verified option is available. Label an unresolved search separately. A phone notice, opening a review or dismissing it cannot change authority.

Group related options while distinguishing independently selectable approvals from a genuinely joint [consent scope](ECONOMICS.md#consent-and-certificate-lifecycle). Show the supporting work, affected quarters, expiry and status. Bind the response to the reviewed revision. Do not apply a stale choice. Keep conflict, pending authorization, rejected-plan escalation and measured-peak notices distinct. Deduplicate repeated displays of the same incident without hiding materially changed evidence. While a choice is being rechecked, keep the question and orange indicator visible with a disabled action. Do not report that no alternative exists merely because measurements moved.

Before submitting or applying a response check the current option identity, scope and revision. Reopen current evidence when stale. Show the effect on each affected requirement and any independent work that can continue. No action follows from a timeout, receipt, silence or dismissal. Show only the current validity of a conditional grant, separately from the measured peak and automatic ceiling. Preserve [incident identity and handoff status](PERSISTENCE.md#incident-continuity) through restart.
