# Deferred work

These entries record intent and open decisions. Implementation authority is tracked in [WORK_STATE.md](WORK_STATE.md). To locate the current behavior, use the [architecture routes](ARCHITECTURE.md#documentation-routing).

## Planning, forecasts and economics

### ARCH-001 — Forecast quality and horizon

Assess forecast accuracy and actual value by lead time, with usable data and coverage-qualified results. Keep the current horizon until evidence supports changing it. Future confidence treatment, forecast improvement and unconstrained-duration modeling are open. Use comparable inputs and distinguish solver limitations from forecast quality. See [Forecasting](specifications/FORECASTING.md) and retained research in [Verification](VERIFICATION.md).

### ARCH-002 — Temporal resolution

Revisit the current interval resolution only if a demonstrated issue warrants it. Measure any effect on peak, device transitions and deadline feasibility.

### ARCH-007 — Advanced forecasting

Foundation-model or other advanced ML ideas need substantially more evidence. No model, minimum dataset or training approach is selected.

### ARCH-016 — Dynamic tariff comparison

Discussion only. Establish current-contract baseline, meter SMR3 status and usable quarter-hour history. Comparison method, source, unpublished-price fallback and any charging policy changes remain open. Dated tariff cards are reference material.

### ARCH-017 — Dynamic peak headroom

Consider time/weekday-specific headroom for unplanned consumption. Establish risk/cost value and interaction with actual reserve before selecting a rule.

### ARCH-020 — Adaptive plan-update frequency

Evaluate variation-based replanning frequency and avoid forecast noise starving computation or causing unnecessary churn.

### ARCH-033 — Deadline risk and paid readiness

Deferred. Assess whether advancing work carries diminishing risk value and how much grid cost is justified before future PV. Include partial progress, variable power, recovery margins, expensive early procurement and the option of waiting. Ordinary V5's bounded readiness preference remains the shipped policy. Do not treat it as a risk model.

### ARCH-034 — Battery wear model

Omitted from ordinary V5. If reconsidered, distinguish cycle wear and calendar/SoC exposure, temperature and physical loss. A possible discharge-throughput fee needs asset-specific marginal evidence, consistent stock value and protection against double counting.

### ARCH-036 - Configurable V5 planning request budget

Deferred pending implementation authorization. This supports investigation of recurring V5 planning timeouts. Solver performance research and changes to the optimization model are outside this item’s scope.

Verified on published main, EnergyManager 5.0.2 (`a1cca4b`). The HA add-on option and installation Settings both allow up to 600 seconds. `worker.py:17` defines `MAX_REQUEST_SECONDS = 120.0`, and `service.py:591` and `service.py:637` use it for request deadlines. `planner.py:518` and `planner.py:563` independently cap the wall deadline and budget at 120 seconds. `service.py:1507` reports the policy value as `planning_activity.budget_seconds`, which can differ from the enforced allowance. [Planning](specifications/PLANNING.md#requests-and-prior-authority) documents the current ceiling.

- Honor the effective configured budget across its supported range, including values above 120 seconds. Review and document precedence between the HA add-on option and the installation policy. Startup reads the option into the CLI budget, while configured mode constructs its policy from the installation JSON.
- Use one absolute monotonic deadline from before snapshot construction through model construction, feasibility search, optimization, independent validation and application admission, including the candidate archive acknowledgement required for activation. Derive stage allowances from the time remaining.
- Preserve cancellation, worker termination and reaping, supersession, validation and actuation safeguards. Keep late or superseded candidates as diagnostic evidence only and preserve still-valid prior authority.
- Make the frontend and diagnostics reflect the effective budget for the specific request. Update the [Planning](specifications/PLANNING.md), [Inputs](specifications/INPUTS.md), [Frontend](specifications/FRONTEND.md) and [Diagnostics](specifications/DIAGNOSTICS.md) contracts where affected.
- Add deterministic regression tests using a fake clock and stubbed planning or admission work. Cover budgets below and above 120 seconds and at 600 seconds, configuration precedence and effective-budget reporting, expiry during admission, and cancellation or supersession without waiting for long solver runs.

## EV and ESS

### ARCH-003 — Trip-energy calibration

Automatic route distance has shipped. Real temperature compensation, vehicle efficiency/conditioning and scope of any retained trip-history evidence remain deferred. Preserve explicit goals and distinguish measured from estimated energy. The user prefers avoiding a new trip-history collection requirement.

### ARCH-008 — ESS reserve commissioning

Confirm effective native SoC limit, GX mode, setpoint meaning, delivered power near the proposed lower limit and response timing before choosing the installation reserve. Evaluate successive events, lost solar headroom and refill cost using the same peak-protection baseline. See [ESS](specifications/ESS.md) and [reserve evidence](VERIFICATION.md#ess-reserve-historical-screen-arch-008).

### ARCH-021 — Charging across restarts

Require a verified independent charger-enforced energy/time limit, including full HA/host outage and explicit authority revocation, before considering unattended continuation. Existing recovery retains the shutdown contract in [Live control](specifications/LIVE_CONTROL.md#startup-shutdown-and-recovery).

### ARCH-024 — ESS minimum SoC display

Review placement and meaning of an ESS minimum reference line in the graphs, including the distinction between ordinary and reserve limits.

### ARCH-027 — ESS session classification

Define how scheduled sessions exclude routine fast-loop activity. Keep ordinary balancing in power history. No display classification has been selected.

### EV-A014 — Independent planning progress

The user retained this UI correction and withheld implementation handoff. See [EV follow-ups](proposals/EV-FOLLOWUPS.md).

## Appliance and heating

### ARCH-004 — DHW scheduling and calibration

Keep existing heating control and account for its demand as household load. Defer thermal scheduling. The [Altherma proposal](proposals/ALTHERMA.md) holds accepted integration direction, DHW requirements and hardware/telemetry uncertainties.

### ARCH-005 — Manual appliance scheduling

Retain manual-start/deferred-start suggestions, earliest start/latest finish, confirmed fixed commitments, profile/background separation, and handling for unplanned runs as future work. Bosch management has shipped. Generalized appliance/program operations are in the [appliance library proposal](proposals/APPLIANCE-LIBRARY.md). Mazak duration, mode transitions and interruptibility remain open.

### ARCH-006 — Automatic recognition of running appliances

Defer generic circuit-based run recognition distinct from dedicated Bosch feedback. Determine recognition, coverage and safe treatment of uncertain remaining load.

### ARCH-015 — Air compressor detection

Identify measurement source, criteria and potential use of detection before implementation.

## Presentation and diagnostics

### ARCH-012 — Broader goals and progress redesign

The existing 24-hour Overview and full Planning behavior are in [Frontend](specifications/FRONTEND.md#overview-planning-and-ev). Defer further redesign until requirements are specified.

### ARCH-013 — Unsaved native Settings drafts

General refresh behavior is specified in [Frontend](specifications/FRONTEND.md#native-and-standalone-clients). Review the reported native navigation/refresh loss across in-flight loads, saves, explicit discard and keyboard/scroll state. The full retrofit remains deferred.

### ARCH-014 — Command and composite history

Mapped EV sensor history has shipped. Separate commanded, estimated or composite history still needs design with clear provenance and a natural action where a real HA entity exists.

### ARCH-018 — Task-profile visualization

Recording review and task planned-power presentation have shipped. Defer broader comparisons and presentation of task energy/profile evidence. Keep actual/estimated/planned distinctions.

### ARCH-019 — Main task energy source

Define classification and display for tasks with several sources. Maintain quantitative source and measurement/estimate provenance.

### ARCH-023 — Complete energy and power breakdown

Specify scope, categories and presentation. Keep measured, planned and model-derived data distinct.

### ARCH-031 — Date and time retrofit

Accepted convention with deferred implementation. See [date/time proposal](proposals/DATE-TIME.md).

### ARCH-032 — Diagnostics page

Revisit removal or redesign and what must happen to dataset access first. The currently shipped [Diagnostics contract](specifications/DIAGNOSTICS.md) remains applicable.

### ARCH-035 — Persistent task history

Proposed. Ordinary V5 already carries logical-work, delivery and acknowledged progress across compatible continuations. Future work is the durable history and presentation of executed past tasks alongside accepted future tasks and observed power. Real pauses, authority revisions and unavailable evidence must remain visible. Reuse archived measurements and intents where suitable. The historic detail/retention model and separate plan comparison view are open. See [Planning](specifications/PLANNING.md#logical-work-and-handover).
