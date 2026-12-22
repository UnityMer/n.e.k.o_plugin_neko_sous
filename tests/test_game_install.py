import asyncio
import io
import json
import os
import struct
import zipfile
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest
from plugin.plugins.neko_sous import NekoSousPlugin
from plugin.plugins.neko_sous import game_directory as discovery
from plugin.plugins.neko_sous import game_installer as installer
from plugin.plugins.neko_sous.game_directory import LEGACY_DLL, LEGACY_PDB, PLUGIN_FILES, InstallError


def pe(machine=0x014C):
    data = bytearray(128)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, machine)
    return bytes(data)


def game(root, machine=0x014C):
    managed = root / "Overcooked2_Data/Managed"
    managed.mkdir(parents=True)
    (managed / "Assembly-CSharp.dll").write_bytes(b"game reference fixture")
    (root / "Overcooked2.exe").write_bytes(pe(machine))
    return root


def archive(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as zipped:
        for name, contents in files.items():
            zipped.writestr(name, contents)
    return stream.getvalue()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    folder = tmp_path / "release"
    folder.mkdir()
    framework_files = {"winhttp.dll": pe(), "doorstop_config.ini": b"[General]\nenabled=true\ntarget_assembly=BepInEx\\core\\BepInEx.Preloader.dll\n",
                       "BepInEx/core/BepInEx.dll": b"framework", "BepInEx/core/BepInEx.Preloader.dll": b"preloader"}
    framework = archive(framework_files)
    monkeypatch.setattr(installer, "FRAMEWORK_SHA256", installer.sha256(framework))
    monkeypatch.setattr(discovery, "file_version", lambda path: "5.4.23.6" if path.is_file() else None)
    (folder / installer.FRAMEWORK_FILE).write_bytes(framework)
    files = {name: f"the release component {index}".encode() for index, name in enumerate(PLUGIN_FILES)}
    package = archive(files)
    (folder / installer.PLUGIN_FILE).write_bytes(package)
    manifest = {"schema_version": 1, "version": "0.1.0", "release_tag": "v0.1.0", "protocol_version": 1,
                "game": {"steam_app_id": 728880, "platform": "windows", "architecture": "x86"},
                "framework": {"version": installer.FRAMEWORK_VERSION, "file": installer.FRAMEWORK_FILE,
                              "sha256": installer.FRAMEWORK_SHA256, "url": installer.FRAMEWORK_URL},
                "plugin": {"file": installer.PLUGIN_FILE, "size": len(package), "sha256": installer.sha256(package),
                           "files": {name: installer.sha256(data) for name, data in files.items()}}}
    path = folder / "install-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return SimpleNamespace(path=path, files=files, framework=framework_files, manifest=manifest)


def no_network(*_):
    pytest.fail("Local installation must not download existing assets")


def put(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def test_discover_steam_library_and_read_executable_architecture(tmp_path):
    steam = tmp_path / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    library = tmp_path / "Steam Library"
    root = game(library / "steamapps/common/Custom Overcooked")
    escaped = str(library).replace("\\", "\\\\")
    (steam / "steamapps/libraryfolders.vdf").write_text(f'"libraryfolders" {{ "1" {{ "path" "{escaped}" }} }}', encoding="utf-8")
    (library / "steamapps/appmanifest_728880.acf").write_text('"AppState" { "installdir" "Custom Overcooked" }', encoding="utf-8")
    assert discovery.discover_game_directory([steam]) == root.resolve()
    (root / "Overcooked2.exe").write_bytes(pe(0x8664))
    with pytest.raises(InstallError, match="game_architecture_unsupported|Custom Overcooked") as error:
        discovery.validate_game_directory(root)
    assert error.value.code == "game_architecture_unsupported"


def test_missing_framework_installs_both_and_repeated_install_is_idempotent(tmp_path, bundle):
    root = game(tmp_path / "game")
    other = {"BepInEx/plugins/OtherMod.dll": b"unrelated mod", "BepInEx/config/Other.cfg": b"preferences"}
    put(root, other)
    data_dir = tmp_path / "data"
    assert discovery.inspect_game(root)["framework"] == "missing"
    first = installer.install_game(root, str(bundle.path), data_dir, lambda: False, no_network)
    assert first["framework_installed"] is True
    assert discovery.inspect_game(root)["framework"] == "installed"
    assert discovery.inspect_game(root)["plugin"] == "installed"
    assert installer.recorded_version(root, data_dir) == "0.1.0"
    for name, contents in {**other, **bundle.files, **bundle.framework}.items():
        assert (root / name).read_bytes() == contents
    second = installer.install_game(root, str(bundle.path), data_dir, lambda: False, no_network)
    assert second["framework_installed"] is False
    assert second["changed_files"] == []


def test_existing_framework_and_other_mods_preserved_legacy_backed_up(tmp_path, bundle):
    root = game(tmp_path / "game")
    put(root, bundle.framework)
    put(root, {"BepInEx/config/BepInEx.cfg": b"custom settings", "BepInEx/plugins/OtherMod.dll": b"other", PLUGIN_FILES[0]: b"previous release", LEGACY_DLL: b"debug", LEGACY_PDB: b"symbols"})
    (bundle.path.parent / installer.FRAMEWORK_FILE).unlink()
    receipt = installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: False, no_network)
    assert receipt["framework_installed"] is False
    assert (root / "BepInEx/config/BepInEx.cfg").read_bytes() == b"custom settings"
    assert (root / "BepInEx/plugins/OtherMod.dll").read_bytes() == b"other"
    assert not (root / LEGACY_DLL).exists()
    assert not (root / LEGACY_PDB).exists()
    assert (Path(receipt["backup_dir"]) / LEGACY_DLL).read_bytes() == b"debug"
    assert (Path(receipt["backup_dir"]) / LEGACY_PDB).read_bytes() == b"symbols"
    assert (Path(receipt["backup_dir"]) / PLUGIN_FILES[0]).read_bytes() == b"previous release"
    for name, contents in bundle.framework.items():
        assert (root / name).read_bytes() == contents


def test_remote_manifest_pins_mod_download_and_framework_is_conditional(tmp_path, bundle):
    root = game(tmp_path / "game")
    calls = []

    def download(url, limit):
        calls.append(url)
        if url == installer.MANIFEST_URL:
            return bundle.path.read_bytes()
        if url == installer.FRAMEWORK_URL:
            return (bundle.path.parent / installer.FRAMEWORK_FILE).read_bytes()
        assert url == f"{installer.RELEASE_REPOSITORY}/releases/download/v0.1.0/{installer.PLUGIN_FILE}"
        return (bundle.path.parent / installer.PLUGIN_FILE).read_bytes()

    receipt = installer.install_game(root, "", tmp_path / "data", lambda: False, download)
    assert receipt["framework_installed"] is True
    assert calls.count(installer.FRAMEWORK_URL) == 1
    calls.clear()
    receipt = installer.install_game(root, "", tmp_path / "data", lambda: False, download)
    assert receipt["framework_installed"] is False
    assert installer.FRAMEWORK_URL not in calls


def test_framework_conflict_and_running_game_are_rejected_before_writes(tmp_path, bundle):
    root = game(tmp_path / "game")
    (root / "winhttp.dll").write_bytes(b"unknown loader")
    with pytest.raises(InstallError) as error:
        installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: False, no_network)
    assert error.value.code == "framework_conflict"
    assert (root / "winhttp.dll").read_bytes() == b"unknown loader"
    assert not (root / PLUGIN_FILES[0]).exists()
    (root / "winhttp.dll").unlink()
    checks = iter((False, True))
    with pytest.raises(InstallError) as error:
        installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: next(checks), no_network)
    assert error.value.code == "game_running"
    assert not (root / "BepInEx").exists()


def test_corrupt_archive_and_unexpected_zip_path_are_rejected(tmp_path, bundle):
    root = game(tmp_path / "game")
    package_path = bundle.path.parent / installer.PLUGIN_FILE
    package_path.write_bytes(b"corrupt")
    with pytest.raises(InstallError) as error:
        installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: False, no_network)
    assert error.value.code == "checksum_mismatch"
    malicious = archive({**bundle.files, "../outside.dll": b"unexpected"})
    package_path.write_bytes(malicious)
    bundle.manifest["plugin"].update(size=len(malicious), sha256=installer.sha256(malicious))
    bundle.path.write_text(json.dumps(bundle.manifest), encoding="utf-8")
    with pytest.raises(InstallError) as error:
        installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: False, no_network)
    assert error.value.code == "archive_unsafe"
    assert not (root / "BepInEx").exists()
    assert not (tmp_path / "outside.dll").exists()


def test_write_failure_rolls_back_updated_and_removed_files(tmp_path, bundle, monkeypatch):
    root = game(tmp_path / "game")
    put(root, bundle.framework)
    originals = {PLUGIN_FILES[0]: b"old mod", LEGACY_DLL: b"debug copy", LEGACY_PDB: b"debug symbols"}
    put(root, originals)
    replace = installer._replace_file

    def fail_receipt(path, data):
        if path.name == "install-state.json":
            raise OSError("fixture write failure")
        return replace(path, data)

    monkeypatch.setattr(installer, "_replace_file", fail_receipt)
    with pytest.raises(InstallError) as error:
        installer.install_game(root, str(bundle.path), tmp_path / "data", lambda: False, no_network)
    assert error.value.code == "installation_failed"
    for name, data in originals.items():
        assert (root / name).read_bytes() == data
    for name in PLUGIN_FILES[1:]:
        assert not (root / name).exists()


@pytest.mark.asyncio
async def test_client_action_wires_detection_and_installation(tmp_path, bundle, monkeypatch):
    root = game(tmp_path / "game")
    saved = {}

    class Config:
        async def set(self, name, value):
            saved[name] = value

    plugin = SimpleNamespace(config=Config(), _install_lock=asyncio.Lock(), _installation={},
                             ctx=SimpleNamespace(permissions=SimpleNamespace(get=lambda _: SimpleNamespace(status="granted"))),
                             logger=SimpleNamespace(warning=lambda _: None), data_path=lambda *parts: tmp_path.joinpath("data", *parts))
    plugin._install_permission = MethodType(NekoSousPlugin._install_permission, plugin)
    plugin._install_error = MethodType(NekoSousPlugin._install_error, plugin)
    plugin._snapshot = lambda: {"installation": dict(plugin._installation)}
    monkeypatch.setattr("plugin.plugins.neko_sous.game_running_sync", lambda: False)
    await NekoSousPlugin.detect_game_install(plugin, str(root))
    assert plugin._installation["framework"] == "missing"
    await NekoSousPlugin.install_game_plugin(plugin, str(root), str(bundle.path))
    assert plugin._installation["status"] == "success"
    assert plugin._installation["framework_installed"] is True
    assert saved["game_install"]["game_dir"] == str(root)
    await NekoSousPlugin.detect_game_install(plugin, str(root))
    assert plugin._installation["installed_version"] == "0.1.0"


def test_real_local_release_package(tmp_path):
    manifest_path = os.environ.get("NEKO_SOUS_INSTALL_TEST_MANIFEST")
    if not manifest_path:
        pytest.skip("Provide the locally built game release and official framework archive")
    root = game(tmp_path / "game")
    data = tmp_path / "data"
    first = installer.install_game(root, manifest_path, data, lambda: False, no_network)
    assert first["framework_installed"] is True
    assert discovery.inspect_game(root)["framework"] == "installed"
    assert discovery.inspect_game(root)["plugin"] == "installed"
    assert installer.recorded_version(root, data) == first["version"]
    second = installer.install_game(root, manifest_path, data, lambda: False, no_network)
    assert second["framework_installed"] is False
    assert second["changed_files"] == []
