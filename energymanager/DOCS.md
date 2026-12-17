# Configure the EnergyManager Home Assistant app

## Upgrading from V5

Version 6.0.0 keeps the existing app slug, configuration mount, storage selection and ingress port. A fresh demo default does not disable previously saved hardware authority. Check automatic update settings and external automation before a version becomes available. Do not start the new version against production data until migration is authorized and outputs are independently inhibited.

Keep an offline copy of the exact installed V5 image, its configuration, options and consistent store. Verify restoration on a copy. Follow the [transition and recovery procedure](docs/RUNBOOK.md#v6-transition-and-recovery). V6 reads compatible history. The legacy Plan comparison tolerance setting is retained for configuration compatibility and has no effect on V6 selection. Historical plans and approvals do not by themselves authorize execution. Confirm measured progress, permissions and device state before enabling control.

## Start in demo

A new installation starts in demo mode with hardware control off. Open the app and use **Settings** to configure it. Search entity pickers by friendly name or entity ID. They show current states and units and filter compatible entities. The app uses the built-in Supervisor connection.

The app edits the selected JSON file, by default `/config/energymanager.json` inside its config mount. A missing file is filled using the starter configuration. Existing files are preserved on startup. Save makes a backup and validates the changes. Restart to apply ordinary mappings. Switch to **configured** in the app's Configuration tab once installation inputs are ready. Starter values require review for the actual installation.

## Connect measurements and devices

In **Measurements**, map the P1 import, export, and current-quarter demand sensors. Keep custom mappings where applicable. House demand is calculated from measured powers. In **Actuators**, map the go-e fixed-phase selector once. Use **EV and charger** for readiness settings, the cumulative go-e Total energy (`eto`) sensor for delivery, and the fault-recovery fields for raw status and optional recovery. Follow the [installation checklist](docs/RUNBOOK.md#configure-the-installation) for entity roles and units.

The shared banner’s hardware switch applies immediately. The EV tab has its own hands-off switch. Confirm exclusive controller ownership, valid measurements and actual stopped/idle state before enabling hardware control during authorized commissioning. EV hands-off allows external charger control while ESS remains independent. See [hardware authority](docs/specifications/LIVE_CONTROL.md#hardware-authority).

## Calendar and history

The EV tab owns trip editing. **Calendar connection** optionally adds Google synchronization. Follow the [callback and proxy procedure](docs/RUNBOOK.md#calendar-callback-and-proxy-boundary) if configuring public callback/push. Open Diagnostics for pending decisions, errors and downloads. Its tab turns orange for a decision and pulses red for an active error. With reduced motion, red stays steady. Diagnostics can check available history and prepare a planning dataset for download.

Times follow the installation clock. On the autumn clock change, a new entry during the repeated hour uses the earlier match. Existing times keep their original meaning.

SQLite is the default. V6 accepts an optional masked **PostgreSQL connection string** for a deliberately prepared shared database. Leaving the option blank with no standalone environment override keeps SQLite. For migration or a return to an older image, use [backup and rollback](docs/RUNBOOK.md#backup-recovery-and-rollback) and the [backend contract](docs/specifications/PERSISTENCE.md#backend-selection-and-ownership). Old V3 options/data are not imported automatically.
