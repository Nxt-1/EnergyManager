# Altherma integration

Status: Accepted
Implementation and commissioning deferred. See [ARCH-004](../BACKLOG.md#arch-004--dhw-scheduling-and-calibration).

## Selected direction

The installation is ERGA04EAV3 + EHVX04S23EJ6V with underfloor heating and DHW. Use DIY ESPAltherma and standard parts. The user reported buying Seeed ESP32-C6 boards and the connector, and selected two Adafruit non-latching Mini Relay FeatherWings (ADA-2895). Confirm exact board, firmware and definition support, wiring, pinout, installed telemetry and useful supply margins before commissioning. Relay delivery/installation is unconfirmed.

X10A monitoring and potential relay-based Smart Grid/thermostat requests are different interfaces. Monitoring does not establish writable temperature setpoints. The planned low-voltage control uses two independent COM/NO relay contacts at 3.3 V, one GPIO SET per input, with both de-energized corresponding to normal operation. Published regulator/component ratings supported the two-module supply estimate on the reference board. They do not verify the user's exact board, Daikin X10A supply, transient behavior, level shifting, wiring or local fallback. Verify loss-of-power, startup and stale-command behavior before adding control.

## DHW evidence and future contract

The user reported roughly 4 kW DHW peaks and identified the backup heater as the plausible source. The available electrical measurement is whole-unit power. Treat power-derived heater activity as inference. Validate it against synchronized DHW tank temperature, space/DHW mode and heater-stage evidence. Candidate ESPAltherma definitions expose R5T tank temperature, DHW setpoint, three-way valve and BUH/BSH stages. The exact hardware definition and exposed values remain unverified. A mode label or valve position alone does not prove active heat output. Current firmware support, supply and commissioning are open.

If scheduling is revisited, distinguish minimum usable hot water, comfort windows, optional surplus heat and disinfection. DHW minimum and comfort alone do not qualify for the higher automatic EV peak allowance under the earlier decision. Priority override and peak authorization are separate. Keep the requested deadline and report best effort when full service is infeasible. A genuine conflict may prioritize required EV departure while preserving DHW minimum where feasible. Disinfection policy, heater suppression, eligible writable modes, and thermal/comfort calibration remain open. Test weather-dependent efficiency against water temperature, PV availability, comfort and inertia before choosing a heating/cooling policy.
