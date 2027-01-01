---
sidebar_position: 11
sidebar_label: Plugins
---

# Writing a plugin

> The plugin contract (issue #144). Settings, secrets and plugin storage (§7),
> UI slots (§6, contract 1), the print-start check (its own contract 1) and
> notifications (§8) are in `api_version` 1. HTTP routes belong to the
> transport work (#184), so `core.http` is not here. A manifest declaring
> `[[ui]]` entries the core does not know is refused with that reason rather
> than loaded half-way.

A plugin is a directory under `DATA_DIR/plugins/<id>/` with a `plugin.toml` and a
Python entry module. Spooler validates the manifest, orders plugins by what they
require and calls `setup(core)`. A plugin reads state and reacts to occurrences;
it never imports Spooler modules and never owns delivery or lifecycle.

```toml
id = "org.example.print-log"     # dot-separated lowercase segments; unique namespace
name = "Print log"
version = "1.0.0"
api_version = 1
entry = "plugin.py"
requires = ["printer.layer"]     # capabilities, and `plugin:<id>` for another plugin
```

Plugin ids are stable, dot-separated lowercase namespaces: each segment uses
letters, digits, `_` and `-`, starts and ends with a letter or digit and is
1-32 characters; the whole id is 2-64 characters. Third-party plugins should
use their own reverse-DNS-style namespace (for example `org.example.print-log`).
The `spooler.` namespace is reserved for bundled Spooler plugins such as
`spooler.printer.elegoo.cc2`; a user-installed plugin declaring it is refused.

`requires` is not a load gate: a capability exists per printer, so a printer
that lacks one is reported in the activation report and the plugin degrades.
An unknown capability, a plugin that is not installed, a cycle, a forbidden
import or an `api_version` this build does not know refuses the plugin.

## When a plugin does not start

A plugin that is refused or fails never stops the others from loading, and the
reason is visible without the log: it becomes a `plugin/refused`,
`plugin/load_failed` or `plugin/disabled` record, and the diagnostics report
(**Report bug** at the foot of every page) has a `Plugins` section with each plugin's state
and, when it is not running, the error that stopped it. Both are shown to a
user with the `maintenance` permission only: a plugin error can name a file or
a printer, like the log tee; registered secrets and addresses are redacted from
these errors and logs. A removed or renamed plugin id is not mistaken for a
failure (uninstall is explicit).

## The core object

```python
def setup(core):
    core.on("lifecycle:start", on_start)
    core.on("event:print_started", on_started)
    core.on("event:print_complete", on_finished)
    core.on("event:print_cancelled", on_finished)
    core.on("event:print_error", on_finished)
    core.prints.on_change(on_record)
    core.printers.on_change(on_printer_changed)
```

- `core.on(name, handler)` is the only registration path. Names are
  `lifecycle:<name>`, `event:<name>`, `action:<name>` and `check:<name>`; an
  unknown name is refused at registration. A sync handler runs in the plugin executor, an async
  one on the loop; both have the same deadline (5 s, 10 s for setup/install/
  upgrade/start). Five consecutive failures of one handler disable the plugin.
- `core.prints` — `current(printer_id)`, `get(print_id)`, `recent(limit)`,
  `query(printer_id=..., from_ts=..., to_ts=..., result=..., material=...,
  text=..., reference=..., ended_after=..., newest_first=..., limit=...)`,
  `on_change(handler)`. Records are read-only snapshots. Every record has every
  key; `current_layer` and `total_layers` are `null` until the printer reports
  them and keep a reported `0`.
- `core.printers` — `list()`, `get(id)`, `capabilities(id)`, `on_change(handler)`
  (coalesced to at most one call per printer per second). Only canonical keys
  reach a plugin (a whitelist in `plugins/host.py`): no IPs, serials, camera
  URLs, raw `status`/`attrs` or protocol payloads. Every value is a deep copy.
  Every canonical key is always present; a value that is not known yet (or
  cannot exist on this printer) is `null`, while a reported zero stays `0`.
- `core.tasks.spawn(coro)` — cancelled at stop or suspend.
- `await core.tasks.to_thread(fn, *args, timeout=5.0)` — run a blocking
  function in the plugin executor off the event loop, under a deadline. On
  timeout it raises `TimeoutError` and abandons the worker thread (threads
  cannot be killed), matching the host's handler deadline discipline. Use it
  for blocking HTTP/filesystem calls from async handlers instead of the
  default executor.
- `core.cameras.picture(printer_id)` — an async read-only camera snapshot
  (`bytes | None`) for a printer when the camera feature is on; a generic
  capability used by channel/lifecycle plugins such as the bundled Telegram
  command bot.
- Lifecycle: `install`, `upgrade`, `start`, `stop`, `suspend`, `resume`,
  `settings_changed`, `printers_changed`, `capabilities_changed`, `uninstall`.
  Installation and upgrade are tracked by the host, not by the plugin. A
  suspended plugin carries the reason in the `suspend` payload.
- `setup` runs before `install`/`upgrade`/`start`: a handler cannot receive a
  signal before it exists. A failing `install`, `upgrade` or `start` handler
  disables the plugin (only `setup` can fail earlier, which marks it failed).
- Every signal has a payload version in the registry. Lifecycle payloads carry
  `plugin_id`; every event carrying a printer occurrence carries `printer_id`
  (`startup_complete` carries none). The occurrence's own details live in
  `data`; a plugin re-reads `core.prints`/`core.printers` rather than trusting
  them.

Read state; use occurrences only as a hint to re-read. `status_update` is a
frame stream and is not in the contract.

## Capabilities

`core.printers.capabilities(id)` returns every registry name with `True`
(supported), `False` (not supported) or `None` (not applicable, e.g. a file
capability). An unknown or removed printer gets every name as `None`, not an
empty object. Branch on these, never on a printer type.

A capability says whether a value can exist or a command is accepted; the
value says whether it is known. Reporting and control are separate names:

- **Reporting** — `temp_nozzle`, `temp_bed`, `temp_chamber`, `fan_part`,
  `fan_aux`, `fan_chamber`, `layer`. These gate the matching canonical keys
  (`*_temp`/`*_target`, fan effects, `layer`/`total_layer`). Without the
  capability the key is always `null`; with it, the key is a number once the
  printer reports one and `null` before the first reading or while offline.
  A reported `0` is a measurement and stays `0`.
- **Control** — `set_temp_nozzle`, `set_temp_bed`, `set_temp_chamber`,
  `set_fan_part`, `set_fan_aux`, `set_fan_chamber`, plus the action names
  (`move`, `home`, `home_axes`, `level`, `pid`, `shaper`, `upload`, `light`). A printer that can
  report a temperature (e.g. Moonraker or PrusaLink) does not automatically
  accept setting it; `control_available` reads the `control=True` names.
- `progress`, `time_elapsed` and `tray_slots` always exist and stay numeric
  (`0` when there is nothing to report yet). `phase` and `firmware_version`
  are `null` rather than `""`; `gcode_pauses` and `gcode_events` are `[]`
  when Spooler saw the file with none and `null` when it never saw the file;
  `slot_map` is the tool -> Canvas tray mapping the running print was started
  with, or `null` when no mapping is known.

This null rule is the canonical state (WebSocket `printer_update`, plugin
`core.printers` and `core.prints`). The old versionless `GET /api/printers`
route keeps the 2.5 `0`/`""` defaults during the compatibility window
through a translation, and external API v1 keeps its documented response
shape (`gcode_pauses` and `gcode_events` stay `[]` when the file was never seen).

## Printer drivers

A plugin can provide one printer protocol. Declare it in `plugin.toml` with a
`[driver]` block (the plugin API version stays `1`):

```toml
[driver]
type = "example"                 # lowercase letters, digits, '_' and '-' (max 32)
capabilities = ["temp_nozzle", "temp_bed", "layer", "light"]
label = "Example printer"        # optional catalog display name (fallback: manifest name)
manufacturer = "Example Inc."    # optional; device vendor for cards/Home Assistant
model = "Model X"                # optional; display model for cards/Home Assistant
access_code_label = "Access code"
access_code_required = true
access_code_hint = "From the printer"
model_hints = ["Example"]
experimental = false             # optional: mark an experimental driver in Settings
discovery = true                 # optional: the factory offers a network scan
```

The optional `label`, `manufacturer`, `model`, `access_code_label`,
`access_code_required`, `access_code_hint`, `model_hints`, `experimental` and
`discovery` fields let the catalog show a bundled driver that is still disabled (manifest
metadata only, no plugin code runs). After the plugin starts, the factory's own
descriptor metadata remains authoritative. `discovery = true` means the driver
factory implements the optional `discover(known_ips)` hook described below; a
plugin that declares it without the hook is refused at load.

- `type` is the persisted `printer_type` (and the value saved in
  `printers.json`). It must be unique. The legacy type names (`cc1`, `cc2`,
  `prusa`, `moonraker`) are reserved for bundled first-party driver plugins:
  CC1, CC2, PrusaLink and Moonraker ship as the bundled plugins
  `spooler.printer.elegoo.cc1`, `spooler.printer.elegoo.cc2`,
  `spooler.printer.prusa.prusalink` and
  `spooler.printer.klipper.moonraker`. The type is reserved and checked
  before an install/upgrade replaces a plugin. A duplicate id or driver type
  declared by both a bundled and a user plugin is refused for both copies.
- `capabilities` are printer capability names from `capabilities.py` (the
  short names, without the `printer.` prefix). Unknown names refuse the
  manifest.
- There is at most one `[driver]` per plugin.

During `setup(core)` the plugin must register one driver factory:

```python
def setup(core):
    core.drivers.register(ExampleDriver)
```

The factory receives one config dict (`id`, `name`, `ip`, `mainboard_id`,
`access_code`) and returns an object implementing the driver contract:

- `async connect(host)` opens the transport. It reports `host.connected()` and
  sends canonical snapshots with `await host.update(snapshot)` (and
  `host.mark_seen()`, `host.disconnect_reason(...)`, `host.file_list(...)`,
  `host.message(...)`, ...). `async close()` releases the transport and must be
  idempotent.
- Semantic operations (`pause`, `resume`, `stop`, `start_file`, `set_light`,
  `set_temperature`, `set_fan`, `move_axis`, `home`, upload/file operations,
  ...) return `True` or raise `core.drivers.DriverError("a readable message")`
  (capture the class in `setup(core)` if the driver class needs it). The core
  shows that message to the user; any other exception raised by a plugin
  driver operation is passed on with its message too. Operations a driver
  leaves undefined return `False` (unsupported). A driver refusing a start
  can also set `self.start_error` to the reason shown by the card and queue.
- The core owns connect/reconnect/backoff, the silence watchdog, the state
  machine, accounting, history, notifications and browser broadcasts. A
  plugin driver never imports Spooler modules and never opens a browser
  connection itself.
- The host also exposes generic slicer/file services so a driver needs no
  core imports: `host.cached_file_meta(filename)`, `host.parse_file_meta(path,
  filename)`, `host.filament_tools(meta)` and
  `host.make_upload_temp_path(prefix, suffix)`. Optional lifecycle hooks
  `reset_per_print_extrusion()` and `forget_stale_temperatures()` let a
  driver clear its own per-print or pre-outage state when the core resets
  accounting or drops stale readings. A driver whose protocol uses Canvas
  slot maps overrides `accepted_slot_map()` to return the `[{"t", "canvas_id",
  "tray_id"}]` mapping its last accepted start actually sent (or `None`); the
  core keeps it with the running print and shows it on the card.
- Optional network discovery: a factory with `discovery = true` declares
  `@classmethod async def discover(cls, known_ips)` and returns a list of
  `{"ip": "...", "name": "...", "id": "..."}` devices (`name` and `id` are
  optional; core adds the driver type, rejects malformed entries, skips
  `known_ips` and caps the result). Scans run in parallel with a 6 s timeout
  each; one failing provider never hides another's devices. A scan is an
  explicit user action, so a bundled discovery driver that is disabled only by
  its default is loaded for the scan and unloaded again afterwards (no enablement
  choice is saved); an explicit disable choice is respected.
  Every found printer is shown in the Add printer dialog and only added after
  the user confirms it (no silent auto-add, including when no access code is
  needed). Existing printers stay as they are. The CC1 plugin's UDP broadcast
  and the CC2 plugin's MQTT port scan are the reference implementations.

Optional descriptor metadata is read from attributes on the factory: `label`
(the type-list display name),
`limits`, `controls_verified`, `estimated_filament`, `tray_slots`,
`silence_timeout_s`, `retry_backoff`, `access_code_label`,
`access_code_required`, `access_code_hint`, `model_hints`, `experimental`,
`levelling_statuses`, `upload_unsupported_reason`, `firmware_tested`,
`firmware_notes` and `error_codes`. Optional `manufacturer` and `model` describe
the device for integrations such as Home Assistant. `retry_backoff` defaults to `true`; set it
to `false` for a fixed 5-second reconnect delay (as the PrusaLink, Moonraker,
CC1 and CC2 drivers do). Unknown metadata values are refused with the field
named. If the factory declares `capabilities`, it must match the manifest.

### The public driver SDK (`spooler_plugin`)

Driver plugins may import the standard-library-only `spooler_plugin` package
instead of Spooler's core modules (which remain forbidden). The bundled
PrusaLink plugin in `plugins/bundled/spooler.printer.prusa.prusalink/` is the
reference implementation; the bundled Moonraker plugin in
`plugins/bundled/spooler.printer.klipper.moonraker/`, the bundled CC1 plugin
in `plugins/bundled/spooler.printer.elegoo.cc1/` and the bundled CC2 plugin
in `plugins/bundled/spooler.printer.elegoo.cc2/` use the same SDK.

```python
import asyncio
from spooler_plugin import (
    DriverError, PrinterDriver, UploadError, first_num, forward_timeout,
    print_state_from_status_code, progress_percent, put_file,
    state_from_status_code, empty_snapshot,
)


class ExampleDriver(PrinterDriver):
    capabilities = frozenset({"upload", "temp_nozzle", "temp_bed"})
    access_code_label = "API key"
    access_code_required = True
    retry_backoff = False

    def __init__(self, config):
        super().__init__(config)
        self.status = {}

    async def connect(self, host=None):
        if host is not None:
            self.host = host
        self.host.connected()
        await self.host.update({**empty_snapshot(), "state": "idle"})

    async def upload_file(self, local_path, remote_name, start_after=False):
        status, body = put_file(self.ip, 80, f"/api/v1/files/usb/{remote_name}",
                                local_path, timeout=forward_timeout(local_path.stat().st_size))
        if status not in (200, 201):
            raise UploadError(f"Upload rejected (HTTP {status})")
        return True


def setup(core):
    core.drivers.register(ExampleDriver)
```

What `spooler_plugin` exports:

- **Driver contract** (`spooler_plugin.contract`): `PrinterDriver`/`Driver`,
  `DriverMetadata`, `DriverError`, `DriverHost`, canonical state vocabularies
  and helpers (`empty_snapshot`, `normalize_snapshot`, `first_num`,
  `is_number`, `progress_percent`, `speed_factor`, `canonical_canvas`,
  `state_from_status_code`, `print_state_from_status_code`,
  `classify_state_transition`, `classify_offline_reason`).
- **SDCP helpers** (`spooler_plugin.protocol`): `CMD_*` command codes,
  `make_msg`, `decode_printinfo`, `deep_merge`.
- **Upload helpers** (`spooler_plugin.uploads`): `UploadError`,
  `max_upload_bytes`, `sanitize_filename`, `file_md5`, `forward_timeout`,
  `CHUNK`, `CC1_UPLOAD_CHUNK`, `CC2_UPLOAD_CHUNK`, `post_multipart_file`,
  `post_multipart_chunked`, `put_file`, `put_file_chunked` and
  `get_file_from_cc2`.
- **HTTP helpers** (`spooler_plugin.http`): `urlopen`, `build_opener`,
  `SameOriginRedirectHandler` and `RedirectRefused`. They follow same-origin
  redirects only and refuse a redirect to another origin, so credentials in
  headers are never forwarded to another host.
- **Channel notification contract** (`spooler_plugin.channel`):
  `ChannelNotification`, `ChannelError`, `notification_payload` and
  `WEBHOOK_SCHEMA_VERSION`.

The package imports only the Python standard library and never Spooler core
modules, so the same code works in any plugin. It also exports the notification
channel contract (`ChannelNotification`, `ChannelError`, `notification_payload`)
described below.

A driver's type is active only while its plugin is `STARTED`. Stopping,
suspending, disabling or uninstalling the plugin removes the type and stops
its printers' sessions; their saved configs and offline cards stay, and
resuming or reinstalling the plugin reconnects them. Disabling a driver plugin
while any configured or live printer uses its type is refused with a clear
`PluginInUse` message naming the printers; remove or change those printers
first. A plugin driver's
`host.storage` lives in the plugin's own data folder
(`plugin-data/<plugin_id>/drivers/`), so **Remove plugin** with
**Also delete its data and secrets** switched on removes it too. An upgrade stops the old
copy and its sessions before the new copy loads; a failed upgrade restores the
old plugin and reconnects its printers. Uninstalling never deletes printer
configs.

`GET /api/printer-types` (any user with `view`) returns the registry list used
by Settings → Printers:
`[{type, name, capabilities, access_code_label, access_code_required,
access_code_hint, builtin, plugin, model_hints, manufacturer, model, enabled,
source, experimental}]`. `manufacturer` and `model` come from the driver factory metadata
when active, or the manifest metadata while a bundled driver is still disabled
(the cards, bug report and Home Assistant use them when a protocol does not
report a vendor/model itself). The Add printer dialog's types, labels and
access-code fields come from that list (refreshed when the dialog opens), so a
plugin driver appears there as soon as it is running; bundled driver plugins
that are still disabled are listed from their manifest metadata with
`enabled: false` and `source: "bundled"` (no plugin code runs), and the dialog
notes that the driver plugin will be enabled when the printer is added. Adding
a printer with a disabled driver type enables only that driver plugin, waits
for it to load and register its type, then saves the printer; if enabling
fails, no printer is created. `GET /api/plugins` likewise lists
disabled/available catalog entries with `source`, `enabled` and `driver`
metadata.

`examples/plugins/example-driver/` is a working simulated driver. Copy it into
`DATA_DIR/plugins/example-driver/` and add a printer of type `example`.

## Bundled plugins and explicit enablement

Bundled plugins ship in the read-only image source alongside the plugin host
and are discovered together with user-installed plugins under
`DATA_DIR/plugins/`. Discovery reads manifests only: a disabled plugin's code
is never imported. Bundled plugins are disabled by default; user-installed
plugins stay enabled unless you disable them. Explicit enable/disable choices
are stored in `DATA_DIR/plugin-state.json` (written atomically); unknown plugin
ids in that file are preserved. Disabling a plugin stops its tasks, UI,
notifications and driver type while keeping its code and data; removing a
dependent plugin or a driver type still used by configured printers is refused
with a readable message.

**Upgrades preserve configured printers.** When Spooler starts and a bundled
driver plugin is still disabled with no explicit enablement choice, it enables
that plugin if a saved printer already uses its driver type — for example a
CC1, CC2, Prusa or Moonraker printer configured before those drivers moved out
of core. Only the matching plugin is enabled; an explicit `false` in `plugin-state.json`
is respected, and no other bundled plugin is turned on. A fresh install keeps
bundled plugins disabled until Add printer (or Settings → Plugins) enables one.

Settings → Plugins lists disabled and available catalog entries as well as
running plugins, with an **All / Transports / Printer drivers / Other plugins**
filter. Each plugin row stays compact; open it to see and change its settings.
The Settings entry follows `plugins.install`; changing a plugin's settings
still needs `settings.manage`. An admin with `plugins.install` can enable or
disable a plugin there; `PATCH /api/plugins/<id>` with `{"enabled": true|false}` does the same
over HTTP (login must be on, like install/remove) and returns the updated
plugin view in the same shape as `GET /api/plugins`. Disabling asks for
confirmation in Settings because the plugin's tasks, UI and driver stop, while
its data stays. Bundled plugins cannot be removed — their code ships in the
image — so `DELETE /api/plugins/<id>` and the host uninstall refuse them with a
clear message; disable them instead.

## Uninstall

The host stops the plugin, delivers `lifecycle:uninstall` and unloads it. Its
directory stays unless the caller asks for removal, so nothing is lost by an
uninstall nobody meant.

## Forbidden

Importing Spooler modules, raw printer sockets, monkeypatching, writing outside
your namespace, routes outside `/plugins/<id>/`, unbounded tasks, markup in
slots. The loader's import check is a guard rail, not enforcement: it refuses
static `import`/`from ... import` of the modules in `FORBIDDEN_IMPORTS`
(`state`, `auth`, `users`, `config`, `control`, `features`, `backup`, the HTTP
and driver modules, and more), but `importlib.import_module`, `__import__` or
`sys.modules` can get past it, and so can `core._host`. Treat the plugin
directory as trusted code; the check stops accidents, not an attacker.

## Settings

A plugin declares its settings form in `plugin.toml` under `[settings]`.
Fields are validated by the core; the browser form (`GET
/api/plugins/<id>/settings`) receives their declaration order, groups and
`visible_if` conditions as rendering hints, never a secret value.

```toml
[settings]
schema = 1

[[settings.groups]]
key = "connection"
label = "Connection"

[[settings.fields]]
key = "url"
type = "url"                 # string | url | int | float | bool | choice | password
label = "Server URL"
placeholder = "https://..."
required = true
group = "connection"

[[settings.fields]]
key = "mode"
type = "choice"
label = "Mode"
choices = ["simple", "advanced"]
default = "simple"

[[settings.fields]]
key = "timeout"
type = "int"
label = "Timeout (s)"
default = 10
min = 1
max = 300
visible_if = [{ field = "mode", equals = "advanced" }]

[[settings.fields]]
key = "token"
type = "password"
label = "API token"
required = true
group = "connection"

[settings.actions.test]
label = "Test connection"
fields = ["url", "token"]
```

- Field and group keys match `[a-z][a-z0-9_]{0,39}`. A `choice` field has
  1–32 unique choices; `min`/`max` apply to `int`/`float`; a `url` default or
  value must be `http://` or `https://` (an optional field may be empty).
- A `password` field cannot declare a default. `visible_if` conditions
  (`{field, equals}` or `{field, in = [...]}`) may only read declared public
  fields, and all conditions must hold.
- Limits: 48 fields, 12 groups, 32 password fields, labels 60 characters,
  help/description 300, action labels 40. Unknown keys and duplicate keys are
  refused with the field named.
- `core.settings.get(key)` returns a public value (stored value, else its
  default; `None` for a password field). `all()` returns every public field.
  `core.settings.set(key, value)` validates and writes a public field without
  sending `lifecycle:settings_changed` back to the plugin that called it.
- `core.settings.secret(key)` returns a decrypted secret or `None` when it is
  unset or cannot be decrypted; `core.settings.set_secret(key, value)` encrypts
  and writes it, and `None`/`""` deletes it. Only `password` fields are
  allowed.
- The browser writes through `PATCH /api/plugins/<id>/settings` (permission
  `settings.manage`) with `{"values": {...}, "clear": [...]}`. A blank password
  value means "leave unchanged"; a key in `clear` removes a stored public
  value (back to its default) or deletes a secret. A successful change
  dispatches `lifecycle:settings_changed` with `{"plugin_id", "keys"}` — key
  names only (a secret's name included, so the plugin knows to re-read it),
  never a value.
- Action buttons (`[settings.actions.<key>]`) call `core.on("action:<key>",
  handler)` with `{"values": {...}, "secrets": {...}}` for the fields named in
  the action. A password left blank passes the saved value; a typed value is
  passed as the new, unsaved value (and registered with the diagnostics
  scrubber). An optional public field with no value passes `None`. The handler
  may return `{"ok": bool, "message": str}`; the page shows it. The HTTP route
  is `POST /api/plugins/<id>/actions/<key>` (same permission); returning `None`
  becomes `{"ok": true, "message": ""}`. Actions have a 15 s deadline and a
  timeout or exception comes back as `{"ok": false, "message": "..."}`; it
  does not count toward the plugin's failure breaker or disable it.
- `GET /api/plugins/<id>/settings` exposes the form metadata. A disabled plugin's
  view still carries its state and `error`, so the page can say why it is not
  running. Settings are stored in `DATA_DIR/plugin-data/<id>/settings.json`;
  values for fields the current manifest no longer declares are preserved so
  a downgrade does not delete them.

`core.settings.*` and `core.storage.*` are synchronous and each write fsyncs
its file; call them from a sync handler, or run them with
`await core.tasks.to_thread(...)` from an async handler.

### Secrets

`DATA_DIR/plugin-data/<id>/secrets.json` (mode `0600`) holds one encrypted
envelope per secret:

```json
{"token": {"v": 1, "nonce": "<base64 12 bytes>", "ct": "<base64 ciphertext+tag>"}}
```

A random 32-byte instance key lives at `DATA_DIR/instance.key` (mode `0600`)
and is created atomically (`O_CREAT | O_EXCL`) on the first secret write. Each
plugin's key is `HKDF-SHA256(instance_key, salt=SHA256(plugin_id),
info="spooler/plugin-secrets/v1")`; values use AES-256-GCM with a fresh
12-byte nonce and AAD `"<plugin_id>:<key>:v1"`. A value copied to another
plugin or key fails to decrypt. Secret values are at least 6 characters and at
most 4096 bytes; shorter values are refused because literal redaction would
otherwise replace ordinary words in a report.

Secrets are never returned to the browser (a saved one shows `{"set": true}`
with a Clear button). Decrypted values, values typed into a test action and
values set through the API are registered with the diagnostics scrubber, which
redacts them from records, the log tee and the report. A failed decrypt is an
actionable error ("the instance key changed or the value is damaged; set it
again"), never a crash, and the ciphertext is never logged. Deleting
`instance.key` gives every secret that state; there is no automatic re-encryption.

**Threat model:** this protects against casual reading of files, secrets leaking
into logs/reports/bug reports, and secrets reaching the browser. It does not
protect against root, the `DATA_DIR` owner, or a stolen backup that includes
the key. Per-plugin keys keep plugins from reading each other's secrets *by
accident*, not on purpose: a plugin is trusted code in the same process and
can read `instance.key`. Do not treat this as isolation between plugins. The
core does not police how a plugin uses a secret in its own code; the
diagnostics scrubber is the boundary for secrets that would otherwise leave in
a report, record or log.

### Storage

`core.storage` is a per-plugin namespace in `DATA_DIR/plugin-data/<id>/`:

- `get(key, default=None)`, `set(key, value)`, `delete(key)`, `keys(prefix="")`
  use `storage.json`. Keys match `[a-z0-9][a-z0-9_.-]{0,63}` and values must be
  JSON-serialisable. Reads return deep copies. `storage.json` is capped at 1 MiB
  per plugin and one value at 64 KiB; exceeding either is an actionable error,
  never a silent trim.
- `path(name)` returns a path in `plugin-data/<id>/files/` for binary or larger
  data, refusing traversal and any symlink that leaves the namespace. The
  folder itself is not size-capped by the core; a backup leaves it out when it
  exceeds 50 MiB, is not stopped by that plugin, and records the skip in its
  manifest and log.
- Writes are atomic and serialised per plugin. `plugins/` (code) is not backed
  up; `plugin-data/` and `instance.key` are.

### Upgrades, downgrades and uninstall

Replacing `plugins/<id>/` never touches `plugin-data/<id>/`. Any version change
delivers `lifecycle:upgrade` with `{from, version}`; the plugin decides what to
do (the host does not parse semver for policy). A lower version is also
recorded as a `plugin/downgraded` diagnostics record so it is visible without
the log. Uninstall keeps the data namespace; deleting it is an explicit
`remove_data` choice, never implied by removing the code files.

`plugin-data/` and `instance.key` travel in backups; the **Include plugin
secrets** checkbox (on by default) decides whether the key goes with them.
Without the key a restore forces every secret to be entered again.

## UI slots (contract 1, #182)

A plugin describes UI items as plain data; the core filters them per user and
printer and the frontend renders them with Spooler's own components. Six slots
are in contract 1:

| Slot | Context key | Components | Static / live |
|---|---|---|---|
| `settings.plugin` | `"main"` | `kv`, `table`, `button` | live sections (the §7 form is separate) |
| `nav.page` | `"main"` | `kv`, `table`, `button`, `progress`, `text` | manifest entry + live content |
| `printer.card.actions` | printer id | `button` | manifest only |
| `printer.card.status` | printer id | one `badge` or `text` | live |
| `print.page.facts` | print id | one `kv` | live |
| `print.page.section` | print id | `kv`, `table`, `button`, `progress`, `text` | live |

Static entries live in `plugin.toml`:

```toml
[[ui]]
slot = "nav.page"
label = "Energy"
icon = "zap"                  # optional
permission = "view"

[[ui]]
slot = "printer.card.actions"
action = "power_off"          # core.on("action:power_off", ...)
label = "Power off"
icon = "power"                # optional
confirm = "Power off the printer?"   # optional
when = "idle"                 # any (default) | idle | printing
permission = "printer.control"
```

A plugin has at most one `nav.page`; card actions may repeat, with unique
action keys that do not clash with `[settings.actions.*]`. A `when` predicate
is evaluated by the core against canonical printer state (`idle` means
connected with no active print; `printing` includes preparing/paused/pausing;
offline matches neither).

Live items are set from the plugin while it runs and kept in memory only:

```python
core.ui.set("printer.card.status", printer_id, {
    "permission": "view",
    "components": [{"component": "text", "data": {"text": "Drying, 2 h left",
                                                    "tone": "info", "icon": "thermometer"}}],
})
core.ui.clear("printer.card.status", printer_id)
```

- `settings.plugin` and `nav.page` use the fixed key `"main"`; `nav.page`
  needs its manifest entry, and its live permission must match it. The other
  live slots use the printer id or print id. Keys are 1–128 characters without
  control characters; a live item has at most 12 components, a manifest has at
  most 16 card actions, and a live item's button/action key is unique per
  plugin and context.
- A live button's `action` may not reuse a `[settings.actions.*]` or static
  card action key; refused at `core.ui.set`.
- Components: `text` (`text` <= 200, optional `tone`, `icon`, `href` http(s)
  or an internal `/...` path); `badge` (`text` <= 48, optional `tone`,
  `icon`); `kv` (`rows` <= 20 of `{label <= 24, value <= 120}`); `table`
  (`columns` 1–8 <= 24, `rows` <= 50 matching the columns, cells <= 120);
  `progress` (`percent` 0–100, optional `label`/`text` <= 40); `button`
  (`label` <= 24, `action`, optional `icon`, `confirm` <= 120).
- Tones are `neutral`, `info`, `success`, `warning`, `danger`; icons are a
  fixed subset (`plugins/ui.py` `ICONS`); permissions are `users.PERMISSION_KEYS`.
- Items are cleared on stop, suspend, disable and uninstall (and after a
  failed start); publish them again from `lifecycle:start` / `resume`.
- `GET /api/ui` returns `{"contract": 1, "slots": [...]}` filtered by the
  caller's permissions and visible printers; a print slot is hidden when its
  print's printer is hidden or the print is unknown. Changes are sent to
  connected browsers as `{"type": "ui_update", "contract": 1, "slots": [...]}`
  (a full filtered snapshot), never on ordinary status frames.
- `GET /api/plugins` (permission `plugins.install`) returns
  `{"plugins": [settings_view, ...], "refused": [{directory, state, error}, ...]}`
  for the Settings → Plugins page (refused manifests have no settings view).
  The settings form's `groups`/`fields`/`actions` are included only when the
  caller also holds `settings.manage`; `GET/PATCH /api/plugins/<id>/settings`
  still need `settings.manage`.
- `ui_update` is sent only when the visible items change: an item set/clear,
  a plugin starting/stopping/suspending/resuming, a printer change that
  changes visibility or a `when` predicate, or a printer being added/removed.

**Actions.** `POST /api/plugins/<id>/actions/<key>` keeps handling
`[settings.actions.*]` test actions (`settings.manage`, body
`{"values": ...}`). A UI button uses the same route with its context:
`{"printer_id": "..."}` for a card action, `{"print_id": "..."}` for a
print-page button, or `{}` for a nav/settings button. The core resolves the
declared card action or the current live button, checks its item permission
and context visibility, checks `when` for card actions, runs `action:<key>`
under the action timeout with `{"printer_id": ...}` / `{"print_id": ...}` / `{}`
as the payload, and returns `{ok, message}` for a toast. A card action whose
`when` no longer matches returns `{"ok": false, "message": "..."}` without
running; settings actions are unchanged.

## Notification channel plugins

A plugin can provide one external notification channel. Core keeps the
notification machinery — event choices, shared vs. per-user settings,
permissions, consent, rate limits, duplicate guard, templates, image capture,
delivery scheduling, diagnostics and the generic settings UI/API. The plugin
owns only delivery to its service. Browser push and MQTT notifications stay
core built-in channels in 3.0.

Declare the channel in `plugin.toml` under `[channel]` (at most one per plugin;
the plugin API version stays `1`):

```toml
[channel]
key = "org.example.chat"          # global channel key; unique and reserved rules below
label = "Example chat"
help = "Shown on the shared destinations page."
user_help = "Shown on My destinations."
supports_image = true             # default true; false skips image delivery
user_configuration = true         # default true; whether users may set their own

[[channel.shared_fields]]         # shared destination fields (settings.manage)
key = "url"
type = "url"
label = "Server"
default = "https://chat.example.org"

[[channel.shared_fields]]
key = "token"
type = "password"                 # always a secret: write-only, encrypted
label = "Bot token"
required = true
shareable = true                  # reusable credential an admin may share

[[channel.user_fields]]           # personal destination fields (notify.channels)
key = "room"
type = "string"
label = "Your room"
required = true

[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
required = true
shareable = true
```

- Fields use the same schema as `[settings]` (`string`, `url`, `int`, `float`,
  `bool`, `choice`, `password`, `label`, `help`, `placeholder`, `required`,
  `default`, `choices`, `min`, `max`, `visible_if`). Limits: at most 16 shared
  and 16 user fields; labels 60 characters, help 300; a password field cannot
  declare a default.
- `shareable = true` marks a reusable credential or infrastructure field (for
  example a bot token or ntfy server/token). It must be set on the matching
  shared **and** user field with the same key; target fields (chat ID, topic,
  webhook address) are not shareable. The old `fallback_shared = true` spelling
  is still accepted for one minor as a deprecated alias for `shareable` and
  logs a warning.
- Sharing is explicit: a shared destination can turn on **Share credentials**,
  and at most one shared destination per transport may do so (a second is
  rejected with a visible error). A personal destination has its own **Use
  configured <transport>** toggle, off by default; when on, core combines that
  shared destination's shareable values with the personal destination's own
  target fields. With the toggle off, only the personal destination's own
  values are used. There is no hidden blank-field fallback to another
  destination.
- Required fields define "configured" after defaults and, for a personal
  destination using shared credentials, after merging the borrowed shareable
  values. Turning sharing off or deleting the sharing destination makes
  borrowing personal destinations show as not configured until they get their
  own credentials.
- `key` is unique across declared channel plugins; a duplicate refuses both
  copies. The keys `webpush`, `ntfy`, `telegram`, `discord`, `mattermost`,
  `webhook` and `mqtt` and the `spooler.` prefix are reserved for core/bundled channel
  plugins. A user-installed channel plugin's key must be namespaced (for
  example `org.example.chat`).
- Metadata (key, label, help, fields, capabilities, enabled/state, scopes,
  shareable fields) is read from the manifest without running the plugin, so a
  disabled bundled channel plugin still appears in Settings → Plugins and
  `GET /api/transports`. Browser push is a core personal-only transport (its
  "destinations" are the registered browser devices); MQTT is a core
  shared-only transport whose broker settings stay on the MQTT integration
  page. Enable/disable a plugin transport in Settings → Plugins; its
  destinations and data stay when disabled or uninstalled unless explicit data
  removal is requested.

During `setup(core)` register one send function:

```python
from spooler_plugin import ChannelError, ChannelNotification, notification_payload

def send(n: ChannelNotification, settings: dict) -> None:
    # settings: effective values for this destination, including decrypted
    # secrets and (when explicitly enabled) the shared destination's shareable
    # credentials for this channel's fields.
    # Raise ChannelError("readable message") for an expected delivery failure.
    # Return None on success.
    if not settings.get("url"):
        raise ChannelError("No server is set.")
    ...

def setup(core):
    core.channels.register(send)
    # Optional background work can use core.channels.shared_settings() (the
    # effective values of the Telegram destination chosen for commands, or the
    # single shared destination for other channels) and
    # core.cameras.picture(printer_id) for a generic camera snapshot.
```

- `core.channels.register(send)` is called during `setup`; the channel is active
  only while the plugin is `STARTED`. Stopping, suspending, disabling, removing
  or failing the plugin removes it from the active set.
- `ChannelNotification` is an immutable record: `id`, `timestamp`, `time`,
  `event`, `printer_id`, `printer_name`, `title`, `body`, `priority` (`low |
  default | high | urgent`), `image` (`bytes | None`), `audience`, `only_user`,
  `plugin_id`, `template`, `details` (schema-versioned dict) and `is_test`
  (`event == "test"`).
- `settings` contains effective values for only this channel's declared fields.
  Core resolves defaults, explicit shared credentials and decrypted secrets; the
  plugin never reads storage or another plugin's data.
- `send` may be sync or async. Core calls it in the plugin execution pool with
  a fixed 10 s deadline. `ChannelError` is an expected, user-readable delivery
  failure: core logs/records its redacted message without counting the plugin
  failure breaker or retrying. Any other exception or timeout is an unexpected
  plugin failure: it is recorded and counts toward the failure breaker like
  other handlers; other channels still run.
- A test action calls the same `send` with a test notification
  (`event="test"`, `is_test=True`) using the saved shared or user settings.
- `spooler_plugin.notification_payload(n)` returns the schema-version-1 JSON
  payload shared by the generic webhook channel and MQTT notification channel
  (fields may be added within the version, never removed or renamed).
- `supports_image = false` makes core pass no image to that provider; core
  still renders and filters the notification normally.
- Destinations and secrets are core-owned under
  `DATA_DIR/notification-destinations.json` (mode `0600`): shared destinations
  have owner `""`, personal ones the username. Secrets are write-only in the
  API/UI, encrypted with the instance key using per-destination AAD, redacted in
  diagnostics and included in backups according to Include plugin secrets.
  Deleting a user deletes their destinations and secrets. Uninstalling a
  transport without data deletion keeps its destinations visible as
  unavailable; **Remove plugin** with **Also delete its data and secrets**
  switched on removes that transport's destinations.
- New routes: `GET /api/transports` lists the uniform transport catalog;
  `PATCH /api/transports/<transport>` chooses `commands_destination_id` for
  Telegram commands (an explicit shared Telegram destination; the bot stops if
  it is disabled or deleted); `GET/POST /api/destinations` and
  `PATCH/DELETE /api/destinations/<id>` plus `POST .../test` manage shared
  destinations with `settings.manage`; `GET/POST /api/my-destinations` and
  `PATCH/DELETE /api/my-destinations/<id>` plus `POST .../test` manage a
  person's destinations with `notify.channels`. Turning **Share credentials**
  off or deleting a sharing destination returns `409` with `borrowers` until
  `confirm_borrowers` is passed. `GET/POST /api/shared-notifications` reads and saves
  the shared event settings on their own (no 409 when several destinations exist).
  Secret values are never returned; a blank password field means "leave unchanged".
- The 2.5 routes (`GET /api/notification-settings`,
  `PATCH /api/notification-settings/channels/<channel>`,
  `POST /api/integrations/<channel>/test`, `GET/PATCH /api/my-channels`,
  `POST /api/my-channels/<channel>/test`) remain as compatibility shims over
  the single destination for that transport/owner and return `409` when more
  than one exists. `GET /api/notification-settings` returns shared channel
  details (fields and values) only to users with `settings.manage`; other
  signed-in users get only each channel's `key` and `label` (type and name),
  while the shared event settings stay readable as before. They are removed
  after the 3.0 compatibility minor.

The bundled channels are `spooler.notify.ntfy`, `spooler.notify.telegram`
(notification send plus the read-only Telegram command bot),
`spooler.notify.discord`, `spooler.notify.mattermost` and `spooler.notify.webhook`. Existing shared/per-user
plugin-data channel settings and feature flags are migrated once into
destinations on upgrade (keeping the old files for downgrade); an install that
was not using a channel keeps its plugin disabled. The old
`notification_channels.json` is kept for downgrading and still holds those old
channel tokens in plain text, owner-only (`0600`); delete it after the upgrade
if you do not need to downgrade. A backup made without secrets redacts it. Telegram commands use the
shared Telegram destination migrated from the old channel, or an explicit
choice made under `/api/transports/telegram`.

## Print-start checks (contract 1, #182)

A plugin can refuse to let a print start. Declare the check in `plugin.toml`
and register a handler for `check:print_start`:

```toml
[[check]]
name = "print_start"
permission = "print.start"
```

```python
def check(payload):
    # {"printer_id": "...", "source": "queue" | "upload" | "direct" | "scheduled",
    #  "job_id"?: "...", "print_id"?: "..."}
    if plate_is_dirty(payload["printer_id"]):
        return {"ok": False, "reason": "The plate is not clear."}
    return {"ok": True, "reason": ""}

def setup(core):
    core.on("check:print_start", check)
```

- One declaration per check; the only known check name is `print_start`.
  `permission` is one of `users.PERMISSION_KEYS` and is the permission the
  caller must have for the check to be consulted; a check sees no more than the
  starter sees. Registering a check handler without declaring it in
  `plugin.toml` refuses the plugin.
- The core runs every applicable check **in parallel** with the normal 5 s
  handler deadline before a start: queue confirmations (`source = "queue"`,
  with `job_id`), upload-and-start from the printer card or a slicer
  (`source = "upload"`), and direct file starts (`source = "direct"`);
  planned starts will pass `source = "scheduled"` when that path lands (#313).
  `job_id` and `print_id` are present only when known.
- Result `{ok: bool, reason: str}`: only an explicit `ok: false` with a
  non-empty reason blocks the start, and the reason is shown to the user.
  **Fail open:** a timeout, exception, malformed result, or a
  disabled/suspended plugin contributes nothing and the start continues.
  Timed-out, failed or malformed checks are recorded as `plugin/check_failed`
  diagnostics records and count toward the plugin failure breaker like other
  handlers; a declared check whose plugin is disabled or suspended is recorded
  as `plugin/check_skipped`.
- `GET /api/ui` and the UI slots are unrelated: blocking a start is enforced
  server-side on every path, so a dialog or action only displays the answer.

## Notifications (#144 §8)

A plugin can ask the core to notify people through the channels already set
up in Settings → Notifications. Declare its templates and own rate limits:

```toml
[notify]
burst = 3          # optional, default 3
per_hour = 10      # optional, default 10; must be <= the admin ceiling

[[notify.templates]]
id = "spool_low"                 # [a-z][a-z0-9_]{0,39}, unique in the plugin
label = "Spool almost empty"     # required, <= 60 characters
description = "The spool is low."  # optional, <= 300
title = "{printer}: spool low"   # <= 120 characters raw and rendered
body = "Only {remaining} g left on {spool}."   # <= 500 characters
priority = "default"             # optional: low | default | high | urgent
```

```python
key = core.notify.send({
    "template": "spool_low",
    "printer_id": "p1",          # optional; must be a known printer
    "variables": {"remaining": 5, "spool": "PLA"},
    # "priority": "high",        # optional override
    # "image": "camera",         # or PNG/JPEG bytes, up to 2 MiB
})
# "accepted" | "muted" | "rate_limited"
```

- `send()` is synchronous for sync and async handlers and never waits for a
  channel. It validates the intent, checks consent, preferences, duplicates
  and the rate bucket, then enqueues the accepted notification for delivery.
- `NotifyError` (a `ValueError`) names the offending key: unknown intent keys,
  unknown template/printer, missing or extra variables, bad variable types,
  bad priority or image, or a rendered title/body over its limit. Variables
  are flat (`str` <= 200 characters, `int`, finite `float` or `bool`; at most
  20 keys). Placeholders are only `{name}` with lowercase letters, digits and
  `_`; `{printer}` and `{plugin}` are supplied by the core, and every other
  placeholder must be supplied in `variables`. Notification text is plain
  text and links must be `https://`.
- The core appends `via <plugin name>` to the body, sets the event to
  `plugin.<plugin_id>.<template_id>`, adds `plugin_id`/`template` to the
  notification (and `plugin_id` plus `details` to the webhook/MQTT payload),
  and renders camera or byte pictures like any other notification.
- **Consent is off by default.** An admin with `settings.manage` enables the
  plugin under Settings → Notifications → Plugins (`PATCH
  /api/plugins/<id>/notify` with `{"enabled": true}`). On the first enabling,
  each template gets a shared notification setting
  `plugin.<plugin_id>.<template_id>` with `enabled = true`; new templates from
  a later upgrade start off until an admin turns them on. Users can pick the
  same keys in their own notification choices, and shared channels and
  preferences apply as for any event.
- Limits: `1 <= burst <= per_hour`; an admin ceiling (default 60 per hour,
  `notify.plugin_per_hour`) refuses a manifest above it at load. If the
  ceiling is lowered after the plugin loaded, sends return `muted`, Settings →
  Notifications → Plugins marks it as above the limit, and a
  `plugin/notify_ceiling` diagnostics record names the reason. The per-plugin
  bucket refills `per_hour` tokens per hour across all its templates;
  identical intents within 5 minutes collapse to `muted` without consuming a
  token. Rate-limited intents are logged by plugin and template id only,
  never with variable values.
- `muted` covers notifications switched off, consent off, a template switched
  off for everyone, no matching recipient/channel, and duplicates. A call from
  a suspended/stopped plugin raises `PluginSuspended` and queues nothing. A
  manifest without `[notify]` makes `core.notify.send` raise `NotifyError`.
- Channel failures are logged and never disable the plugin; delivery is best
  effort and has no retries. Consent lives in
  `DATA_DIR/notification_plugins.json` (core-owned, outside the plugin's data
  namespace); rate and duplicate state are memory-only and reset on disable or
  uninstall.

`FakeHost` records intents in `host.notify.sent` (also `host.notify.intents`)
and returns a configured result:

```python
host = FakeHost(notify_result="accepted")
# or host.notify.result = ["muted", "accepted"], or a callable(intent) -> str
```

## Installing from a zip (#324)

Settings → Plugins can install a plugin by uploading its `.zip`; the folder
lands under `DATA_DIR/plugins/<id>/` and is loaded hot, without a restart.
Installing code is a separate permission, **`plugins.install`**, held by the
admin role only by default and not implied by `settings.manage`. Every
install, upgrade and removal is written to diagnostics as `plugin/installed`,
`plugin/upgraded` or `plugin/removed` with the plugin id, version and user.
Set `SPOOLER_PLUGIN_UPLOAD=0` to turn zip uploads off for an install that
manages plugins by files only (the settings, list and remove actions stay on
the permission). Plugin install and removal are refused while login is off,
because without login any page on the LAN could delete a plugin or its data.
`GET /api/plugins` reports `upload_enabled` so the page can explain the switch.

The upload is staged and checked first; nothing is written to
`plugins/<id>/` until you confirm:

- `plugin.toml` must be at the zip's root or inside one top-level folder that
  wraps everything else (macOS `__MACOSX/` and `.DS_Store` entries are ignored).
  The id comes from the manifest, never the file name.
- Absolute paths, `..`, backslashes, symlinks, device/FIFO entries, encrypted
  zips, duplicate names and files outside these types are refused: `.py`,
  `.toml`, `.json`, `.md`, `.txt`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`,
  `.svg`, `.ico`.
- Limits: 20 MB zip, 50 MB unpacked, 2000 entries. A staged upload expires
  after 10 minutes; `plugins/.staging/` is skipped by discovery and excluded
  from backups.
- The manifest goes through the startup loader's checks (`api_version`,
  `requires`, capabilities, `[settings]`, `[[ui]]`, `[[check]]`, forbidden
  imports) and every `plugin:<id>` dependency must already be installed. An
  upgrade keeps `plugin-data/<id>/` (settings, secrets, storage and files).

The web flow is:

1. `POST /api/plugins/install` with the `.zip` as multipart form data returns
   `{token, manifest, asks, upgrade_from, downgrade, reinstall, expires_in_s}`.
   `asks` lists the required capabilities and the activation report (printers
   missing them), the static UI entries, all permissions the plugin's UI and
   checks demand, and the plugin requirements.
2. `POST /api/plugins/install/<token>` confirms: the previous copy (if any) is
   stopped; the new folder replaces it (old folder kept aside until it loads),
   starts and receives `lifecycle:upgrade` from the old version; failure puts
   the old folder back and starts it again. The response is
   `{ok, state, id, version}`. The token is one-use. A folder the loader refused
   can be replaced by a valid upload with the same id; the old folder is kept
   aside for rollback until the new copy starts.
3. `DELETE /api/plugins/install/<token>` discards a staged upload.
4. `DELETE /api/plugins/<id>` removes a plugin's code (`host.uninstall`); its
   `plugin-data/<id>/` is kept unless `?data=1` is given. A plugin another
   installed plugin requires is refused until the dependent is removed, and a
   bundled plugin is refused (disable it instead).
   The same route removes a refused folder from the "Not loaded" list.

A plugin added while Spooler runs is loaded with the same loader and
lifecycle signals as at startup; other plugins and their state are left
alone. On upgrade the old copy's in-flight handlers and `core.tasks` are
cancelled and awaited before the new copy starts, so no old handler receives
events after the upgrade. **Rollback restores code, not data:** a migration an
upgrade writes into `plugin-data/<id>/` must remain readable by the previous
version, or the plugin must back its data up before migrating.

## Try it

`examples/plugins/print-log/` is a working plugin. Copy it into
`DATA_DIR/plugins/print-log/` and restart; its lines appear in the log.

For authors, `plugins/testing.py` provides `FakeHost`: the same `core` surface
in memory, with made-up printers and prints, no Spooler needed. Run it from
your own test harness, not from inside the plugin directory — every `.py` there
is scanned and may not import Spooler modules. The fake does not enforce the
real host's deadlines or breaker; only the contract tests do.

```python
from plugins.testing import FakeHost

host = FakeHost(printers=[{"id": "p1", "name": "Bench",
                           "capabilities": ["printer.layer"]}],
                checks={"print_start": "print.start"})
module = host.load("path/to/plugin.py")
await host.emit("event:print_started", {"printer_id": "p1", "data": {"print_id": "h1"}})
await host.check_print_start(printer_id="p1", source="queue", job_id="j1",
                             permissions={"print.start"})
```

The contract itself is pinned by `tests/test_plugins.py`,
`tests/test_plugin_manifest.py` and `tests/test_plugin_checks.py`; they drive
only this API.
