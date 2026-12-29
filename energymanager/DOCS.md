# Configure the EnergyManager Home Assistant app

## Database setup and recovery

Version 6.2.15 uses PostgreSQL. If you already use PostgreSQL, keep the same database and login. If you previously used a local file, back it up before upgrading. Existing files are left untouched. History and control settings do not move automatically. See [backup and rollback](docs/RUNBOOK.md#backup-recovery-and-rollback).

- For **configured** mode enter the app login in **PostgreSQL connection string** under the HA app's Configuration tab. Use the [prepared database](docs/RUNBOOK.md#prepare-a-shared-postgresql-database) with Recorder and EnergyManager in separate schemas.
- For **demo** enter a **Demo PostgreSQL connection string** for a [separate database](docs/RUNBOOK.md#demo-database) named `energymanager_demo`. You can still edit the configuration without a demo database.

If the connection fails, open or reload EnergyManager. The diagnostic page shows the problem. You can edit file settings. History, planning, device control and external services are unavailable. Correct the database connection and choose **Retry connection**. Restart the app if you changed its HA options. Once the normal dashboard returns, verify the measurements, physical device state and ownership before turning the master hardware switch back on. Recovery never turns it on for you.

## Upgrading from V5

V6 keeps the existing app slug, configuration mount and ingress port. A fresh demo default does not disable previously saved hardware authority. Check automatic update settings and external automation before a version becomes available. Do not start the new version against production data until migration is authorized and outputs are independently inhibited.

Keep an offline copy of the exact installed V5 image, its configuration, options and consistent store. Verify restoration on a copy. Follow the [transition and recovery procedure](docs/RUNBOOK.md#v6-transition-and-recovery). V6 reads compatible history. The legacy Plan comparison tolerance setting is retained for configuration compatibility and has no effect on V6 selection. Historical plans and approvals do not by themselves authorize execution. Confirm measured progress, permissions and device state before enabling control.

## Start in demo

A new installation starts in demo mode with hardware control off. Open the app and use **Settings** to configure it. When connected, search entity pickers by friendly name or entity ID. They show current states and units and filter compatible entities. The app uses the built-in Supervisor connection.

The app edits the selected JSON file, by default `/config/energymanager.json` inside its config mount. A missing file is filled using the starter configuration. Existing files are preserved on startup. Save makes a backup and validates the changes. Restart to apply ordinary mappings. Switch to **configured** in the app's Configuration tab once installation inputs are ready. Starter values require review for the actual installation.

## Connect measurements and devices

In **Measurements**, map the P1 import, export, and current-quarter demand sensors. Keep custom mappings where applicable. House demand is calculated from measured powers. In **Actuators**, map the go-e fixed-phase selector once. Use **EV and charger** for readiness settings, the cumulative go-e Total energy (`eto`) sensor for delivery, and the fault-recovery fields for raw status and optional recovery. Follow the [installation checklist](docs/RUNBOOK.md#configure-the-installation) for entity roles and units.

The shared banner’s hardware switch applies immediately. The EV tab has its own hands-off switch. Confirm exclusive controller ownership, valid measurements and actual stopped/idle state before enabling hardware control during authorized commissioning. EV hands-off allows external charger control while ESS remains independent. See [hardware authority](docs/specifications/LIVE_CONTROL.md#hardware-authority).

## Calendar and history

To plan drives, open **EV → Calendars → Connection** and choose a dedicated writable Google calendar. Drive edits go straight to Google. During an outage, EnergyManager uses previously confirmed drives only through the dates shown. Timed SoC goals work independently. Switching calendars copies nothing. Disconnecting removes drives from the plan and leaves Google events intact.

If just one referee drive appears, check the event in Google and use **Regenerate drives** to complete the pair. Follow the [callback and proxy procedure](docs/RUNBOOK.md#calendar-callback-and-proxy-boundary) if configuring public callback/push. Open Diagnostics for pending decisions, errors and downloads. Its tab turns orange for a decision and pulses red for an active error. With reduced motion, red stays steady. Diagnostics can check available history and prepare a planning dataset for download.

Times follow the installation clock. On the autumn clock change, a new entry during the repeated hour uses the earlier match. Existing times keep their original meaning.
