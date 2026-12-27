# ADR 0001: Plugin-first architecture for Spooler 3.x

- **Status:** Partially superseded by [ADR 0002](0002-vendor-agnostic-core-and-adapters.md); the plugin host, driver-plugin, enablement, namespaced-ID and security decisions remain in force, while the scope of moving core workflows/optional product features into plugins is superseded.
- **Date:** 2026-12-25
- **Scope:** Spooler 3.x (`v3`), superseding the remaining 2.x monolith assumptions
- **Related:** #144 (plugin contract), #161 (design guide), #163 (3.x architecture), #179 (3.0 scope), #182 (plugin UI), #183 (driver contract)

## Context

The plugin API exists on `v3`, and #183 moved all four built-in printer protocols onto the
driver contract. However, the current `v3` is still a modular monolith with a plugin API bolted
on:

- All printer drivers are registered in core (`printers/registry.py`, `builtin=True`); none is
  loaded through the plugin host. A third-party driver plugin goes through a different path,
  manifest/lifecycle and restriction set, creating first- and second-class drivers.
- No plugin ships with Spooler; plugin discovery only reads `DATA_DIR/plugins/`, and the
  examples in `examples/plugins/` are not installed.
- Optional product features remain core modules controlled by `features.py` toggles:
  queue, planned starts, print requests, Spoolman integration, service logbook, picture
  collection, spaghetti detection, MQTT/Home Assistant bridge, and others.
- The plugin contract has no HTTP routes, no full-page UI model, no printer command/start API
  and no job-workflow storage contract. Its UI slots are declarative and cannot express
  workflows like the queue board.

The agreed 3.x design is the opposite: **core is the basic machinery; plugins are the surface
that makes it useful for a particular user.** This ADR records the boundary and the decisions
made so far. It is expected to change code and scope before 3.0, not to be a rename of 2.x.

## Decisions

### 1. One plugin contract; bundled means shipped, not privileged

- Every printer protocol is a driver plugin. There is no privileged `builtin` driver path in
  core.
- Core `printers/` keeps only the driver contract, registry/factory, base connection and
  lifecycle/host callbacks. It must not import `printers.cc1`, `cc2`, `moonraker` or `prusa`
  implementations.
- CC1, CC2, PrusaLink and Moonraker ship as bundled first-party driver plugins in the image and
  load through the exact same manifest, loader, lifecycle, forbidden-import rules, timeouts and
  failure handling as third-party plugins.
- Bundled plugins are only distinguished by provenance and support: Spooler ships and maintains
  them. They get **no API, registration or lifecycle privilege** over user-installed plugins.
- A plugin driver's type is active only while that plugin is enabled/active. Disabling,
  suspending or uninstalling it unregisters the type and stops its printers; a configured
  printer whose driver is unavailable is inactive/offline, not connected by core code.
- Bundled plugin code lives in a read-only bundled plugin directory in the image (user plugins
  stay under `DATA_DIR/plugins/`); both are discovered and ordered by the same host and appear
  in the same catalog.

### 2. Bundled plugins ship disabled; enablement is explicit

- All bundled plugins — driver and feature plugins alike — are **disabled by default**. A clean
  install runs only core machinery and no optional feature/plugin.
- The host must discover plugin manifests **without importing or executing plugin code**, so
  disabled plugins can be listed by their declared metadata (driver type, label, capabilities,
  access-code hints, feature description, permissions).
- The Add printer dialog lists the registered/available driver plugins, including disabled
  ones, as printer types. When the user picks their printer type, Spooler enables only that
  driver plugin, then registers its driver type and creates the printer.
- Disabling/removing a driver plugin while printers of that type are configured is **blocked
  with a clear warning** (remove/change those printers first), rather than silently leaving them
  broken or disabling something the user is using.
- **Migration preserves existing state without surprise:** on upgrade, enable exactly the
  bundled plugins corresponding to printers already configured and features the user had
  enabled before. Do not enable any additional driver or feature plugin. Clean state, no data
  loss, no extra code running.
- The plugin state model must cover at least: available/bundled + user-installed, enabled vs
  disabled, active/running, suspended/refused/failed, and uninstall/upgrade. Disabling stops
  plugin tasks, types, routes, UI contributions and event subscriptions; its data remains.

### 3. Core machinery vs product plugins

Core owns state, lifecycle, delivery and safety. Plugins extend it through the same public
contract, bundled or not.

**Core (stays in core):**

- Plugin host/loader/catalog/manifest validation, ordering, enable/disable/install/upgrade/
  uninstall, permissions (`plugins.install` etc.), timeouts and failure breaker.
- Driver contract, registry/factory, printer connection lifecycle, reconnect/backoff, silence
  watchdog, canonical state/#190 null rule, capabilities, state machine and event bus.
- Safe print/upload/start gate and command execution with explicit actor/permission context;
  plugin `check:print_start` hooks are enforced here. No feature plugin gets raw printer
  commands without going through this gate.
- Storage primitives and core schema (SQLite), history/prints, end pictures/snapshots,
  accounting and filament ledger, backups/restore and migrations. History, pictures and
  ledgers are core: they are the shared durable source of truth for queue, requests, stats,
  external API, permissions, notifications, retention and backups. Plugin disable/uninstall or
  failure must never lose or corrupt them.
- Auth/session/users/roles/permissions/API tokens and printer visibility.
- Transport/HTTP/WS API shell, OpenAPI/generated types, UI shell/navigation/theme/auth pages,
  same-origin WebSocket compatibility window.
- Backup/restore is core safety: it takes a consistent SQLite snapshot (`VACUUM INTO`),
  includes core config/users/secrets/certs, `plugin-data/` and the instance key choice,
  handles legacy imports/pre-upgrade safety and performs the controlled restart. It must work
  with zero or broken plugins.
- Core config/diagnostics/forensics/update infrastructure as decided separately.

**Bundled plugins (moved out of core):**

- `printer-cc1`, `printer-cc2`, `printer-prusa`, `printer-moonraker` — definitely, as the
  first proof of the driver rule.
- Queue workflow and its UI, planned starts and print requests — core keeps only the safe
  print/start primitive and confirmation/permission gate; queue jobs, ordering, board, planned
  scheduling and request workflow become plugin-owned. The `job_queue` feature flag is
  replaced by plugin enable/disable.
- Further optional product surfaces are candidate plugins and must be explicitly classified
  (core invariant vs bundled plugin) before 3.0: Spoolman integration/sync (accounting/ledger
  primitives stay core), notification channel adapters vs delivery machinery, service logbook,
  spaghetti detection, picture collection/dataset, MQTT/Home Assistant bridge, power/quiet-hour
  automation, external API/slicer hosts/OctoPrint/Moonraker endpoints, and others.
- Backups are not a plugin candidate; they are core safety.

**The principle for judgement calls:** if a capability is optional user-facing product surface
and can be expressed with the plugin API, it belongs in a plugin. If moving it requires missing
core capabilities, extend the stable public plugin API instead of keeping the feature in core
"because it is easier there". Core code should not contain a feature merely because it was
shipped in 2.5.

### 4. Plugin API work required to make this real

The contract must grow until first-party product plugins can live entirely as plugins, with
the same rules as third-party ones:

- **Discovery/catalog:** manifest-only discovery and validation, disabled/bundled catalog,
  enable/disable, metadata needed by Add printer and Settings → Plugins before code load.
- **HTTP routes:** plugins can register routes in a stable authenticated namespace (for example
  `/api/plugins/<id>/...`), with session/bearer auth, permission checks and printer visibility
  resolved by core; routes mount/unmount with plugin state. No arbitrary root-path collisions.
- **UI model:** full plugin pages and interactive workflows. Current declarative slots
  (`settings.plugin`, `nav.page`, `printer.card.actions`, `printer.card.status`,
  `print.page.facts`, `print.page.section`; `kv`, `table`, `button`, `progress`, `text`,
  `badge`) are enough for small additions but cannot express the queue board (drag/drop,
  dialogs, live updates). The UI model must support full pages for bundled and external plugins
  without giving bundled ones a separate mechanism. Options to settle: expand generic
  declarative components, allow controlled plugin-shipped UI modules, or a hybrid; declarative
  components and plugin HTML/JS security/versioning must be explicit.
- **Core action / print API:** plugins can request uploads, starts, scheduling and printer
  actions with an explicit actor/source and permission context, while core enforces the safety
  gate, printer visibility and `check:print_start`. Plugins do not get raw protocol commands.
- **Persistence:** plugin-owned structured storage adequate for queue/job data, transaction
  and restart semantics, namespaced under `plugin-data/<id>/`, included in backups, with
  upgrade/uninstall rules and clear migration/cleanup semantics. Decide whether this is a
  core-provided SQLite/structured API or a documented plugin-data layout using SQLite.
- **Background tasks/events:** durable scheduling/loop semantics, restart behavior, and
  plugin-owned live updates/broadcast events to the UI; events/state reads remain filtered to
  canonical whitelisted printer data.
- **Lifecycle/failure:** disabling or a failed plugin must remove its routes, UI, tasks and
  driver types cleanly without stopping other plugins or core; start ordering/dependencies and
  failure diagnostics stay visible in Settings → Plugins / diagnostics.
- Existing hooks stay and are extended: settings schema, encrypted secrets, `core.storage`,
  plugin notifications (templates/consent/rate limits), print-start checks, declarative UI
  slots, actions.

## Consequences

- **Scope:** v3 must include actual bundled product plugins, not only the plugin API. This
  expands the agreed 3.0 scope and may move the 3.0 beta/soak date; the current beta image is
  useful for core/transport/driver validation but is not the final architecture.
- **Existing cleanup work:** #183 driver contract slicing and #184 transport migration are
  necessary foundations; #465/#466 and later package moves help but do not themselves deliver
  the plugin-first architecture.
- **Compatibility/migration:** existing `printers.json` types, enabled feature flags and (for
  early v3 dogfooders) plugin/feature data need an explicit one-time migration mapping to
  bundled plugin enablement and plugin-owned data where applicable. No silent loss; no extra
  plugins enabled.
- **Trust/security:** plugins are trusted Python code in the same process (the current model).
  Bundled plugins get no privilege, so external plugins see the same API; `plugins.install`
  remains permission-gated and uploads are refused while login is off. Secrets are
  per-plugin-key encrypted, not a sandbox.
- **Acceptance proof for 3.0:** we should be able to delete/show no core driver
  implementations, ship drivers and at least the queue/planned/requests workflow as bundled
  plugins through the same host, disable them with UI/routes/loops/types gone, and keep core to
  the machinery listed above. If a feature remains in core, the ADR must name the invariant
  that requires it.

## Open questions (to settle before implementation)

1. **Queue plugin granularity:** one bundled plugin for queue + planned starts + print requests,
   or separate plugins? What exactly stays in core around the safe start/upload gate?
2. **Plugin UI model:** expand core-rendered declarative components, allow controlled
   plugin-shipped frontend modules, or hybrid? How do bundled and external plugins share the
   same model, auth, versioning and security/CSP rules?
3. **First-wave feature list:** besides drivers and queue/planned/requests, which optional
   features move in v3 versus later: Spoolman integration, notification channel adapters,
   MQTT/HA bridge, service logbook, spaghetti detection, picture collection/dataset, power/
   quiet-hours automation, external API/slicer/OctoPrint/Moonraker endpoints?
4. **Core action API shape:** how does a plugin request a print/upload/scheduled start with
   actor/permission/provenance; how do scheduled actions retain permission; what confirmation
   gates apply?
5. **Plugin persistence:** core-provided structured SQLite/job storage versus documented
   SQLite files in `plugin-data/<id>/`; backup/restore, migration and cleanup behavior.
6. **Plugin route and UI security:** route prefix/CSRF/auth rules, custom element/iframe/
   module policy, and how plugin UI assets are versioned/served.
7. **Bundled plugin updates:** bundled code is replaced with the image; are bundled drivers/
   features upgradeable independently like user plugins or fixed to image version? (Enablement
   and data must remain independent.)
8. **Migration details:** existing v3 beta data for queue/requests/service/etc.; whether to
   migrate into plugin storage or reset experimental beta state; preserve 2.5-compatible
   data/settings where possible.
9. **Timing/scope agreement:** what is required for 3.0 beta versus 3.1, and how to communicate
   this design change publicly once the maintainer approves (no GitHub posts until approved).

## Implementation sequence proposed

1. Keep #465/#466 as foundation if useful; pause further "3.0 ready" claims until the
   plugin-first scope is agreed and recorded.
2. Plugin catalog/state, manifest-only discovery of bundled disabled plugins, Add printer
   driver-plugin selection/enablement/migration.
3. Convert all four drivers into bundled driver plugins and remove the core `builtin` driver
   path and imports.
4. Extend the plugin API for routes, UI pages, action/start API and persistence; move queue +
   planned + requests into bundled plugin(s) with their UI and feature flag removed.
5. Classify and move remaining optional product features, adding only the API they genuinely
   need; keep core invariants explicitly documented.
6. Revisit #231 package moves around the new boundary, then run beta soak/testers (#19) and
   only then consider 3.0.0.
