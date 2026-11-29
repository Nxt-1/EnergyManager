# General appliance library

Status: Accepted
Deferred scope under [ARCH-005](../BACKLOG.md#arch-005--manual-appliance-scheduling). Preserve the existing [appliance recording and Bosch contracts](../specifications/APPLIANCES.md).

Allow a user-defined appliance with a predefined operating behavior, a named program with reviewed recordings, and a planned run with inputs appropriate to that behavior. Preserve existing identities, recordings and averages. Distinct cycles can be separate programs. Do not add a variants hierarchy. Initial manual scheduling direction is an uninterrupted program cycle, with the user starting it or setting a device delay. A confirmed manually arranged start becomes a fixed commitment. Supported operating choices, required fields and UX remain to be specified.

Confirmed deletion of a future program permanently removes its recordings, samples and average contributions. Confirmed deletion of an appliance cascades to its programs. Excluding a recording from an average preserves its evidence under the existing recording contract. No generic deletion UI or device control is implied by this decision.

Variable-duration or multi-mode equipment, thermal storage and controllable charging need their own reviewed behavior. They are not assumed to be fixed program cycles.
