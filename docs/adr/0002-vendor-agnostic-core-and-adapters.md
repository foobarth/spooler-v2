# ADR 0002: Vendor-agnostic core and extension adapters for Spooler 3.x

- **Status:** Accepted
- **Date:** 2026-12-27
- **Scope:** Spooler 3.x (`v3`)
- **Supersedes:** ADR 0001 where listed under "Relationship to ADR 0001"
- **Related:** #144 (plugin contract), #161 (design guide), #163 (3.x architecture), #179 (3.0 scope), #182 (plugin UI), #183 (driver contract), #186 (compatibility)

## Context

ADR 0001 said v3 must be "plugin-first": core is the basic machinery, optional user-facing product
surfaces become bundled plugins, and 3.0 should demonstrate that by moving queue, planned starts,
print requests and possibly other optional features out of core.

The plugin catalog, namespaced plugin IDs, driver plugins and the public driver SDK are now in
(`#469`, `#470`), and the remaining drivers are being converted. A full cross-check of the
existing pages and features against that plan showed an important distinction:

- Spooler's actual product is **vendor-agnostic capabilities**: printer control, job/queue
  management, filament management, notifications, history/accounting, auth, storage and the UI.
- Many things earlier listed as "optional product surfaces" are not vendor-specific product
  features at all. They are either core workflows (queue, planned starts, print requests) or
  third-party vendor integrations hiding inside core (Spoolman, ntfy/Telegram/Discord/webhook,
  power plugs, lights, slicers, cameras, detectors).
- Moving core workflows out of core needs a large plugin UI/action/route/storage/service platform
  and splits tightly integrated UX (printer card, start dialog, accounting, home/Me/nav counts)
  without giving users a better product. That is refactoring for architecture's sake.
- Conversely, the strongest reason to build a plugin architecture is **personal external
  variation**: printer protocols, notification platforms, home-automation hardware, filament
  services, cameras/vision providers, slicers and standalone add-ons differ for every user.

This ADR keeps the plugin host and driver work from ADR 0001, but settles the architecture around
**vendor-agnostic capabilities in core, with adapters and independent add-on pages as plugins**.

## Decision

### 1. Core is Spooler's vendor-agnostic product

Core provides the complete, opinionated Spooler experience without naming or privileging a
third-party vendor, protocol or integration. Core owns the capabilities, safety, permissions and
core pages:

- **Printer management and control:** printer configuration/discovery, connection lifecycle,
  canonical state/capabilities, upload/start gate, pause/resume/stop, temperatures/fans/moves/
  advanced control, planned starts, direct upload, file operations, camera/view and print-start
  checks. Printer **drivers** are plugins; core never hardcodes a protocol.
- **Print job management:** the queue is a first-class core feature and Spooler's designated job
  manager: jobs, ordering, printer matching/assignment, plate-clear confirmation, planned starts,
  print requests, job files/previews, scheduling fields and print linkage. Plugin extensions may
  add checks, ingest sources, notifications or UI extensions around jobs, but do not own or
  replace the job/queue model. Queue, planned starts and print requests remain in core for 3.0.
- **Filament management:** Spooler's own spool/tray model, tray links, filament consumption
  accounting/ledger, material/colour matching, low-spool warnings, cost/statistics and related
  print records. **Spooler does not provide Spoolman**: Spoolman is a third-party inventory
  service and is an adapter plugin over the filament-management capability, like any future
  filament manager. Existing Spoolman code stays in core until the filament-management capability
  and Spoolman adapter plugin exist; migration must preserve data/settings without loss.
- **Notifications:** delivery engine, event/template registry, consent, per-user preferences,
  dedupe, rate limits, rendering, diagnostics and the browser push transport tied to the PWA.
  External notification **channels** are adapter plugins over a stable notification channel API.
- **Power, lighting and local safety:** generic power/light control capabilities and safety rules
  (never cut a print, cool-down/auto-off gates, permissions). Vendor hardware adapters connect
  specific plugs/lights/lights ecosystems.
- **Camera management:** camera hub, snapshots/streams, permissions and print pictures. Camera
  source/vision providers are adapters; print snapshots/history remain core records.
- **Core records, safety and platform:** history/statistics/print pages, filament/accounting
  ledger, auth/users/roles/API tokens, external API + core compatibility window, backup/restore,
  storage inventory, diagnostics/forensics, update check, settings/onboarding, UI shell/nav/
  theme, core pages and plugin host.

Core feature switches remain for core features (`features.py`). Plugin enablement is for
plugins; it does not replace core workflow feature flags in 3.0.

### 2. Personal areas are plugins

A plugin exists for variation in the user's external world, or for an independent add-on product
surface. There are two plugin kinds; both use the same plugin host, manifest, lifecycle,
permissions, trust model and `api_version` contract:

**A. Adapter plugins used through core-owned UX and gates.** The plugin supplies protocol,
vendor, credentials and settings; core owns the generic workflow, UI, permissions, safety and
data model.

- **Printer drivers** (settled in ADR 0001; PrusaLink/Moonraker done, CC1/CC2 in flight).
- **Notification channels** (first new adapter contract; see §4): ntfy, Telegram, Discord,
  webhook, MQTT notifications and future platforms.
- **Filament inventory adapters:** Spoolman and future services/NFC/dryer adapters over core
  filament management.
- **Power/light/accessory adapters:** Home Assistant, Shelly, Tasmota, ESPHome, WLED, etc.;
  core keeps generic controls and safety.
- **Camera/vision providers:** camera sources/protocols and detectors (Obico or alternatives,
  bed-clear checks) that use core state/snapshot/permission primitives.
- **Slicer/ingest adapters:** new slicer protocols or file sources feeding the core queue;
  existing supported slicers may stay built-in or move to bundled adapters.

**B. Independent add-on page plugins.** Features with their own records, loops and pages that
do not modify core pages or replace core workflows:

- Print archive gallery/showcase, service logbook, NFC tag writer, dashboards/kiosk views,
  dataset collection tools, custom reports, MCP/query pages and similar personal surfaces.
- They use the plugin host for data/settings/secrets/lifecycle/tasks/notifications, and later
  the shipped Svelte UI kit + stable host API for their own pages when needed.

### 3. Core pages and plugin UI

- **Core pages** (printer cards, start dialog, queue, requests, settings, history, Me, etc.) are
  Spooler-owned UI. Plugins contribute only **declarative slots** (status, text, badge, small
  button/action/link/facts items) that core validates, filters by auth/visibility and renders
  with Spooler components. Plugins do not inject Svelte widgets/HTML/JS into core pages.
- **Plugin-owned independent pages** (add-on plugins) may use the shipped Svelte bounds: one
  versioned host-shipped Svelte runtime/UI kit + stable host API; bundled and external pages use
  the same mount/loader contract. External plugins ship built assets importing only the host
  kit/runtime — no plugin-bundled JavaScript framework and no new runtime dependency in
  Spooler. Assets are served under a versioned plugin namespace only while the plugin is
  active; data access goes through authenticated/authorized plugin routes and core read models.
- **Just-in-time:** this UI kit/page host is built when the first real add-on plugin page needs
  it. The plugin host and declarative slots already exist; no speculative UI framework.

### 4. Notifications: stable provider API and channel plugins in 3.0

We accept the extra wait to do this like drivers: define a stable notification **channel
provider API** and implement the current external channels (ntfy, Telegram, Discord, webhook)
as bundled channel plugins over it. Core keeps the notification engine, templates/events,
consent, per-user and shared preferences, dedupe/rate limits, rendering, diagnostics, the
generic shared/per-user channel settings schema validation, storage, encryption, UI and routes,
and the browser web-push path inseparable from the PWA/service worker. Channel plugins declare
their field schemas in the manifest and own transport, protocol/provider-specific behavior and
provider-specific data; they do not own storage or recipients. Signed provider contracts remain
additive within `api_version` 1. Web push remains core, and MQTT notifications remain a core
built-in channel in 3.0 because the MQTT integration is core; MQTT notifications move later
together with the MQTT adapter. Future channels are plugins, not core additions.

This is part of 3.0 scope, after the printer-driver conversion (see §7).

### 5. Plugin contracts: capabilities, not features

Core exposes small, versioned, enforced capability surfaces; plugins combine them. Existing
plugin APIs stay (manifest/catalog, settings/secrets, KV/files, declarative slots, notifications
producer, print-start checks, drivers). Further contracts are designed and implemented when a
real plugin needs them, using the two-consumer rule rather than building a universal framework:

- Core actions/requests with explicit actor/permission/visibility/provenance and the safe
  upload/start/check gates; scheduled actions revalidate the original actor's current rights.
- Plugin routes under a namespaced authenticated API with declared permissions/visibility/CSRF
  and lifecycle-bound mounting; core-managed live updates without raw browser sockets.
- Structured plugin persistence: central `spooler.db` with scoped per-plugin table namespaces
  through a core storage API (plugin owns schema/migrations; backup uses the existing SQLite
  snapshot/restore); `plugin-data/<id>/` keeps settings, secrets, KV and large files with a
  manifest/storage-defined backup policy (e.g. large user files follow `include_files`).
- Optional plugin services: versioned in-process service lookup with lifecycle cleanup, no hard
  dependency, for cooperative integrations (for example future plugins handing work to the core
  queue or adapters).
- External-facing compatibility: core keeps stable external surfaces (`/octoprint` adapter,
  external/public API routes) and delegates to the owning core/plugin capability; internal
  core UI APIs are not promised to plugins. Existing #186 core compatibility (old WS ports and
  versionless `/api/printers`) remains as agreed.

No plugin gets raw printer protocol commands, core module imports, raw database/filesystem
access outside its namespace, root-path routes or arbitrary HTML/JS in core slots.

### 6. Bundled plugins are shipped, not privileged

Retained from ADR 0001: bundled means shipped/maintained by Spooler, never API or lifecycle
privilege; every plugin uses the same manifest, loader, forbidden-import rules, timeouts,
failure breaker and trust warning. Bundled adapters ship disabled by default; explicit
enablement or migration/config-based enablement enables only the matching adapter, preserves
explicit overrides and never starts unrelated plugins. Clean installs run only core plus core
workflows. Bundled plugin code is fixed to the Spooler image; enablement and plugin data survive
upgrades. Third-party adapters/add-ons use their own namespaced IDs and are installed explicitly
by an admin.

### 7. 3.0 scope and roadmap

1. **Finish driver plugins:** PrusaLink and Moonraker merged; CC1 and CC2 converted and
   reviewed; remove the core built-in driver path completely (already in progress).
2. **Notification channel provider API + bundled channel plugins:** design the stable provider
   contract and move ntfy, Telegram, Discord and webhook to bundled plugins; this is in 3.0 and
   worth waiting for, following the driver-plugin precedent. Core delivery/preferences/consent/
   rate limits, generic channel settings/validation/storage/UI/routes and web push stay core;
   MQTT notifications stay a core built-in channel in 3.0 and move later with the MQTT adapter.
3. **Ship 3.0:** core keeps queue/planned/requests/Spoolman-until-adapter and the other
   vendor-agnostic capabilities; complete current compatibility/soak/testers (#19), docs and
   beta validation. Do not block 3.0 on moving core workflows into plugins.
4. **Next adapter contract — filament management/Spoolman:** define Spooler's vendor-agnostic
   filament-management API and move/adapt Spoolman as the first bundled adapter plugin over it
   with lossless data/config migration; then other inventory/NFC/dryer adapters can follow.
5. **Other personal adapters and add-on pages just-in-time:** power/light/accessory adapters,
   camera/vision, slicer/ingest, MQTT/HA/automation bridges, gallery/service-log/NFC/dataset
   pages as real demand appears; build each required capability contract with its first real
   plugin.
6. **Revisit #231 package moves** around this settled boundary; update docs/guide and plugin
   examples whenever a contract lands.

Add-on/experimental ideas stay out of core unless they are vendor-agnostic core capability
(e.g. planned starts, cooling ETA, build-plate settings, storage cleanup, queue improvements).
Personal external adapters and independent pages are plugins.

## Relationship to ADR 0001

ADR 0001 remains the historical record and is still authoritative for:

- one plugin contract; bundled means shipped, not privileged;
- all printer drivers as bundled plugins with no privileged core path (and the migration/
  enablement rules for configured printer types);
- the plugin host/catalog, namespaced IDs, strict loader/forbidden imports, permissions,
  settings/secrets/KV/files, declarative slots, notification producer, print-start checks,
  install/upgrade/backup/security model;
- core invariants for safe print/upload/start, permissions/visibility, history/pictures,
  accounting/ledger, storage/backup and trusted in-process plugins.

ADR 0002 **supersedes** the parts of ADR 0001 that assumed every optional user-facing feature
must move out of core in 3.0:

- ADR 0001's "core is the basic machinery; plugins are the surface" scope, including moving
  queue/planned/requests and optional features (Spoolman, MQTT/HA, service logbook, dataset,
  etc.) into bundled plugins, and the related acceptance proof/open questions/implementation
  sequence.
- Feature-flag migration to plugin enablement for core workflows: core features keep core
  feature flags and remain core workflows.
- The classification of Spoolman as a core integration to stay in core indefinitely: it becomes
  an adapter plugin over a vendor-agnostic filament-management capability once that contract
  lands.
- The "all bundled plugins disabled by default" claim is retained for plugins, but core
  workflows and settings remain core and are not plugin enablement.

Anything in ADR 0001 not conflicting with these points stays in force until a future ADR
supersedes it.

## Consequences

- **3.0 is a vendor-agnostic core release plus real adapter plugins** (drivers and, before
  release, notification channels), not a forced migration of core workflows. This avoids the
  large speculative plugin UI/action/storage platform and keeps UX, accounting, safety and
  compatibility intact.
- **Plugin work is driven by real personal variation** and actual add-ons; API surfaces are
  added just-in-time and stay small, testable and enforced.
- **Spooler stays open to better/other solutions:** Spoolman is one adapter over filament
  management; ntfy/Telegram/Discord are adapters over notification delivery; printer protocols
  are adapters over printer control.
- **Still core by design:** queue, planned starts, print requests, history/stats, accounting,
  auth, backup/storage, notifications engine, power safety, camera/print pictures and core UI.
- **Deferred:** moving existing external integrations to adapters (Spoolman after the filament
  API; power/light/camera/etc. as contracts are designed), rich plugin pages/UI kit, plugin
  storage/actions/services/routes and any non-core feature extraction. Track each as real work,
  not speculative architecture.
- **Open follow-ups:** exact notification channel provider API and per-user channel UI; the
  filament-management API + Spoolman adapter migration plan; exact 3.0 soak/release schedule
  with channel plugins included; public issue/guide updates as each PR lands.
