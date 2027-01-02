"""Every feature and config field that exists server-side must be reachable in the UI.

Each settings page lists its own feature switches through FeaturePanel keys={[...]};
features without a page live in Optional modules, Server owns update_check, API
access owns external_api, and
notification channel features stay on Notifications. Config-field groups live in
web/src/lib/spooler/integration-groups.ts and are rendered by IntegrationSettings.
A feature or config field that no list claims simply never shows up, which bit us
twice in practice (the bridge config, then the bridge's own feature flag).
These tests pin the coupling.
"""
import re
from pathlib import Path

import config
import features

_SETTINGS = Path(__file__).parent.parent / "web" / "src" / "routes" / "settings"
_LIB = Path(__file__).parent.parent / "web" / "src" / "lib" / "spooler"

# Features managed outside a FeaturePanel row:
# external_api has its own switch on API access; file_upload is a precondition
# consumed by other features; report_problem is the footer diagnostics button.
_NOT_ON_FEATURE_PANEL = {"external_api", "file_upload", "report_problem"}

# Config-field prefixes managed on their own pages, not Integrations:
# the backup interval on Backup, the advanced-control log on the printer
# controls, the plugin notification ceiling on Notifications.
_NOT_INTEGRATIONS_PREFIXES = {"backup.", "control.", "notify."}


def _page(name: str) -> str:
    return (_SETTINGS / name / "+page.svelte").read_text()



def test_every_feature_is_listed_in_a_feature_panel_or_allowed():
    listed: set[str] = set()
    for path in sorted(_SETTINGS.glob("**/+page.svelte")):
        for block in re.findall(r"FeaturePanel\s+keys=\{\[([^\]]*)\]", path.read_text(), re.S):
            listed.update(re.findall(r"'([a-z_0-9]+)'", block))
    missing = [k for k in features.FEATURES
               if k not in listed and k not in _NOT_ON_FEATURE_PANEL
               and not k.startswith("notify_")]   # channels: pinned separately
    assert not missing, (
        f"features with no FeaturePanel row on any settings page: {missing}. Add them to a "
        f"page's FeaturePanel keys or to the allowlist here")


def test_every_notification_feature_is_a_channel_on_the_notifications_page():
    source = _page("notifications") + _page("plugins") + _page("shared-destinations")
    missing = [k for k in features.FEATURES if k.startswith("notify_") and k not in source]
    assert not missing, (
        f"core notification features with no switch in the destinations UI: {missing}. "
        f"Plugin channels come generically from their [channel] manifests, not a hardcoded UI list")


def test_every_config_field_has_an_integration_group():
    groups = (_LIB / "integration-groups.ts").read_text()
    claimed = set(re.findall(r"prefix: '([a-z_0-9]+\.)'", groups))
    unclaimed = sorted({k.split(".", 1)[0] + "." for k in config.FIELDS} - claimed - _NOT_INTEGRATIONS_PREFIXES)
    assert not unclaimed, (
        f"config field prefixes belonging to no settings page: {unclaimed}. Add a group "
        f"to web/src/lib/spooler/integration-groups.ts, or to the allowlist here")


def test_integration_group_gates_and_advanced_fields_exist():
    """Feature gates and Show advanced lists must name real features and config fields."""
    source = (_LIB / "integration-groups.ts").read_text()
    for key in re.findall(r"feature: '([a-z_0-9]+)'", source):
        assert key in features.FEATURES, f"integration group feature {key!r} is not registered"
    for key in re.findall(r"enabledField: '([^']+)'", source):
        assert key in config.FIELDS, f"integration group enabledField {key!r} is not a config field"
    for block in re.findall(r"advanced: \[([^\]]*)\]", source):
        for key in re.findall(r"'([^']+)'", block):
            assert key in config.FIELDS, f"Show advanced field {key!r} is not a config field"


# ── Config field TYPES must reach an operable control ────────────────────────
# Reachability alone does not catch a type the renderer never learned: a channel renderer
# once shipped type-blind, so a bool showed as a textbox saying "true" (fixed in #84).
# These two renderers are where the server's field types flow into controls.

_TEXT_TYPES = {"url", "text", "path"}                  # plain text input on purpose
# The control each type must reach, as the renderers write it (`f.type === 'secret' ? 'password' : ...`).
_BRANCHED_TYPES = {"bool": r"type === 'bool'\)?\s*\{?", "int": r"type === 'int' \? 'number'", "secret": r"(?:f\.secret|type === 'secret') \? 'password'"}


def test_every_config_field_type_has_a_control_branch():
    declared = {f.type for f in config.FIELDS.values()}
    unknown = declared - _TEXT_TYPES - set(_BRANCHED_TYPES)
    assert not unknown, (
        f"new config field type(s) {unknown}: give the renderers a control branch (and add the "
        f"type to _BRANCHED_TYPES), or declare it text-on-purpose in _TEXT_TYPES")
    for name, path in (("IntegrationSettings", _LIB / "IntegrationSettings.svelte"),
                       ("DestinationCard", _LIB / "DestinationCard.svelte")):
        source = path.read_text()
        for typ, pattern in _BRANCHED_TYPES.items():
            assert re.search(pattern, source), (
                f"{name}: the field renderer has no working `{typ}` branch "
                f"(expected `{pattern}`); a {typ} field would show as the wrong control")


def test_settings_search_features_are_registered():
    source = (_LIB / "settings-sections.ts").read_text()
    for block in re.findall(r"searchFeatures: \[([^\]]*)\]", source):
        for key in re.findall(r"'([a-z_0-9]+)'", block):
            assert key in features.FEATURES, f"settings search feature {key!r} is not registered"


def test_the_guide_and_the_app_name_settings_pages_as_the_menu_does():
    """"Settings → Webhook buttons" sends a reader looking for a page called something else."""
    menu = set(re.findall(r"label: '([^']+)'", (_LIB / "settings-sections.ts").read_text()))
    assert "Buttons" in menu
    root = Path(__file__).parent.parent
    src = root / "web" / "src"
    texts = [root / "README.md", *sorted((root / "guide/docs").glob("*.md")), *sorted((root / "docs").glob("*.md")),
             *sorted(src.rglob("*.svelte")), *sorted(src.rglob("*.ts")), *sorted(root.glob("*.py"))]
    # The printer's own screen has a Settings → Network, where the CC2 shows its password.
    known = menu | {"Network"}
    wrong = []
    for path in texts:
        # One line, so a name that wraps is read whole.
        plain = " ".join(path.read_text().replace("*", "").replace("&amp;", "&").split())
        for rest in re.findall(r"Settings (?:→|->) (?=([A-Z].{0,40}))", plain):
            if not any(rest.startswith(name) for name in known):
                wrong.append(f"{path.relative_to(root)}: Settings → {rest}")
    assert wrong == []


def test_every_feature_has_a_working_guide_link():
    source = (_LIB / "feature-guides.ts").read_text()
    mapping = dict(re.findall(r"([a-z_0-9]+): '([^']+)'", source.split("FEATURE_GUIDES", 1)[1]))
    assert set(mapping) == set(features.FEATURES)
    root = Path(__file__).parent.parent
    for key, target in mapping.items():
        path, _, anchor = target.partition("#")
        md = root / "guide" / "docs" / (path.rstrip("/") + ".md")
        assert md.exists(), f"{key}: guide page {md} does not exist"
        if anchor:
            text = md.read_text()
            ids = set(re.findall(r"\{#([a-z0-9-]+)\}", text))
            for line in text.splitlines():
                if line.startswith("#"):
                    heading = line.lstrip("#").strip()
                    ids.add(re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-"))
            assert anchor in ids, f"{key}: guide anchor #{anchor} not found in {md.name}"
