# Nursery controls — DBM 0.3.71 candidate

Frontend PR: https://github.com/hyhouse0001-lab/horus-home-os/pull/70

Candidate is pinned to immutable frontend commit ffb4438ba7e9b9933859f8bb49ed5d664327c618 and exact byte size and SHA-256. This draft is not approval to merge or install. Exact-head independent frontend review, frontend regressions, ARM64 DBM build and manager tests must pass. If the frontend changes, regenerate the pin and repeat validation.

Apply: install verified DBM 0.3.71, open its Advanced Updates and approve Nursery controls. The installer verifies Fullpage and changes only the kiosk frontend asset, preserves Sports, and records a rollback journal. No Core restart. Rollback: Operational controls > Restore Fullpage frontend. The existing interrupted-update recovery remains available.

Runtime acceptance: manual nursery control page on Lenovo, iPad and iPhone (no clipped controls), native detail dialogs, playback and sound selection, current volume, AC Yes/No and exact mode/temperature, no auto camera display while routine explicitly Awake, auto alert retained for unknown routine state, and manual camera remains accessible. Schedule physical testing while nursery use permits. Existing sleep script still changes bedroom Spot volume; no changes to that script. If Hatch reports no valid sound selected, fallback selects its listed WhiteNoise track, then explicitly starts playback if still idle; no volume override.
