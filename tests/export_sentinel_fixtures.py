"""Export the exact pinned sources the SENTINEL staging tests need (run with a HORUS HOME OS checkout).

    python tests/export_sentinel_fixtures.py /path/to/horus-home-os

Fixtures are test inputs only. The installer still verifies every byte against
its own git-blob pins, so a stale or altered fixture fails the tests.
"""
import shutil, subprocess, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "horus_dashboard_manager"))
import sentinel_install as s
import veritas_install as v
import promotion_test_install as p
import stabilization_install as stab
OUT = HERE / "fixtures" / "sentinel_sources"
PREDECESSOR_REF = "eec5b4dbadc56e67d1ff3a5e6029b8cfbae1a77c"
ILLUMINATED_OLD_REF = "f9f9296069083047fca5bf926a4e4b3c444fb68e"

def export(repo):
    shutil.rmtree(OUT, ignore_errors=True)
    wanted = [(PREDECESSOR_REF, s.hw.SOURCES[s.hw.BLINK] + n) for n in s.prev.BLINK_NEW]
    wanted += [(s.REF, s.hw.SOURCES[s.hw.BLINK] + n) for n in s.BLINK_CHANGED]
    wanted += [(s.illuminated.REF, s.illuminated.old.SOURCE + n) for n in s.illuminated.CHANGED]
    tree = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", ILLUMINATED_OLD_REF,
                           "branding_engine/custom_components/horus_branding"], check=True, capture_output=True, text=True).stdout.split()
    wanted += [(ILLUMINATED_OLD_REF, p) for p in tree]
    # PROJECT VERITAS successor files.
    wanted += [(v.REF, s.hw.SOURCES[s.hw.BLINK] + n) for n in v.BLINK_CHANGED]
    wanted += [(v.REF, v.BACKGROUND_SOURCE + n) for n in v.BACKGROUND_FILES]
    wanted += [(p.REF, p.SOURCES[d] + n) for d in p.CHANGED for n in p.CHANGED[d]]
    # PROJECT STABILIZATION A/A2/B.
    wanted += [(stab.REF, stab.SOURCES[d] + n) for d in stab.CHANGED for n in stab.CHANGED[d]]
    wanted += [(stab.REF, stab.NURSERY_SOURCE + n) for n in list(stab.NURSERY_FILES) + ["configuration.fragment.yaml"]]
    for ref, path in wanted:
        raw = subprocess.run(["git", "-C", repo, "show", "%s:%s" % (ref, path)], check=True, capture_output=True).stdout
        target = OUT / ref / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    print("exported %d files" % len(wanted))

if __name__ == "__main__":
    export(sys.argv[1])
