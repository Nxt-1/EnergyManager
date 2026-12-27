# EnergyManager

EnergyManager plans EV charging, household battery dispatch and supported appliance work for Home Assistant. It uses electricity prices, device and peak limits, forecasts and user requirements. The fast controller checks current evidence and authority independently of planning.

The active application is [EnergyManager](energymanager/README.md). For installation and Settings, use the [Home Assistant app guide](energymanager/DOCS.md). The [native dashboard guide](energymanager-dashboard/README.md) covers the optional managed dashboard and its loader.

## Development

- [Project instructions](AGENTS.md) and [architecture routes](energymanager/docs/ARCHITECTURE.md)
- [Working state and published baseline](energymanager/docs/WORK_STATE.md)
- [Setup, verification, release and rollback](energymanager/docs/RUNBOOK.md)
- [Verification evidence](energymanager/docs/VERIFICATION.md) and [release notes](energymanager/CHANGELOG.md)

Use the runbook to prepare the external environment and run the scoped local fixture. EnergyManager requires PostgreSQL. A fresh installation opens with control disabled. [Configure the database](energymanager/DOCS.md#database-setup-and-recovery) for the selected mode. Review the [V5 upgrade precautions](energymanager/DOCS.md#upgrading-from-v5) where applicable.

Historical V3 contracts and experiments are in [Git at 1d42084](https://github.com/Nxt-1/EnergyManager/tree/1d420848cdbb57e50169b552c178947343a5d494/docs). Current rollback requirements are in the [runbook](energymanager/docs/RUNBOOK.md#backup-recovery-and-rollback).
