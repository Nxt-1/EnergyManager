# Date and time presentation retrofit

Status: Accepted
[ARCH-031](../BACKLOG.md#arch-031--date-and-time-retrofit) remains deferred for notifications and human-readable reports.

Both dashboards implement the [shared local date and time rules](../specifications/FRONTEND.md#display-and-source-attribution), including inputs, charts, dialogs and history. Apply the same DD/MM/YYYY and 24-hour clock convention to the remaining human-facing text. Preserve unambiguous interchange metadata and machine timestamps.

Check representative US and European browser locales, date round-trips and both DST ambiguity and nonexistent local times.
