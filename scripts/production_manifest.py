#!/usr/bin/env python3
"""WORKSTREAM J: static production manifest.

Reads every DBM installer module (without importing or executing it) and lists each
pinned horus-home-os commit, frontend asset hash and native component version it can
install. Output is deterministic JSON so two runs on the same DBM commit diff cleanly.

What is *actually* applied on HA Green is runtime state (DBM /data markers and the
Lovelace resource ?v= hash); docs/production-manifest.md lists the read-only queries
that confirm it. This script never contacts Home Assistant or GitHub.

usage: scripts/production_manifest.py [DBM_REPO_ROOT] > manifest.json
"""
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])
PKG = ROOT / "horus_dashboard_manager"
SHA40 = re.compile(r"^[0-9a-f]{40}$")


def literal(node):
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def module_pins(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            names[node.targets[0].id] = node.value
    out = {}
    ref = literal(names["REF"]) if "REF" in names else None
    asset = names.get("ASSET")
    if isinstance(asset, ast.Dict):
        for k, val in zip(asset.keys, asset.values):
            key = literal(k)
            if key == "ref":
                r = literal(val)
                ref = r if isinstance(r, str) else ref
            elif key == "files" and isinstance(val, ast.List):
                files = []
                for item in val.elts:
                    if isinstance(item, ast.Dict):
                        files.append({literal(a): literal(b) for a, b in zip(item.keys, item.values)
                                      if literal(a) in ("path", "size", "sha256")})
                out["frontend_files"] = files
    if isinstance(ref, str) and SHA40.match(ref):
        out["home_os_ref"] = ref
    for name in ("VERSIONS", "SOURCE", "SOURCES", "RELEASE_ID"):
        if name in names:
            value = literal(names[name])
            if value is not None:
                out[name.lower()] = value
    return out


def main():
    dbm_commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    version = re.search(r"^version:\s*(\S+)", (PKG / "config.yaml").read_text(), re.M)
    installers = {}
    for path in sorted(PKG.glob("*.py")):
        pins = module_pins(path)
        if pins.get("home_os_ref"):
            installers[path.stem] = pins
    addons = {}
    for cfg in sorted(ROOT.glob("*/config.yaml")):
        text = cfg.read_text(encoding="utf-8")
        name = re.search(r"^name:\s*\"?([^\"\n]+)", text, re.M)
        ver = re.search(r"^version:\s*\"?([^\"\n]+)", text, re.M)
        addons[cfg.parent.name] = {"name": name and name.group(1).strip(), "version": ver and ver.group(1).strip()}
    refs = sorted({p["home_os_ref"] for p in installers.values()})
    json.dump({"schema": "horus_production_manifest_v1", "dbm_repo": "hyhouse0001-lab/horus-dashboard-manager-lite",
               "dbm_commit": dbm_commit, "dbm_version": version and version.group(1),
               "home_os_repo": "hyhouse0001-lab/horus-home-os", "addons": addons,
               "distinct_home_os_refs": len(refs), "installers": installers},
              sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
