"""Discover and inspect a Windows Overcooked! 2 installation without writing to it."""
from __future__ import annotations

import ctypes
import os
import re
import stat
import struct
import sys
from configparser import ConfigParser
from configparser import Error as ConfigError
from ctypes import wintypes
from pathlib import Path

APP_ID = 728880
GAME_FOLDER = "Overcooked! 2"
PLUGIN_FILES = (
    "BepInEx/plugins/NekoSous.dll",
    "BepInEx/plugins/NekoSous.Dependencies/websocket-sharp.dll",
    "BepInEx/plugins/NekoSous.Dependencies/websocket-sharp.LICENSE.txt",
)
LEGACY_DLL = "BepInEx/scripts/NekoSous.dll"
LEGACY_PDB = "BepInEx/scripts/NekoSous.pdb"


class InstallError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


def pe_machine(path: Path) -> int | None:
    """Read the actual executable architecture, regardless of the host OS architecture."""
    try:
        with path.open("rb") as stream:
            header = stream.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return None
            offset = struct.unpack_from("<I", header, 60)[0]
            if offset > 1024 * 1024:
                return None
            stream.seek(offset)
            pe = stream.read(6)
            return struct.unpack_from("<H", pe, 4)[0] if len(pe) == 6 and pe[:4] == b"PE\0\0" else None
    except OSError:
        return None


def validate_game_directory(value: str | Path) -> Path:
    if not str(value).strip():
        raise InstallError("game_directory_missing")
    try:
        root = Path(value)
        if not root.is_absolute():
            raise InstallError("game_directory_invalid", str(root))
        root = root.resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise InstallError("game_directory_invalid", str(value)) from exc
    if not root.is_dir() or not (root / "Overcooked2.exe").is_file() or not (
        root / "Overcooked2_Data/Managed/Assembly-CSharp.dll"
    ).is_file():
        raise InstallError("game_directory_invalid", str(root))
    if pe_machine(root / "Overcooked2.exe") != 0x014C:
        raise InstallError("game_architecture_unsupported", str(root))
    return root


def _vdf_value(value: str) -> str:
    return value.replace("\\\\", "\\").replace('\\"', '"')


def steam_libraries(steam: Path) -> list[Path]:
    result = [steam]
    library_file = steam / "steamapps/libraryfolders.vdf"
    try:
        content = library_file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return result
    # Steam has used numeric string entries and, more recently, nested path entries.
    for match in re.finditer(r'"(?:path|\d+)"\s*"((?:\\.|[^"\\])*)"', content, re.IGNORECASE):
        path = Path(_vdf_value(match.group(1)))
        if path.is_absolute() and path not in result:
            result.append(path)
    return result


def windows_steam_roots() -> list[Path]:
    if sys.platform != "win32":
        return []
    import winreg

    roots: list[Path] = []
    keys = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key, name in keys:
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _ = winreg.QueryValueEx(handle, name)
            if isinstance(value, str) and Path(value).is_absolute():
                roots.append(Path(value))
        except OSError:
            continue
    return roots + [Path("C:/Program Files (x86)/Steam"), Path("C:/Program Files/Steam")]


def discover_game_directory(steam_roots: list[Path] | None = None) -> Path:
    for steam in windows_steam_roots() if steam_roots is None else steam_roots:
        for library in steam_libraries(steam):
            install_name = GAME_FOLDER
            manifest = library / f"steamapps/appmanifest_{APP_ID}.acf"
            try:
                text = manifest.read_text(encoding="utf-8-sig")
                match = re.search(r'"installdir"\s*"((?:\\.|[^"\\])*)"', text, re.IGNORECASE)
                if match:
                    name = _vdf_value(match.group(1))
                    if name and name not in (".", "..") and not any(char in name for char in "/\\:"):
                        install_name = name
            except (OSError, UnicodeError):
                pass
            try:
                return validate_game_directory(library / "steamapps/common" / install_name)
            except InstallError:
                continue
    raise InstallError("game_directory_missing")


def file_version(path: Path) -> str | None:
    if sys.platform != "win32":
        return None
    version = ctypes.WinDLL("version.dll", use_last_error=True, winmode=0x00000800)
    size = version.GetFileVersionInfoSizeW
    size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    size.restype = wintypes.DWORD
    get = version.GetFileVersionInfoW
    get.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    get.restype = wintypes.BOOL
    query = version.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    query.restype = wintypes.BOOL
    length = size(str(path), None)
    if not length or length > 1024 * 1024:
        return None
    data = ctypes.create_string_buffer(length)
    pointer, count = ctypes.c_void_p(), wintypes.UINT()
    if not get(str(path), 0, length, data) or not query(data, "\\", ctypes.byref(pointer), ctypes.byref(count)) or count.value < 16:
        return None
    signature, _, high, low = struct.unpack_from("<4I", ctypes.string_at(pointer, 16))
    if signature != 0xFEEF04BD:
        return None
    return f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"


def inspect_framework(root: Path) -> tuple[str, str | None]:
    core = root / "BepInEx/core/BepInEx.dll"
    preloader = root / "BepInEx/core/BepInEx.Preloader.dll"
    config = root / "doorstop_config.ini"
    proxies = [path for name in ("winhttp.dll", "version.dll") if (path := root / name).exists()]
    core_dir = core.parent
    if not (core_dir.is_dir() and any(core_dir.iterdir())) and not config.exists() and not (root / ".doorstop_version").exists():
        return ("conflict" if proxies else "missing"), None
    if not core.is_file() or not preloader.is_file() or not config.is_file() or not proxies:
        return "incomplete", None
    version = file_version(core)
    if not version or not version.startswith("5.4."):
        return "incompatible", version
    ini = ConfigParser(interpolation=None)
    try:
        ini.read(config, encoding="utf-8-sig")
        section = next((ini[name] for name in ini.sections() if "enabled" in ini[name]), None)
        if section is None:
            return "incomplete", version
        target = section.get("target_assembly", section.get("targetassembly", "")).replace("\\", "/").casefold()
        if target != "bepinex/core/bepinex.preloader.dll":
            return "conflict", version
        if not section.getboolean("enabled", fallback=False):
            return "disabled", version
    except (OSError, ValueError, UnicodeError, ConfigError):
        return "incomplete", version
    if not any(pe_machine(proxy) == 0x014C for proxy in proxies):
        return "incompatible", version
    return "installed", version


def inspect_game(root: Path) -> dict:
    framework, version = inspect_framework(root)
    installed = [(root / item).is_file() for item in PLUGIN_FILES]
    legacy = (root / LEGACY_DLL).is_file()
    plugins = root / "BepInEx/plugins"
    duplicates = []
    if plugins.is_dir():
        def reparse(path: Path) -> bool:
            return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

        if reparse(plugins):
            duplicates.append("BepInEx/plugins (redirected)")
        else:
            for directory, subdirs, filenames in os.walk(plugins, followlinks=False):
                subdirs[:] = [name for name in subdirs if not reparse(Path(directory) / name)]
                for name in filenames:
                    if name.casefold() == "nekosous.dll":
                        relative = (Path(directory) / name).relative_to(root).as_posix()
                        if relative.casefold() != PLUGIN_FILES[0].casefold():
                            duplicates.append(relative)
    if duplicates:
        plugin = "conflict"
    elif legacy:
        plugin = "debug"
    elif all(installed):
        plugin = "installed"
    elif any(installed):
        plugin = "incomplete"
    else:
        plugin = "missing"
    return {"game_dir": str(root), "framework": framework, "framework_version": version,
            "plugin": plugin, "legacy": legacy, "duplicates": duplicates}
