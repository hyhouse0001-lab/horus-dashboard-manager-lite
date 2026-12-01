"""Administrator-only append-only artwork import."""
import asyncio
from datetime import timedelta
from pathlib import Path
import logging
from .transport import Transfer,TransferError
from . import manual_gallery
DOMAIN="horus_gallery_ingest"
SENSOR="sensor.horus_gallery_import"
LOG=logging.getLogger(__name__)
async def async_setup(hass,config):
    from homeassistant.core import callback
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.service import async_register_admin_service
    import voluptuous as vol
    manual_gallery.ROOT=Path(hass.config.path("www","living-gallery","manual"))
    transfer=Transfer()
    lock=asyncio.Lock()
    def receipt(state,**attrs):
        hass.states.async_set(SENSOR,state,{"friendly_name":"HORUS Gallery import",**attrs})
    receipt("ready")
    async def handle(call):
        owner=call.context.user_id
        user=await hass.auth.async_get_user(owner) if owner else None
        if user is None or not user.is_admin or not user.is_active:
            raise HomeAssistantError("Gallery import requires an authenticated active administrator")
        d=call.data
        sha=d["sha256"];op=d["operation"]
        fields={"begin":{"size"},"append":{"index","payload"},"commit":set(),"cancel":set()}
        if set(d)-{"operation","sha256"}!=fields[op]:
            raise HomeAssistantError("Unexpected transfer fields")
        async with lock:
            try:
                if op=="begin":
                    n=transfer.begin(owner,sha,d["size"])
                    receipt("receiving",sha256=sha,chunks=n)
                elif op=="append":
                    n=transfer.append(owner,sha,d["index"],d["payload"])
                    receipt("receiving",sha256=sha,chunks=n)
                elif op=="cancel":
                    transfer.clear(owner,sha)
                    receipt("cancelled",sha256=sha)
                else:
                    raw=transfer.commit(owner,sha)
                    count=await hass.async_add_executor_job(manual_gallery.install,raw)
                    transfer.session=None
                    receipt("imported",sha256=sha,additional_works=count)
                    LOG.info("HORUS_GALLERY_IMPORT verified collection count=%s",count)
            except (TransferError,manual_gallery.assets.AssetError,OSError,ValueError) as exc:
                raise HomeAssistantError("Gallery import rejected: "+type(exc).__name__) from None
    schema=vol.Schema({vol.Required("operation"):vol.In(["begin","append","commit","cancel"]),
        vol.Required("sha256"):vol.Match(r"^[a-f0-9]{64}$"),
        vol.Optional("size"):vol.All(int,vol.Range(min=1,max=12000000)),
        vol.Optional("index"):vol.All(int,vol.Range(min=0,max=124)),
        vol.Optional("payload"):vol.All(str,vol.Length(min=1,max=128000))})
    async_register_admin_service(hass,DOMAIN,"transfer",handle,schema=schema)
    @callback
    def expire(_now):
        if not lock.locked() and transfer.expire(): receipt("expired")
    async_track_time_interval(hass,expire,timedelta(seconds=60))
    return True
