"""A plain, unmodified Home Assistant core for test_tv_local_real_ha.py."""
import pytest


@pytest.fixture
async def hass(tmp_path):
    from homeassistant import bootstrap, loader
    from homeassistant.auth import auth_manager_from_config
    from homeassistant.config_entries import ConfigEntries
    from homeassistant.core import CoreState, HomeAssistant
    core = HomeAssistant(str(tmp_path))
    core.config.skip_pip = True
    loader.async_setup(core)
    core.config_entries = ConfigEntries(core, {})
    await bootstrap.async_load_base_functionality(core)
    core.auth = await auth_manager_from_config(core, [], [])
    core.set_state(CoreState.running)
    yield core
    await core.async_stop(force=True)
