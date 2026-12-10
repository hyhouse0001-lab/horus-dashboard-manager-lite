#!/usr/bin/env python3
"""WORKSTREAM J: static production manifest (v2: historical vs effective pins).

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


COMPONENT_RE = re.compile(r"custom_components/([a-z_]+)/")
FRAGMENT_RE = re.compile(r'^FRAGMENT\s*=\s*b"([a-z_]+):', re.M)


INSTALL_NAMES = {"CHANGED", "AFTER", "VERSIONS", "NATIVE", "NATIVE_FILES", "FILES", "PINS", "SOURCES", "SOURCE"}


def installed_components(src, known, consts):
    """Components a module installs: it must define install pins (CHANGED/AFTER/VERSIONS/...)
    and name the component literally or through another module's constant (hw.BLINK)."""
    tree = ast.parse(src)
    defined = {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    if not defined & INSTALL_NAMES:
        return []
    aliases = {a.asname or a.name: a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    found = set(COMPONENT_RE.findall(src))
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in INSTALL_NAMES for t in n.targets):
            for sub in ast.walk(n.value):
                if isinstance(sub, ast.Constant) and sub.value in known:
                    found.add(sub.value)
                if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
                    target = consts.get(aliases.get(sub.value.id, ""), {}).get(sub.attr)
                    if target:
                        found.add(target)
    return sorted(found)


def release_chain(manager_src):
    """DBM's own precedence: the order of *_phase() tests in current_advanced_release (newest
    first), each resolved to the installer module its phase function delegates to."""
    tree = ast.parse(manager_src)
    aliases, phase_module, order = {}, {}, []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name] = a.name
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.endswith("_phase"):
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "phase"
                        and isinstance(sub.func.value, ast.Name) and sub.func.value.id in aliases):
                    phase_module[node.name] = aliases[sub.func.value.id]
                    break
        if isinstance(node, ast.FunctionDef) and node.name == "current_advanced_release":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id.endswith("_phase"):
                    if sub.func.id not in order:
                        order.append(sub.func.id)
    return [phase_module[f] for f in order if f in phase_module]


def effective(installers, chain):
    """Which pin is in effect for each deployed artefact *if* every release in the chain was
    applied in order (DBM refuses out-of-order applies). Confirm live with J1-J4."""
    out = {"frontend": None, "components": {}, "config_fragments": {}, "rollback_dependencies": {}}
    for name in chain:                                   # newest first
        pins = installers.get(name, {})
        if out["frontend"] is None and pins.get("frontend_files"):
            out["frontend"] = {"installer": name, "home_os_ref": pins.get("home_os_ref"), "files": pins["frontend_files"]}
        for comp in pins.get("components", []):
            out["components"].setdefault(comp, {"installer": name, "home_os_ref": pins.get("home_os_ref"),
                                                **({"bundled_payload": True} if pins.get("bundled_payload") else {})})
    for name, pins in installers.items():                # independent (non-chain) installers
        for comp in pins.get("components", []):
            out["components"].setdefault(comp, {"installer": name, "home_os_ref": pins.get("home_os_ref"), "independent": True})
        for frag in pins.get("config_fragments", []):
            out["config_fragments"][frag] = name
    used = {v["installer"] for v in out["components"].values()} | ({out["frontend"]["installer"]} if out["frontend"] else set())
    for name in sorted(used):
        deps = [d for d in installers.get(name, {}).get("imports", []) if d in installers]
        out["rollback_dependencies"][name] = deps
    return out


def main():
    dbm_commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    version = re.search(r"^version:\s*(\S+)", (PKG / "config.yaml").read_text(), re.M)
    installers = {}
    sources = {p.stem: p.read_text(encoding="utf-8") for p in sorted(PKG.glob("*.py"))}
    known = set()
    for src in sources.values():
        known.update(COMPONENT_RE.findall(src))
    consts = {}                                          # module -> {NAME: "horus_x"}
    for mod, src in sources.items():
        for node in ast.parse(src).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Constant) and node.value.value in known):
                consts.setdefault(mod, {})[node.targets[0].id] = node.value.value
    for path in sorted(PKG.glob("*.py")):
        pins = module_pins(path)
        src = sources[path.stem]
        top = {t.id: n.value for n in ast.parse(src).body if isinstance(n, ast.Assign)
               for t in n.targets if isinstance(t, ast.Name)}
        domain = literal(top["DOMAIN"]) if "DOMAIN" in top else None
        bundled = ("PAYLOAD" in top and isinstance(domain, str) and re.fullmatch(r"horus_[a-z_]+", domain) is not None
                   and bool(set(top) & INSTALL_NAMES))
        if pins.get("home_os_ref") or bundled:
            # Bundled-payload installers (payload shipped inside this add-on, no horus-home-os ref)
            # are releases too and must appear in the manifest (review: nanit_ingest_install).
            pins.setdefault("home_os_ref", None)
            if bundled:
                pins["bundled_payload"] = True
            pins["components"] = sorted(set(installed_components(src, known, consts)) | ({domain} if bundled else set()))
            pins["config_fragments"] = FRAGMENT_RE.findall(src)
            pins["imports"] = sorted({a.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Import) for a in n.names})
            installers[path.stem] = pins
    chain = release_chain((PKG / "manager.py").read_text(encoding="utf-8"))
    addons = {}
    for cfg in sorted(ROOT.glob("*/config.yaml")):
        text = cfg.read_text(encoding="utf-8")
        name = re.search(r"^name:\s*\"?([^\"\n]+)", text, re.M)
        ver = re.search(r"^version:\s*\"?([^\"\n]+)", text, re.M)
        addons[cfg.parent.name] = {"name": name and name.group(1).strip(), "version": ver and ver.group(1).strip()}
    refs = sorted({p["home_os_ref"] for p in installers.values() if p.get("home_os_ref")})
    json.dump({"schema": "horus_production_manifest_v2", "dbm_repo": "hyhouse0001-lab/horus-dashboard-manager-lite",
               "dbm_commit": dbm_commit, "dbm_version": version and version.group(1),
               "home_os_repo": "hyhouse0001-lab/horus-home-os", "addons": addons,
               "release_chain_newest_first": chain,
               "effective_if_chain_applied": effective(installers, chain),
               "note": ("'installers' is every historical pin (not each an active component). "
                        "'effective_if_chain_applied' is derived statically; confirm live with J1-J4."),
               "distinct_home_os_refs": len(refs), "installers": installers},
              sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
