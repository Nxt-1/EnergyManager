# Frontend

This specification owns shared presentation and interaction. The feature owner defines data meaning and write authority. Read [Inputs](INPUTS.md) for measurement provenance, [EV](EV.md) for EV/calendar actions, [Appliances](APPLIANCES.md) for recording/managed runs and [Diagnostics](DIAGNOSTICS.md) for the dataset.

## Native and standalone clients

The native HA dashboard strategy uses the installed loader and release-owned frontend assets. The loader discovers the app through the authenticated Supervisor API, establishes or renews standard ingress and reads `/api/dashboard` for bootstrap protocol, version, mode and active mappings. Serve dependent assets consistently under the release version. Keep credentials and unsaved installation data out of the response. The standalone dashboard shares implementation with native Overview, Planning, EV, Appliances, Settings and Diagnostics. Follow the [native dashboard setup](../../../energymanager-dashboard/README.md) and preserve personal dashboards.

Keep interactive state while refreshing data. Compact polling/live transport must respect focused editors, graph engagement, selected history, active dialogs and unsaved settings. Handle out-of-order responses and preserve acknowledged writes. Routine state reads do not start diagnostics jobs. The app owns dispatch/permission state. Native sensor transport supports HA history and genuine exposed readings. Rendering a widget cannot bypass guarded actions.

## Browser requests and mutations

Use a 15-second request deadline in both clients. Failed automatic state reads back off by 2, 4, 8, 16, then 30 seconds. An explicit read refresh may bypass that delay. The native loader may renew ingress and retry a GET on 401. Never automatically replay a browser mutation, including manual recalculate, a settings or permission change and a device action. A timeout, lost network response or unreadable response can mean that the server already applied it. Preserve any applicable edit draft and direct the user to check current state before manually retrying. A later failed read must not undo an acknowledged mutation. Server-side reconciliation and planning retries follow their own contracts.

## Display and source attribution

Show concise labels, units, accessible names and status evidence. Across Overview and Planning, use blue for ESS, green for EV and the same red for grid power and the monthly peak. Keep text, legends or other cues alongside colour. In charger diagnostics, colour each field independently. Red denotes a reported fault, green a confirmed OK state, and the normal theme text colour denotes neutral settings, waits or stops. Mark stale and unknown values unverified. A latched incident can be red while fresh charger error code 0 is green. Use W for displayed instantaneous power and kWh for energy. Plot ESS charge positive and discharge negative, with backend AC sign described in [Inputs](INPUTS.md#meter-boundaries). Distinguish actual measurements, derived estimates, accepted plans and intended commands. A measured value/state with a mapped HA source opens its genuine standard more-info/history action by mouse, keyboard or touch. Route derived values to genuine contributors when applicable. Estimates and requests have no invented sensor history. Standalone explains history availability.

Show current readings independently of unavailable inputs for another tile. Make stale, settling and unavailable distinct. Show actual local-day totals when their measured baselines are valid. Label frozen estimates. Date/time uses installation-local meaning and explicit DST occurrence when needed. Existing pickers provide local entry on supported surfaces. [ARCH-031](../BACKLOG.md#arch-031--date-and-time-retrofit) owns the accepted uniform DD/MM/YYYY and 24-hour retrofit. Browser-locale Diagnostics inputs remain an implementation gap. Preserve machine-readable times and offsets.

## Overview, Planning and EV

Overview combines actual/planned power, measured and planned stock, active work and goals strictly in the future within the next 24 elapsed hours. Planning shows all relevant goals and the projected cost and energy-assets breakdown. Sort chronologically. Distinguish estimated trip energy from readiness including reserve. Only the earliest upcoming goal has the current charge/target bar, labelled with both kWh quantities and hidden when stock evidence is unusable. Later goals show applicable forecast readiness.

Show forecast cash, stock-adjusted comparison and preferences separately. A task reason identifies its origin and goal. Timing/source/permission explanations describe the accepted evidence. Coincident traces alone do not establish causality. Task details show planned power over actual intervals, with measured and planned series differentiated. Preserve EV/ESS charge contributions with quantities, uncertainty and provenance: direct measurement, allocated source, estimate or unknown. Keep valid capacity-version provenance when converting old kWh to SoC.

Planning activity provides stage/elapsed status and cancel/recalculate. Preserve usable accepted progress during calculation. Distinguish a checked time-limited result, planned service, approval and measured delivery. See the [EV page contract](EV.md#ev-page-and-manual-soc-presentation) for device-specific controls.

## Graph history and quarter peaks

Overview supports time navigation, Now, horizontal pan, wheel zoom, mobile/touch inspection and selectable text. Preserve series identity, readable legends, current-quarter shading, actual gaps and cursor interactions. History days use installation-local 23/24/25-hour boundaries. Historical points keep measurement sources. Never fabricate zero for gaps or interpolate unavailable battery stock. Old records use archived capacity where possible, with labelled fallback. Archive queries remain bounded and independent of control.

The measured monthly peak is a step series from its mapped source, including zeros, month resets and missing history. Apply each reading at its recorded timestamp. When a bounded graph bucket cannot preserve all transitions, leave a gap rather than shifting or inventing steps. Keep the recorded peak independent of the [billable notice baseline](ECONOMICS.md#measured-monthly-peak-notices). Draw the peak in heavier long red dashes (17 px / 9 px at 3 px) with lighter normal power traces and a faded forecast segment. Keep its monthly label. Forecast peak starts at the recorded peak and rises when a planned quarter average exceeds it. Show current-quarter average and its projection separately. Use actual energy/prefix and independent P1 projection where available. Keep alternating quarter shading, current-quarter emphasis and the quarter-end marker. The current-quarter reading belongs to the right of the monthly peak in the Grid box, with a red icon and native history for the genuine mapped quarter sensor. Valid grid figures remain visible when EV values are unknown.

## Notifications

Apply ordinary notification configuration on restart. The optional HA destination supports notify entities or phone-specific actions. Deduplicate per notice and destination. Failed delivery remains retryable under its owner policy. Without a destination retain local evidence and mark phone delivery unconfigured. HA service acceptance is distinct from physical receipt.
