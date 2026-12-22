import asyncio
import base64
from types import SimpleNamespace

import pytest
from plugin.plugins.neko_sous import NekoSousPlugin
from plugin.plugins.neko_sous.client import NekoSousClient
from plugin.plugins.neko_sous.playmate import AVATAR_PREFIX, normalize_profile


def test_profile_accepts_png_and_valid_profile_link():
    # A small PNG with a valid IHDR. Browser uploads supply the actual encoded PNG.
    image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aL9sAAAAASUVORK5CYII="
    profile = normalize_profile("  副厨  ", AVATAR_PREFIX + image, "https://example.com/chef")
    assert profile == {"name": "副厨", "avatar": AVATAR_PREFIX + image, "profile_url": "https://example.com/chef"}


@pytest.mark.parametrize("name,avatar,url", [
    ("", "", ""), ("x" * 49, "", ""), ("a\nb", "", ""), ("Neko", "file:///avatar.png", ""),
    ("Neko", "", "javascript:alert(1)"), ("Neko", "", "https://user:pass@example.com/"),
    ("Neko", AVATAR_PREFIX + "A" * 52000, ""),
    ("Neko", AVATAR_PREFIX + base64.b64encode(b"not png").decode(), ""),
])
def test_profile_rejects_invalid_values(name, avatar, url):
    with pytest.raises(ValueError):
        normalize_profile(name, avatar, url)


@pytest.mark.asyncio
async def test_save_profile_persists_client_preferences_without_game_connection():
    saved = {}

    class Config:
        async def set(self, key, value):
            saved[key] = value.copy()

    client = NekoSousClient()
    plugin = SimpleNamespace(config=Config(), _settings_lock=asyncio.Lock(), _client=client, _snapshot=client.snapshot)
    await NekoSousPlugin.save_playmate_profile(plugin, name="Chef", avatar="", profile_url="https://example.com/chef")
    assert saved["playmate_profile"] == client.playmate_profile == {"name": "Chef", "avatar": "", "profile_url": "https://example.com/chef"}
    await NekoSousPlugin.save_playmate_profile(plugin, name="", avatar="", profile_url="")
    assert saved["playmate_profile"]["name"] == "Chef"
    assert client.last_error["code"] == "invalid_playmate_profile"
