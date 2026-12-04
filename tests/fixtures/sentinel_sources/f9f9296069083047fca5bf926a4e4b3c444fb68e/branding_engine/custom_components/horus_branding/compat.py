"""Compatibility validation for the HORUS Branding Engine.

Pure functions (no Home Assistant imports) so they can be unit-tested offline.
The rule is: only touch an integration point we can prove exists in the
installed frontend. Anything unproven is skipped and reported — never forced.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from .const import INDEX_MARKERS, MIN_HA_VERSION, SHADOW_MAP


@dataclass
class CompatReport:
    ha_version: str = "unknown"
    frontend_version: str = "unknown"
    ha_supported: bool = False
    frontend_dir: str | None = None
    index_markers: dict = field(default_factory=dict)
    shadow_ok: dict = field(default_factory=dict)      # url -> our file path
    shadow_skipped: dict = field(default_factory=dict)  # url -> reason
    warnings: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "ha_version": self.ha_version, "frontend_version": self.frontend_version,
            "ha_supported": self.ha_supported, "index_markers": self.index_markers,
            "shadowed": sorted(self.shadow_ok), "skipped": self.shadow_skipped, "warnings": self.warnings,
        }


def parse_version(v: str) -> tuple[int, int]:
    m = re.match(r"(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def find_index_template(frontend_dir: Path) -> Path | None:
    for name in ("index.html", "index.html.template"):
        p = frontend_dir / name
        if p.is_file():
            return p
    return None


def validate(ha_version: str, frontend_dir: Path | None, our_dir: Path, frontend_version: str = "unknown",
             shadow_enabled: bool = True) -> CompatReport:
    r = CompatReport(ha_version=ha_version, frontend_version=frontend_version)
    r.ha_supported = parse_version(ha_version) >= MIN_HA_VERSION
    if not r.ha_supported:
        r.warnings.append(f"Home Assistant {ha_version} is older than {MIN_HA_VERSION[0]}.{MIN_HA_VERSION[1]}; branding disabled")
        return r
    if frontend_dir is None or not Path(frontend_dir).is_dir():
        r.warnings.append("hass_frontend package not found; static icon shadowing skipped")
        for url in SHADOW_MAP:
            r.shadow_skipped[url] = "frontend package not located"
        return r
    frontend_dir = Path(frontend_dir)
    r.frontend_dir = str(frontend_dir)
    idx = find_index_template(frontend_dir)
    text = idx.read_text(encoding="utf-8", errors="replace") if idx else ""
    r.index_markers = {m: (m in text) for m in INDEX_MARKERS}
    if idx is None:
        r.warnings.append("frontend index template not found; loading-screen logo not shadowed")
    for url, (ours, original_rel) in SHADOW_MAP.items():
        if not shadow_enabled:
            r.shadow_skipped[url] = "disabled in configuration"
            continue
        if not (frontend_dir / original_rel).is_file():
            r.shadow_skipped[url] = "not present in this frontend version"
            continue
        if url.endswith("home-assistant-logo-loading.svg") and not all(r.index_markers.values()):
            r.shadow_skipped[url] = "launch-screen markup changed in this frontend version"
            continue
        if not (our_dir / ours).is_file():
            r.shadow_skipped[url] = f"branding asset missing: {ours}"
            continue
        r.shadow_ok[url] = str(our_dir / ours)
    return r
