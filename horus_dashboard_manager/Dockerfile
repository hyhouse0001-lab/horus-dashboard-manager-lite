# Home Assistant Green is aarch64. Pin the official base image by immutable digest.
FROM ghcr.io/home-assistant/aarch64-base@sha256:5100b3a2e4741440e7bd587c124920fa3bf02287c4de3cb48aacef7049530ee1
RUN apk add --no-cache python3 py3-pip && python3 -m venv /opt/horus-venv
COPY requirements-runtime.txt /requirements-runtime.txt
RUN /opt/horus-venv/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r /requirements-runtime.txt
COPY dashboard_experience_upgrade.py /dashboard_experience_upgrade.py
COPY remote_upgrade.py /remote_upgrade.py
COPY remote_refine_upgrade.py /remote_refine_upgrade.py
COPY ac_verified_upgrade.py /ac_verified_upgrade.py
COPY ac_verified_presets.py /ac_verified_presets.py
COPY ac_startup_upgrade.py /ac_startup_upgrade.py
COPY standby_lock_upgrade.py /standby_lock_upgrade.py
COPY ac_instant_upgrade.py /ac_instant_upgrade.py
COPY page_idle_upgrade.py /page_idle_upgrade.py
COPY living_remote_presets.py /living_remote_presets.py
COPY tv_power_presets.py /tv_power_presets.py
COPY nursery_awake_stop.py /nursery_awake_stop.py
COPY manager.py /manager.py
COPY device_reporting.py /device_reporting.py
COPY nanit_install.py /nanit_install.py
COPY nanit_latency_upgrade.py /nanit_latency_upgrade.py
COPY blink_recovery_install.py /blink_recovery_install.py
COPY household_watchdogs_install.py /household_watchdogs_install.py
COPY playback_recovery_install.py /playback_recovery_install.py
COPY playback_dot_install.py /playback_dot_install.py
COPY reolink_isolation_install.py /reolink_isolation_install.py
COPY camera_reliability_install.py /camera_reliability_install.py
COPY camera_reliability_workflow.py /camera_reliability_workflow.py
COPY camera_continuity_install.py /camera_continuity_install.py
COPY camera_continuity_workflow.py /camera_continuity_workflow.py
COPY aureus_upgrade.py /aureus_upgrade.py
COPY frontend_efficiency_upgrade.py /frontend_efficiency_upgrade.py
COPY gallery_image_recovery.py /gallery_image_recovery.py
COPY guardian_camera_upgrade.py /guardian_camera_upgrade.py
COPY manual_gallery_upgrade.py /manual_gallery_upgrade.py
COPY nanit_motion_install.py /nanit_motion_install.py
COPY nanit_motion_payload/ /nanit_motion_payload/
COPY reflex_install.py /reflex_install.py
COPY reflex_payload/ /reflex_payload/
COPY reflex_suite_install.py /reflex_suite_install.py
COPY reflex_suite_payload/ /reflex_suite_payload/
COPY sentinel_install.py /sentinel_install.py
COPY veritas_install.py /veritas_install.py
COPY camera_presentation_upgrade.py /camera_presentation_upgrade.py
COPY background_activity.py /background_activity.py
COPY client_enrollment.py /client_enrollment.py
COPY promotion_test_install.py /promotion_test_install.py
COPY stabilization_install.py /stabilization_install.py
COPY veritas_nanit_install.py /veritas_nanit_install.py
COPY nursery_authority.py /nursery_authority.py
COPY velocity_hotfix.py /velocity_hotfix.py
COPY ipad_immersive_upgrade.py /ipad_immersive_upgrade.py
COPY ipad_polish_upgrade.py /ipad_polish_upgrade.py
COPY security_center_upgrade.py /security_center_upgrade.py
COPY fullpage_upgrade.py /fullpage_upgrade.py
COPY nursery_upgrade.py /nursery_upgrade.py
COPY nursery_polish_upgrade.py /nursery_polish_upgrade.py
COPY hatch_player_upgrade.py /hatch_player_upgrade.py
COPY nursery_paired_upgrade.py /nursery_paired_upgrade.py
COPY nursery_no_tv_upgrade.py /nursery_no_tv_upgrade.py
COPY guardian_reflow_upgrade.py /guardian_reflow_upgrade.py
COPY sentinel_illuminated.py /sentinel_illuminated.py
COPY sentinel_payload/ /sentinel_payload/
COPY gallery_ingest_install.py /gallery_ingest_install.py
COPY gallery_ingest_payload/ /gallery_ingest_payload/
COPY sports_record_upgrade.py /sports_record_upgrade.py
COPY nanit_watchdog_frontend.py /nanit_watchdog_frontend.py
COPY gallery_ready_upgrade.py /gallery_ready_upgrade.py
COPY nanit_watchdog_install.py /nanit_watchdog_install.py
COPY nanit_watchdog_payload/ /nanit_watchdog_payload/
COPY final_enhancements.py /final_enhancements.py
COPY illuminated_install.py /illuminated_install.py
COPY illuminated_progress.py /illuminated_progress.py
COPY illuminated_title_gate.py /illuminated_title_gate.py
COPY illuminated_eye_only.py /illuminated_eye_only.py
COPY illuminated_renderer_guard.py /illuminated_renderer_guard.py
COPY illuminated_standby_tv.py /illuminated_standby_tv.py
COPY illuminated_readiness.py /illuminated_readiness.py
COPY illuminated_continuous.py /illuminated_continuous.py
COPY illuminated_early_progress.py /illuminated_early_progress.py
COPY illuminated_mystery.py /illuminated_mystery.py
COPY asset_manager.py /asset_manager.py
COPY asset_bridge.py /asset_bridge.py
COPY simple_home.py /simple_home.py
COPY gallery_import.py /gallery_import.py
COPY manual_gallery.py /manual_gallery.py
COPY gallery_curator.py /gallery_curator.py
COPY nanit_ownership_guard.py /nanit_ownership_guard.py
COPY gallery_observations.py /gallery_observations.py
COPY gallery_upgrade.py /gallery_upgrade.py
COPY ambient_upgrade.py /ambient_upgrade.py
COPY run.sh /run.sh
RUN chmod 0755 /run.sh
RUN /opt/horus-venv/bin/python -c "import sys; sys.path.insert(0, '/'); import manager; assert callable(manager.nanit_latency_upgrade.stage); assert callable(manager.illuminated_install.stage); assert callable(manager.illuminated_progress.stage); assert callable(manager.illuminated_title_gate.stage); assert callable(manager.illuminated_eye_only.stage); assert callable(manager.illuminated_renderer_guard.stage); assert callable(manager.illuminated_standby_tv.stage); assert callable(manager.illuminated_readiness.stage); assert callable(manager.illuminated_continuous.stage); assert callable(manager.illuminated_early_progress.stage); assert callable(manager.illuminated_mystery.stage); assert callable(manager.playback_recovery_install.stage); assert callable(manager.playback_dot_install.stage); assert callable(manager.reolink_isolation_install.stage); assert callable(manager.camera_reliability_workflow.approve); assert callable(manager.gallery_upgrade.apply); assert callable(manager.manual_gallery.install); assert callable(manager.gallery_observations.start); assert callable(manager.ambient_upgrade.approve); assert callable(manager.camera_continuity_workflow.approve); assert callable(manager.frontend_efficiency_upgrade.approve); assert callable(manager.gallery_image_recovery.approve); assert callable(manager.guardian_camera_upgrade.approve); assert callable(manager.guardian_camera_upgrade.rollback); assert callable(manager.manual_gallery_upgrade.approve); assert callable(manager.nanit_motion_install.stage); assert callable(manager.reflex_install.stage); assert callable(manager.gallery_ingest_install.stage); assert callable(manager.sports_record_upgrade.approve); assert callable(manager.nanit_watchdog_install.stage); assert callable(manager.nanit_watchdog_frontend.approve); assert callable(manager.gallery_ready_upgrade.approve); assert callable(manager.final_enhancements.stage); assert callable(manager.nanit_ownership_guard.start)"
RUN /opt/horus-venv/bin/python -c "import sys; sys.path.insert(0, '/'); import reflex_suite_install as suite; assert callable(suite.stage) and callable(suite.rollback_native); suite.candidate()"
RUN /opt/horus-venv/bin/python -c "import sys; sys.path.insert(0, '/'); import sentinel_install as s; assert callable(s.stage) and callable(s.rollback_native) and callable(s.rollback_all); s.candidate(); s.successor()"
CMD ["/run.sh"]
