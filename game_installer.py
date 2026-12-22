"""Versioned, verified and reversible installation of the matching game plugin."""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .game_directory import LEGACY_DLL, LEGACY_PDB, PLUGIN_FILES, InstallError, inspect_game, validate_game_directory

RELEASE_REPOSITORY = "https://github.com/UnityMer/neko-sous-release"
MANIFEST_URL = f"{RELEASE_REPOSITORY}/releases/latest/download/install-manifest.json"
FRAMEWORK_VERSION = "5.4.23.6"
FRAMEWORK_FILE = f"BepInEx_win_x86_{FRAMEWORK_VERSION}.zip"
FRAMEWORK_URL = f"https://github.com/BepInEx/BepInEx/releases/download/v{FRAMEWORK_VERSION}/{FRAMEWORK_FILE}"
FRAMEWORK_SHA256 = "a4024dafaca5d3784097e34b3c2921415030c0b461e52f30053ed8914be9622d"
PLUGIN_FILE = "NekoSous-win-x86.zip"
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_MANIFEST = 128 * 1024
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_format(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _release_manifest(data: bytes) -> dict:
    try:
        value = json.loads(data.decode("utf-8-sig"))
        plugin = value["plugin"]
        framework = value["framework"]
        version = value["version"]
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("version")
        if type(value["schema_version"]) is not int or value["schema_version"] != 1 or type(value["protocol_version"]) is not int or value["protocol_version"] != 1 or value["release_tag"] != f"v{version}":
            raise ValueError("protocol")
        if value["game"] != {"steam_app_id": 728880, "platform": "windows", "architecture": "x86"}:
            raise ValueError("game")
        if framework != {"version": FRAMEWORK_VERSION, "file": FRAMEWORK_FILE, "sha256": FRAMEWORK_SHA256, "url": FRAMEWORK_URL}:
            raise ValueError("framework")
        if plugin["file"] != PLUGIN_FILE or not _hash_format(plugin["sha256"]) or type(plugin["size"]) is not int or not 0 < plugin["size"] <= MAX_ARCHIVE:
            raise ValueError("plugin archive")
        if set(plugin["files"]) != set(PLUGIN_FILES) or not all(_hash_format(digest) for digest in plugin["files"].values()):
            raise ValueError("plugin files")
        return value
    except (KeyError, TypeError, ValueError, UnicodeError, AttributeError) as exc:
        raise InstallError("manifest_invalid", str(exc)) from exc


def _allowed_download(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in DOWNLOAD_HOSTS or parsed.username or parsed.password or parsed.port is not None:
        raise InstallError("download_unsafe", url)


class _ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _allowed_download(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_release(url: str, limit: int) -> bytes:
    _allowed_download(url)
    try:
        request = Request(url, headers={"User-Agent": "NekoSous-Installer"})
        with build_opener(_ReleaseRedirect()).open(request, timeout=25) as response:
            _allowed_download(response.geturl())
            data = response.read(limit + 1)
    except HTTPError as exc:
        raise InstallError("release_unavailable" if exc.code == 404 else "download_failed", str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise InstallError("download_failed", str(exc)) from exc
    if len(data) > limit:
        raise InstallError("download_too_large")
    return data


def _read_local(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError as exc:
        raise InstallError("package_missing", str(path)) from exc
    if len(data) > limit:
        raise InstallError("download_too_large", path.name)
    return data


def _read_archive(data: bytes, digest: str, allowed: set[str] | None) -> dict[str, bytes]:
    if sha256(data) != digest:
        raise InstallError("checksum_mismatch")
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_ARCHIVE:
                raise InstallError("download_too_large")
            for entry in archive.infolist():
                name = entry.filename
                path = PurePosixPath(name.rstrip("/"))
                if (not name or "\\" in name or ":" in name or path.is_absolute() or not path.parts
                        or any(part in ("", ".", "..") or part.endswith((".", " ")) for part in name.rstrip("/").split("/"))
                        or stat.S_ISLNK(entry.external_attr >> 16)):
                    raise InstallError("archive_unsafe", name)
                if entry.is_dir():
                    continue
                if name.casefold() in seen or len(seen) >= 128:
                    raise InstallError("archive_unsafe", name)
                seen.add(name.casefold())
                framework_file = name in {".doorstop_version", "doorstop_config.ini", "winhttp.dll", "changelog.txt"} or (
                    len(path.parts) == 3 and path.parts[:2] == ("BepInEx", "core")
                )
                if (allowed is not None and name not in allowed) or (allowed is None and not framework_file):
                    raise InstallError("archive_unsafe", name)
                files[name] = archive.read(entry)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise InstallError("archive_invalid", str(exc)) from exc
    if allowed is not None and set(files) != allowed:
        raise InstallError("archive_invalid", "Required plugin files missing")
    if allowed is None and not {"winhttp.dll", "doorstop_config.ini", "BepInEx/core/BepInEx.dll", "BepInEx/core/BepInEx.Preloader.dll"} <= files.keys():
        raise InstallError("archive_invalid", "Required framework files missing")
    return files


def _safe_target(root: Path, relative: str) -> Path:
    path = root
    for name in PurePosixPath(relative).parts:
        path = path / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if path.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise InstallError("target_unsafe", str(path))
    if not path.resolve().is_relative_to(root):
        raise InstallError("target_unsafe", str(path))
    return path


def _replace_file(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _apply_files(root: Path, files: dict[str, bytes], remove: list[str], data_dir: Path, receipt: dict) -> dict:
    """Prepare backups before any write. On error, undo only paths touched by this transaction."""
    targets = {name: _safe_target(root, name) for name in (*files.keys(), *remove)}
    originals: dict[str, bytes | None] = {}
    changes: dict[str, bytes | None] = {}
    for name, path in targets.items():
        if path.exists() and not path.is_file():
            raise InstallError("target_unsafe", str(path))
        old = _read_local(path, MAX_ARCHIVE) if path.is_file() else None
        new = files.get(name)
        if old != new:
            originals[name] = old
            changes[name] = new
    backup = data_dir / "backups" / uuid.uuid4().hex
    backup.mkdir(parents=True)
    for name, original in originals.items():
        if original is not None:
            destination = backup / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(original)
    receipt = {**receipt, "backup_dir": str(backup), "changed_files": list(changes)}
    touched: list[str] = []
    directories: list[Path] = []
    try:
        for name, data in changes.items():
            path = _safe_target(root, name)
            current = _read_local(path, MAX_ARCHIVE) if path.is_file() else None
            if current != originals[name]:
                raise InstallError("installation_changed", str(path))
            parent = path.parent
            missing = []
            while parent != root and not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for directory in reversed(missing):
                directory.mkdir()
                directories.append(directory)
            if data is None:
                path.unlink()
            else:
                _replace_file(path, data)
            touched.append(name)
        for name, data in files.items():
            if _safe_target(root, name).read_bytes() != data:
                raise InstallError("installation_verify_failed", name)
        _replace_file(data_dir / "install-state.json", json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8"))
    except Exception as exc:
        failed = []
        for name in reversed(touched):
            try:
                path = _safe_target(root, name)
                original = originals[name]
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    _replace_file(path, original)
            except (OSError, InstallError) as rollback:
                failed.append(str(rollback))
        for directory in reversed(directories):
            try:
                directory.rmdir()
            except OSError:
                pass
        if failed:
            raise InstallError("rollback_failed", f"{backup}: {', '.join(failed)}") from exc
        if isinstance(exc, InstallError):
            raise
        raise InstallError("installation_failed", str(exc)) from exc
    return receipt


def recorded_version(root: Path, data_dir: Path) -> str | None:
    receipt = data_dir / "install-state.json"
    if not receipt.is_file():
        return None
    try:
        record = json.loads(_read_local(receipt, MAX_MANIFEST).decode("utf-8-sig"))
        if record.get("game_dir") != str(root) or set(record["plugin_files"]) != set(PLUGIN_FILES):
            return None
        for name, digest in record["plugin_files"].items():
            if sha256(_read_local(_safe_target(root, name), MAX_ARCHIVE)) != digest:
                return None
        version = record.get("version")
        return version if isinstance(version, str) else None
    except (InstallError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def install_game(root: Path, manifest_path: str, data_dir: Path, game_running: Callable[[], bool],
                 downloader: Callable[[str, int], bytes] = download_release) -> dict:
    root = validate_game_directory(root)
    if game_running():
        raise InstallError("game_running")
    state = inspect_game(root)
    if state["framework"] not in ("installed", "missing"):
        raise InstallError("framework_conflict", state["framework"])
    if state["plugin"] == "conflict":
        raise InstallError("plugin_conflict", ", ".join(state["duplicates"]))
    local = Path(manifest_path) if manifest_path else None
    if local is not None and (not local.is_absolute() or local.suffix.lower() != ".json"):
        raise InstallError("manifest_invalid", str(local))
    manifest = _release_manifest(_read_local(local, MAX_MANIFEST) if local else downloader(MANIFEST_URL, MAX_MANIFEST))
    package_url = f"{RELEASE_REPOSITORY}/releases/download/{manifest['release_tag']}/{PLUGIN_FILE}"
    package = _read_local(local.parent / PLUGIN_FILE, MAX_ARCHIVE) if local else downloader(package_url, MAX_ARCHIVE)
    if len(package) != manifest["plugin"]["size"]:
        raise InstallError("checksum_mismatch", PLUGIN_FILE)
    files = _read_archive(package, manifest["plugin"]["sha256"], set(PLUGIN_FILES))
    for name, data in files.items():
        if sha256(data) != manifest["plugin"]["files"][name]:
            raise InstallError("checksum_mismatch", name)
    framework_needed = state["framework"] == "missing"
    if framework_needed:
        framework_path = local.parent / FRAMEWORK_FILE if local else None
        framework_archive = _read_local(framework_path, MAX_ARCHIVE) if framework_path and framework_path.is_file() else downloader(FRAMEWORK_URL, MAX_ARCHIVE)
        framework_files = _read_archive(framework_archive, FRAMEWORK_SHA256, None)
        # changelog.txt is documentation and may belong to a different game component.
        framework_files.pop("changelog.txt", None)
        for name in framework_files:
            if _safe_target(root, name).exists():
                raise InstallError("framework_conflict", name)
        files = {**framework_files, **files}
    if game_running():
        raise InstallError("game_running")
    if inspect_game(root) != state:
        raise InstallError("installation_changed")
    remove = [name for name in (LEGACY_DLL, LEGACY_PDB) if state["legacy"] and (root / name).is_file()]
    return _apply_files(root, files, remove, data_dir, {"game_dir": str(root), "version": manifest["version"],
        "protocol_version": 1, "framework_installed": framework_needed, "package_sha256": manifest["plugin"]["sha256"],
        "plugin_files": manifest["plugin"]["files"]})
