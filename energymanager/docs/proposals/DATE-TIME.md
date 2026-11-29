# Date and time presentation retrofit

Status: Accepted
Deferred implementation under [ARCH-031](../BACKLOG.md#arch-031--date-and-time-retrofit).

Use DD/MM/YYYY with four-digit year and 24-hour time across both dashboards, inputs, charts, dialogs, history, Diagnostics, notifications and human-readable reports. Browser locale must not switch to US date order or AM/PM. Display in installation local time and label timezone/offset only where relevant to the decision, including DST ambiguity. Preserve unambiguous interchange metadata and machine timestamps. Share formatting and input behavior rather than add per-screen alternatives.

Check representative US and European browser locales, date round-trips and both DST ambiguity and nonexistent local times. Current UI behavior is tracked in [Frontend](../specifications/FRONTEND.md#display-and-source-attribution).
