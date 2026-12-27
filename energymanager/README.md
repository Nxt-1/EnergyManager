# EnergyManager application

The EnergyManager Home Assistant app provides joint EV, ESS and managed Bosch planning. It reads pushed HA inputs for live control and forecasts independently. The standalone and native dashboards share Overview, EV, Appliances, Market, Diagnostics and Settings.

Start with the [app and installation guide](DOCS.md). The [native dashboard guide](../energymanager-dashboard/README.md) explains its optional managed dashboard. [Release notes](CHANGELOG.md) list version changes.

When upgrading from V5, review the [V5 upgrade safeguards](DOCS.md#upgrading-from-v5). The installed V6 application uses one joint planner. A rollback restores the previous installation as a unit.

## Development and review

Use the [runbook's development environment](docs/RUNBOOK.md#local-development-workspace-and-completion-based-cleanup) and [synthetic previews](docs/RUNBOOK.md#synthetic-application-previews) for local work. Consult [architecture routing](docs/ARCHITECTURE.md#documentation-routing) for behavior and [verification evidence](docs/VERIFICATION.md) for tested scope.

PostgreSQL is the only database. Demo and tests use isolated databases. Review [backup and rollback](docs/RUNBOOK.md#backup-recovery-and-rollback) before an authorized installation change. Historical V3 options and data require separate handling.
