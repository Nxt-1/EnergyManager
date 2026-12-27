# EnergyManager architecture

EnergyManager builds a joint household energy plan for the EV, ESS and supported managed appliances. It uses forecasts and requirements to plan, and current device and meter evidence to decide what can actually execute. Home Assistant supplies measurements and device interfaces. The application owns planning, control authority, durable plan evidence and its dashboard data.

The [published 5.0.12 specifications](https://github.com/Nxt-1/EnergyManager/tree/8fde9f46b0e19c047f6d3e852849e160665c943a/energymanager/docs/specifications) describe the previous release. The specification links below open the [approved V6 target specifications](research/V6_PACKAGE_4.md). F6 is closed. [F7 closed](research/V6_F7_CASES.md#final-f7-assessment) for representative offline qualification. The unchanged pending statements in the twelve specification headers describe the F6 checkpoint. For current delivery gates see the [approved F8 plan](research/V6_F8_WORK_PLAN.md). In the qualified offline build, configured and demo requests and CLI solves enter `planner.Planner` and the same continuous joint engine under `src/energymanager/v6`. Follow `capture`, `planning` and `decisions` into `publication`, then `service.Application`, activation in `store`, and independent live control. Optional explanations run after admission. [Integration evidence and retirements](research/V6_F7_CASES.md#package-6-evidence) were approved with the [qualification corrections](research/V6_F7_CASES.md#package-7-evidence). See [work state](WORK_STATE.md) for the latest confirmed installation, outstanding commissioning checks and current authority.

## Component relationships

1. **Inputs and forecasts.** Home Assistant supplies a validated live cache, with direct P1 evidence for grid protection. Forecasts are prepared independently. A calculation captures an immutable view of observation, forecast, goals, capabilities, permissions and execution context.
2. **Planning.** The worker searches one joint physical model across electricity production, household demand, vehicles, storage and managed work. It returns candidates and evidence. Validation, current-authority admission and durable activation determine which candidate can supply dispatch targets.
3. **Control.** The independent fast controller applies the accepted plan within current authority, measurement quality, device and quarter-hour limits. Charger acknowledgements and measured energy govern delivery. Structural changes can invalidate an instruction or trigger a new calculation. A forecast revision can wait for the next scheduled calculation.
4. **Persistence.** The app keeps frozen decision evidence and activation state. PostgreSQL is the only database. Configured mode shares a database with HA Recorder under separate ownership. Demo has its own database. An outage leaves only the web diagnostics and settings available. Hardware requires manual re-enabling after recovery. Historical queries and diagnostics run independently from control.
5. **Presentation.** The native and standalone dashboards expose the same accepted plans, source measurements, estimates and actions. The app owns settings and dispatch authorization. The Diagnostics export preserves evidence in a portable archive.

## Global invariants

- Physical limits, authorization, availability and required service are constraints. The financial and preference scores rank feasible options. A requested peak extension or an advisory result confers no dispatch authority.
- Separate observation, forecast, accepted instruction, command intent, acknowledgement and measured delivery. A service-call success is evidence of the call. Availability, protocol progress and energy credit use their own evidence.
- Preserve original decision inputs, digest and protocol version. Replanning adapts the future. It does not rewrite recorded history, renew an allowance or revive elapsed commands.
- Keep the responsive control path independent of solver, weather and historical queries. Retain prior instructions only while they remain admitted and usable under current limits.
- Use common units and physical boundaries when combining data. Represent numerical values at their source boundary, and route presentation conversions to the frontend. Schedule over elapsed time with explicit local civil-time and billing rules. Preserve machine-readable instants and source timestamps.
- Use verified installation facts where a contract needs them. Shipped defaults, synthetic fixtures and estimates retain their provenance. Live HA, device operations, notifications and cutover require separate authority under [AGENTS.md](../../AGENTS.md).

## Documentation routing

Start with the owning row. Specifications link cross-contract dependencies. Work state, evidence and proposals can usually be read by section.

| Task | Start here | Read additionally when it applies |
|---|---|---|
| Planning lifecycle, goals, recalculation, admission or continuity | [Planning](specifications/PLANNING.md) | Model for search changes, control for dispatch/expiry, persistence for activation/recovery, EV or appliances for their goals |
| Balances, constraint encoding, solver or validation | [Optimization model](specifications/OPTIMIZATION_MODEL.md) | Planning for admission, economics for objective or permission changes, EV/ESS/appliances for physical constraints |
| Tariffs, inventory value, peak permission or charging source eligibility | [Economics](specifications/ECONOMICS.md) | Model for encoding, inputs for meter facts, live control for enforcement |
| Master switch, fast loop, protection or restart | [Live control](specifications/LIVE_CONTROL.md) | Inputs for freshness and P1, device owner for writes, persistence for recovery |
| Settings, measurements, P1 or HA connection | [Inputs](specifications/INPUTS.md) | Control for fail-safe use, forecasting for derived load, persistence for history ownership |
| Weather, solar, household model or near-term bias | [Forecasting](specifications/FORECASTING.md) | Inputs for quality/mappings, appliances for profile overlap, planning for snapshot/replanning effects |
| Stores, Elia market history, archive integrity, activation record or SQL analysis | [Persistence](specifications/PERSISTENCE.md) | Diagnostics for exported schema, planning/control for recoverable authority, runbook for backup or cutover |
| EV goal, trip/calendar, charger, fault or progress | [EV](specifications/EV.md) | Calendar work can start at [Trip calendar and synchronization](specifications/EV.md#trip-calendar-and-synchronization). Read control for authority, model for actuator timing and frontend for shared UI. |
| ESS dispatch, reserve, refill or inverter | [ESS](specifications/ESS.md) | Control and inputs for P1 interventions, model and economics for planned allocation, runbook for commissioning |
| Appliance recording, profiles or Bosch scheduling | [Appliances](specifications/APPLIANCES.md) | Forecasting for background separation, planning/economics for schedule and approvals, frontend for shared presentation |
| Layout, shared view, accessibility, history or native dashboard | [Frontend](specifications/FRONTEND.md) | Read the feature owner if the action or data meaning changes. Read inputs if measurement provenance changes. |
| Planning dataset coverage, privacy or export | [Diagnostics](specifications/DIAGNOSTICS.md) | Persistence for snapshot semantics, frontend for presentation, planning for decision evidence |
| Coordination, releases, setup, backup or rollback | [Runbook](RUNBOOK.md) | [Work state](WORK_STATE.md) for ownership and current authorization. Read the affected specification for operation-specific behavior. |
| Deferred or unimplemented architecture | [Backlog](BACKLOG.md) | Open the linked proposal and any active workpage from [work state](WORK_STATE.md) when that work is authorized. |
| Decision rationale or specific experimental evidence | [Decisions](DECISIONS.md) or [verification](VERIFICATION.md) | Follow the linked report or historical revision when the question requires it. |

## Maintaining the documentation

Update each requirement in its single authoritative location as behavior changes. Review dependent formulas, examples, references, links and acceptance criteria. Use stable identifiers where they help trace significant decisions or deployed interfaces. Contract-preserving refactors need no specification change. Recover superseded text from Git.

Keep future design in proposals with explicit status. After implementation and verification, move the contract to the specifications and link the evidence. Retire completed proposals and workpages after preserving unique requirements, rationale and evidence.

Keep [work state](WORK_STATE.md) current and the [backlog](BACKLOG.md) focused on deferred work. Preserve consequential rationale in [Decisions](DECISIONS.md) and reusable evidence in [Verification](VERIFICATION.md) or its linked report.

Resolve conflicting text from actual implementation, its verification and the applicable user decision. Escalate genuine policy conflicts. A release checkpoint does not establish physical installation behavior.

Run the [documentation checks](RUNBOOK.md#documentation-validation) after changes.
