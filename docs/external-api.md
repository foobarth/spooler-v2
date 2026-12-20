# Moved

This page is now part of the user guide: [`guide/docs/api.md`](../guide/docs/api.md), published at https://spooler-v2.github.io/guide/api/.

## 3.0 null values

The 3.0 canonical printer state (WebSocket `printer_update`, the plugin API `core.printers`/`core.prints`, and any new fields in this API) uses `null` for a value that is unknown or cannot exist on a printer, while a reported `0` stays `0`. During the #186 compatibility window the old versionless `GET /api/printers` payload keeps the 2.x `0`/`""` defaults through a translation, and external API v1 keeps its documented response shapes (`gcode_pauses` stays `[]` when Spooler never saw the file). See [`guide/docs/api.md`](../guide/docs/api.md#versioning-and-compatibility).
