"""PROJECT VERITAS actions: horus_background.get_history / get_summary / get_reconciliation (read-only),
report_display and enrollment_status (dashboard clients), run_reconciliation and client
enrollment decisions (authorize_client / forget_client / get_client_requests; administrator or system).

Loaded automatically as a dependency of horus_blink_recovery (no configuration.yaml entry).
The ledger itself lives in horus_blink_recovery's VERITAS runtime; these actions delegate to
it at call time and fail clearly if it is not running.
"""
DOMAIN = "horus_background"
OWNER = "horus_blink_recovery"


async def async_setup(hass, config):
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import HomeAssistantError, Unauthorized

    def runtime():
        watcher = hass.data.get(OWNER)
        veritas = getattr(watcher, "veritas", None)
        if veritas is None or veritas.ledger is None:
            raise HomeAssistantError("HORUS VERITAS ledger is not running")
        return veritas

    async def user_of(call):
        uid = call.context.user_id
        return await hass.auth.async_get_user(uid) if uid else None

    async def read_only(call):
        # Any authenticated user (ChatGPT's token, the DBM supervisor token) or a system/automation call.
        if call.context.user_id and await user_of(call) is None:
            raise Unauthorized()

    def payload(call):
        return dict(call.data)

    async def get_history(call):
        await read_only(call)
        try:
            return await runtime().get_history(payload(call))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def get_summary(call):
        await read_only(call)
        try:
            return await runtime().get_summary(payload(call))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def get_reconciliation(call):
        await read_only(call)
        try:
            return await runtime().get_reconciliation(payload(call))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def run_reconciliation(call):
        user = await user_of(call)
        if call.context.user_id and (user is None or not user.is_admin):
            raise Unauthorized()
        v = runtime()
        data = payload(call)
        try:
            start, end = v.window(data) if (data.get("start") or data.get("hours") or data.get("end")) else (None, None)
            res = await v.reconcile("manual", start, end)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        return {"schema": "horus_veritas_run_v1", "run_id": res["run_id"], "status": res["status"],
                "coverage": res["coverage"], "counts": res["counts"],
                "incident_transitions": {k: len(x) for k, x in res["incident_transitions"].items()}}

    async def require_admin(call):
        user = await user_of(call)
        if user is None or not user.is_admin:
            raise Unauthorized()

    async def promotion_test(call):
        # Same trusted Supervisor/system path as reconciliation; an identified
        # Home Assistant user must be an administrator.
        if call.context.user_id:
            await require_admin(call)
        runtime()
        watcher = hass.data.get(OWNER)
        try:
            data = payload(call)
            if data.get("cancel") is True:
                return watcher.cancel_promotion_test()
            return watcher.start_promotion_test(data.get("camera"))
        except (ValueError, TypeError) as exc:
            raise HomeAssistantError(str(exc)) from exc

    def identity(call, user):
        """(authenticated identity, claimed label). The label is only a human hint supplied by an
        administrator caller (DBM names its ingress user); it never replaces the identity."""
        base = (getattr(user, "name", None) or call.context.user_id) or "system"
        claimed = payload(call).get("actor")
        return base, (claimed if isinstance(claimed, str) and claimed else None)

    async def authorize_client(call):
        await require_admin(call)
        user = await user_of(call)
        data = payload(call)
        uid = data.get("user_id")
        if uid is not None and (not isinstance(uid, str) or await hass.auth.async_get_user(uid) is None):
            raise HomeAssistantError("Unknown Home Assistant user")
        allow = data.get("allow", True)
        if not isinstance(allow, bool):
            raise HomeAssistantError("allow must be true or false")
        v = runtime()
        try:
            actor, claimed = identity(call, user)
            return await v.run(lambda: v.ledger.authorize_client(data.get("client_id"), uid, allow, actor=actor,
                                                                 method=data.get("method"), claimed=claimed))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def forget_client(call):
        await require_admin(call)
        user = await user_of(call)
        v = runtime()
        try:
            actor, _ = identity(call, user)
            return await v.run(lambda: v.ledger.forget_client(payload(call).get("client_id"), actor=actor))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def get_client_requests(call):
        await require_admin(call)
        v = runtime()
        return {"schema": "horus_veritas_clients_v2", "clients": await v.run(v.ledger.client_requests),
                "audit": await v.run(lambda: v.ledger.client_audit(100)),
                "refused": await v.run(v.ledger.refused_requests)}

    async def enrollment_status(call):
        # Any authenticated dashboard user may ask about its own client. Asking records a bounded
        # pending request; it never grants trust. Status for another user's client is never revealed.
        uid = call.context.user_id
        if not uid or await user_of(call) is None:
            raise Unauthorized()
        client = payload(call).get("client")
        if not isinstance(client, dict):
            raise HomeAssistantError("client required")
        if len(client) > 12 or any(not isinstance(k, str) or len(k) > 32 or (v is not None and not isinstance(v, (str, int, bool)))
                                   or (isinstance(v, str) and len(v) > 200) for k, v in client.items()):
            raise HomeAssistantError("Invalid client description")       # bounded before any storage
        v = runtime()
        status = await v.run(lambda: v.ledger.request_enrollment(client.get("id"), uid, client))
        if status == "user_mismatch":
            status = "pending"
        cid = client.get("id")
        return {"schema": "horus_veritas_enrollment_v1", "client_id": cid if isinstance(cid, str) and status != "invalid" else None,
                "status": status}

    async def report_display(call):
        # Authenticated is not the same as trusted: explicitly enroll each device/user.
        uid = call.context.user_id
        if not uid or await user_of(call) is None:
            raise Unauthorized()
        data = payload(call)
        client = data.get("client")
        if not isinstance(client, dict) or not isinstance(client.get("session"), str) or not client["session"]:
            raise HomeAssistantError("Client session required")
        v = runtime()
        if not await v.run(v.ledger.client_authorized, client.get("id"), uid):
            raise Unauthorized()
        try:
            job = v.report(data)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        v = runtime()
        stored = await v.run(job)
        # Only a validated, persisted advancing-frame report for this exact
        # synthetic event can grant the display hold. No trust in raw payload.
        watcher = hass.data.get(OWNER)
        trial = getattr(getattr(watcher, "promotion_trial", None), "active", None)
        if stored and trial and trial["first_frame_reported_at"] is None:
            eid, target = trial["event_id"], "blink:" + trial["key"]
            def has_frame():
                return bool(v.ledger.db.execute(
                    "SELECT 1 FROM displays WHERE event_id=? AND target=? AND client_id=? "
                    "AND kind='motion' AND synthetic=1 AND first_frame_at IS NOT NULL "
                    "AND first_frame_received_at IS NOT NULL AND outcome IN ('open','confirmed') LIMIT 1",
                    (eid, target, client["id"])).fetchone())
            if await v.run(has_frame):
                watcher.confirm_promotion_test(eid)
        if payload(call).get("synthetic") is not True:
            # Synthetic test telemetry never counts as a device's last successful report.
            await v.run(lambda: v.ledger.mark_report_ok(client["id"]))
        v.schedule_publish()
        return {"stored": stored}

    hass.services.async_register(DOMAIN, "promotion_test", promotion_test, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "get_history", get_history, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "get_summary", get_summary, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "get_reconciliation", get_reconciliation, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "run_reconciliation", run_reconciliation, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "report_display", report_display, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "authorize_client", authorize_client, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "get_client_requests", get_client_requests, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "forget_client", forget_client, supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "enrollment_status", enrollment_status, supports_response=SupportsResponse.ONLY)
    return True
