# Configure the EnergyManager Home Assistant app

## Start in demo

The app starts in demo mode with hardware control off. Open the app and use **Settings** to configure it. Search entity pickers by friendly name or entity ID. They show current states and units and filter compatible entities. The app uses the built-in Supervisor connection.

The app edits the selected JSON file, by default `/config/energymanager.json` inside its config mount. A missing file is filled using the starter configuration. Existing files are preserved on startup. Save makes a backup and validates the changes. Restart to apply ordinary mappings. Switch to **configured** in the app's Configuration tab once installation inputs are ready. Starter values require review for the actual installation.

## Connect measurements and devices

In **Measurements**, map the P1 import, export, and current-quarter demand sensors. Keep custom mappings where applicable. House demand is calculated from measured powers. In **Actuators**, map the go-e fixed-phase selector once. Use **EV and charger** for readiness settings, the cumulative go-e Total energy (`eto`) sensor for delivery, and the fault-recovery fields for raw status and optional recovery. Follow the [installation checklist](docs/RUNBOOK.md#configure-the-installation) for entity roles and units.

The Overview hardware switch applies immediately. The EV tab has its own hands-off switch. Confirm exclusive controller ownership, valid measurements and actual stopped/idle state before enabling hardware control during authorized commissioning. EV hands-off allows external charger control while ESS remains independent. See [hardware authority](docs/specifications/LIVE_CONTROL.md#hardware-authority).

## Calendar and history

The EV tab owns trip editing. **Calendar connection** optionally adds Google synchronization. Follow the [callback and proxy procedure](docs/RUNBOOK.md#calendar-callback-and-proxy-boundary) if configuring public callback/push. Diagnostics can check available history and prepare a planning dataset for download.

SQLite is the default. V5 accepts an optional masked **PostgreSQL connection string** for a deliberately prepared shared database. Leaving the option blank with no standalone environment override keeps SQLite. For migration or a return to an older image, use [backup and rollback](docs/RUNBOOK.md#backup-recovery-and-rollback) and the [V5 PostgreSQL procedure](docs/RUNBOOK.md#prepare-a-shared-postgresql-database-for-v5). Old V3 options/data are not imported automatically.
