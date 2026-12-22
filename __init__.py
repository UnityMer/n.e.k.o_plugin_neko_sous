import asyncio
import time

from plugin.sdk.plugin import (
    NekoPluginBase,
    Ok,
    SystemPermissionDeniedError,
    lifecycle,
    neko_plugin,
    plugin_entry,
    tr,
    ui,
)

from .announcer import Announcer
from .client import NekoSousClient
from .companion import FREQUENCIES, Companion
from .event_categories import CATEGORIES, category
from .game_directory import InstallError, discover_game_directory, inspect_game, validate_game_directory
from .game_installer import download_release, install_game, recorded_version
from .playmate import DEFAULT_PROFILE, PLAYMATE_ACTIONS, normalize_profile
from .process import game_running_sync


@neko_plugin
class NekoSousPlugin(NekoPluginBase):
    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self._announcer = Announcer(self.i18n, self.push_message, self.logger)
        self._companion = Companion()
        self._client = NekoSousClient(self.logger, on_event=self._submit_announcement,
                                      on_state=self._companion.observe, on_reset=self._companion.reset)
        self._options: dict = {}
        self._settings_lock = asyncio.Lock()
        self._settings_pending = False
        self._companion_task: asyncio.Task[None] | None = None
        self._companion_skip: str | None = None
        self._install_lock = asyncio.Lock()
        self._installation: dict = {"status": "unchecked", "game_dir": "", "manifest_path": "",
                                   "framework": "unknown", "plugin": "unknown"}

    @lifecycle(id="startup")
    async def startup(self, **_):
        options = await self.config.get("broadcast", {})
        if isinstance(options, dict):
            self._options = dict(options)
            self._client.configure_events({key: options.get(f"{key}_enabled", True) is True for key in CATEGORIES})
            self._client.events_enabled = options.get("events_enabled", options.get("enabled", True)) is True
            self._companion.enabled = options.get("chatter_enabled", True) is True
            frequency = options.get("frequency", "balanced")
            self._companion.frequency = frequency if isinstance(frequency, str) and frequency in FREQUENCIES else "balanced"
            locale = options.get("locale", "zh-CN")
            self._announcer.locale = "en" if locale == "en" else "zh-CN"
        profile = await self.config.get("playmate_profile", DEFAULT_PROFILE)
        if isinstance(profile, dict):
            try:
                self._client.playmate_profile = normalize_profile(profile.get("name", DEFAULT_PROFILE["name"]),
                    profile.get("avatar", ""), profile.get("profile_url", ""))
            except ValueError:
                self.logger.warning("[NekoSous] 已保存的副厨资料无效，请重新编辑保存")
        install_settings = await self.config.get("game_install", {})
        if isinstance(install_settings, dict):
            for key in ("game_dir", "manifest_path"):
                value = install_settings.get(key, "")
                if isinstance(value, str):
                    self._installation[key] = value
        # No connection exists until the user clicks Connect.
        return Ok({"status": "ready"})

    async def _submit_announcement(self, event: dict) -> bool:
        if not self._client.events_subscribed:
            return False
        kind = category(event)
        if kind and not self._client.event_options[kind]:
            return False
        chatter = event["event"] == "companion_chat"
        if chatter:
            current = self._companion.candidate()
            if self._settings_pending or current is None or current["round_id"] != event["round_id"]:
                return False
            event = current
        try:
            accepted = await asyncio.to_thread(self._announcer.announce, event)
        except Exception:
            if chatter:
                self._companion.defer()
            raise
        if accepted and chatter:
            self._companion.spoke(event)
            self._companion_skip = None
            self.logger.info("[NekoSous] 已提交本局主动搭话")
        elif accepted:
            self._companion.event_spoke()
        return accepted

    def _snapshot(self) -> dict:
        return {**self._client.snapshot(), "settings_pending": self._settings_pending, "installation": dict(self._installation),
                "companion": {**self._companion.status(), "last_skip": self._companion_skip,
                              "task_running": self._companion_task is not None and not self._companion_task.done()},
                "settings": {"events_enabled": self._client.events_enabled,
                             "chatter_enabled": self._companion.enabled, "frequency": self._companion.frequency,
                             **{f"{key}_enabled": value for key, value in self._client.event_options.items()}}}

    async def _companion_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            if not (self._client.state == "connected" and self._client.events_subscribed
                    and self._client.state_supported) or self._settings_pending:
                continue
            candidate = self._companion.candidate()
            if candidate is None or not self._client.can_offer_chatter:
                continue
            session_id = self._client.session_id
            try:
                low = FREQUENCIES[self._companion.frequency][0]
                recent = await self.bus.conversations.get(max_count=1, since_ts=time.time() - low, timeout=2)
                event = self._companion.candidate()
                if (self._client.session_id != session_id or self._settings_pending or event is None
                        or event["round_id"] != candidate["round_id"] or not self._client.can_offer_chatter):
                    continue
                if not hasattr(recent, "items"):
                    raise RuntimeError("近期对话状态不可用")
                if recent.items:
                    self._companion_skip = "recent_conversation"
                    self._companion.defer()
                    continue
                self._client.offer_chatter(event)
            except Exception as exc:
                if self._client.session_id != session_id:
                    continue
                self._companion_skip = f"{type(exc).__name__}: {exc}"
                self.logger.debug(f"[NekoSous] 本次主动搭话已跳过：{type(exc).__name__}: {exc}")
                self._companion.defer()

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._companion_task and not self._companion_task.done():
            self._companion_task.cancel()
            await asyncio.gather(self._companion_task, return_exceptions=True)
        await self._client.stop()
        return Ok({"status": "stopped"})

    @ui.context(id="dashboard")
    async def dashboard(self):
        await self._client.refresh_game()
        return self._snapshot()

    def _install_permission(self, permission_id: str) -> None:
        if self.ctx.permissions.get(permission_id).status == "denied":
            raise InstallError("installer_permission_denied", permission_id)

    def _install_error(self, error: Exception) -> None:
        code = error.code if isinstance(error, InstallError) else "installer_permission_denied" if isinstance(error, SystemPermissionDeniedError) else "installation_failed"
        self._installation.update(status="error", error=code, detail=str(error))
        self.logger.warning(f"[NekoSous] 游戏插件安装操作失败：{code}: {error}")

    @ui.action(label=tr("installer.detect", default="Detect game directory"))
    @plugin_entry(id="detect_game_install", name=tr("installer.detect", default="Detect game directory"),
                  description=tr("installer.detectEntry", default="Detect the game directory, BepInEx and NekoSous installation."),
                  permissions=["system.fs:read"],
                  input_schema={"type": "object", "properties": {"game_dir": {"type": "string"}}})
    async def detect_game_install(self, game_dir: str = "", **_):
        async with self._install_lock:
            self._installation.update(status="checking", error=None, detail=None)
            try:
                self._install_permission("system.fs:read")
                path = await asyncio.to_thread(validate_game_directory, game_dir.strip()) if game_dir.strip() else await asyncio.to_thread(discover_game_directory)
                status = await asyncio.to_thread(inspect_game, path)
                await self.config.set("game_install", {"game_dir": str(path), "manifest_path": self._installation.get("manifest_path", "")})
                version = await asyncio.to_thread(recorded_version, path, self.data_path("installer"))
                self._installation.update(status, status="ready", installed_version=version)
            except Exception as exc:
                self._installation.update(game_dir=game_dir.strip(), framework="unknown", plugin="unknown", framework_version=None, installed_version=None)
                self._install_error(exc)
            finally:
                if self._installation["status"] == "checking":
                    self._installation.update(status="unchecked", framework="unknown", plugin="unknown")
            return Ok(self._snapshot())

    @ui.action(label=tr("installer.install", default="Install game plugin"), tone="primary")
    @plugin_entry(id="install_game_plugin", name=tr("installer.install", default="Install game plugin"),
                  description=tr("installer.installEntry", default="Install or update the game plugin and install BepInEx only if missing."),
                  permissions=["system.fs:read", "system.fs:write", "system.network:connect"],
                  input_schema={"type": "object", "properties": {"game_dir": {"type": "string"}, "manifest_path": {"type": "string"}}})
    async def install_game_plugin(self, game_dir: str = "", manifest_path: str = "", **_):
        async with self._install_lock:
            self._installation.update(status="installing", error=None, detail=None)
            try:
                self._install_permission("system.fs:read")
                self._install_permission("system.fs:write")
                path = await asyncio.to_thread(validate_game_directory, game_dir.strip()) if game_dir.strip() else await asyncio.to_thread(discover_game_directory)
                source = manifest_path.strip()
                status = await asyncio.to_thread(inspect_game, path)
                self._installation.update(status, manifest_path=source)
                await self.config.set("game_install", {"game_dir": str(path), "manifest_path": source})

                def authorized_download(url: str, limit: int) -> bytes:
                    self._install_permission("system.network:connect")
                    return download_release(url, limit)

                worker = asyncio.create_task(asyncio.to_thread(install_game, path, source, self.data_path("installer"), game_running_sync, authorized_download))
                # A cancelled UI/SDK request must not leave a filesystem transaction running concurrently with a retry.
                try:
                    receipt = await asyncio.shield(worker)
                except asyncio.CancelledError:
                    await asyncio.gather(worker, return_exceptions=True)
                    raise
                status = await asyncio.to_thread(inspect_game, path)
                self._installation.update(status, status="success", installed_version=receipt["version"],
                    framework_installed=receipt["framework_installed"], backup_dir=receipt["backup_dir"])
            except Exception as exc:
                self._install_error(exc)
            finally:
                if self._installation["status"] == "installing":
                    self._installation.update(status="unchecked", framework="unknown", plugin="unknown", installed_version=None)
            return Ok(self._snapshot())

    @ui.action(label=tr("actions.settings", default="Companion settings"))
    @plugin_entry(id="update_settings", name=tr("actions.settings", default="Companion settings"),
                  description=tr("entries.settings", default="Save event subscription and companion preferences."),
                  input_schema={"type": "object", "properties": {
                      "events_enabled": {"type": "boolean"}, "chatter_enabled": {"type": "boolean"},
                      "delivery_enabled": {"type": "boolean"}, "expiry_enabled": {"type": "boolean"},
                      "failure_enabled": {"type": "boolean"}, "combo_enabled": {"type": "boolean"},
                      "fire_enabled": {"type": "boolean"}, "ready_enabled": {"type": "boolean"},
                      "overcooking_enabled": {"type": "boolean"},
                      "mixing_ready_enabled": {"type": "boolean"}, "mixing_warning_enabled": {"type": "boolean"},
                      "mixing_ruined_enabled": {"type": "boolean"},
                      "plates_enabled": {"type": "boolean"}, "burned_enabled": {"type": "boolean"},
                      "frequency": {"type": "string", "enum": ["quiet", "balanced", "lively"]}}})
    async def update_settings(self, events_enabled: bool | None = None, chatter_enabled: bool | None = None,
                              frequency: str | None = None, delivery_enabled: bool | None = None,
                              expiry_enabled: bool | None = None, failure_enabled: bool | None = None,
                              combo_enabled: bool | None = None, fire_enabled: bool | None = None,
                              ready_enabled: bool | None = None, overcooking_enabled: bool | None = None,
                              mixing_ready_enabled: bool | None = None, mixing_warning_enabled: bool | None = None,
                              mixing_ruined_enabled: bool | None = None, plates_enabled: bool | None = None,
                              burned_enabled: bool | None = None, **_):
        choices = dict(delivery=delivery_enabled, expiry=expiry_enabled, failure=failure_enabled, combo=combo_enabled,
                       fire=fire_enabled, ready=ready_enabled, overcooking=overcooking_enabled,
                       mixing_ready=mixing_ready_enabled, mixing_warning=mixing_warning_enabled,
                       mixing_ruined=mixing_ruined_enabled, plates=plates_enabled, burned=burned_enabled)
        async with self._settings_lock:
            if any(value is not None and type(value) is not bool for value in choices.values()):
                self._client.report_error("invalid_settings", "事件设置参数无效")
                return Ok(self._snapshot())
            if ((events_enabled is not None and type(events_enabled) is not bool)
                    or (chatter_enabled is not None and type(chatter_enabled) is not bool)
                    or (frequency is not None and (not isinstance(frequency, str) or frequency not in FREQUENCIES))):
                self._client.report_error("invalid_settings", "陪伴设置参数无效")
                return Ok(self._snapshot())
            previous = self._client.events_enabled
            desired = previous if events_enabled is None else events_enabled
            self._settings_pending = True
            try:
                if desired != previous:
                    await self._client.set_subscription(desired)
                event_options: dict[str, bool] = {
                    key: self._client.event_options[key] if value is None else value
                    for key, value in choices.items()
                }
                options = {**self._options, "events_enabled": desired,
                           "chatter_enabled": self._companion.enabled if chatter_enabled is None else chatter_enabled,
                           "frequency": frequency or self._companion.frequency,
                           **{f"{key}_enabled": value for key, value in event_options.items()}}
                await self.config.set("broadcast", options)
                self._client.configure_events(event_options)
                self._options = options
                self._companion.enabled = options["chatter_enabled"]
                self._companion.frequency = options["frequency"]
                self._companion.defer()
                self._client.last_error = None
            except Exception as exc:
                if self._client.events_enabled != previous:
                    try:
                        await self._client.set_subscription(previous)
                    except Exception as rollback:
                        self.logger.warning(f"[NekoSous] 恢复事件订阅失败：{rollback}")
                        await self._client.close_connection()
                    self._client.events_enabled = previous
                self._client.report_error(getattr(exc, "code", "settings_failed"), f"保存陪伴设置失败：{exc}")
            finally:
                self._settings_pending = False
            return Ok(self._snapshot())

    @ui.action(label=tr("actions.connect", default="Connect"), tone="primary")
    @plugin_entry(id="connect", name=tr("actions.connect", default="Connect"),
                  description=tr("entries.connect", default="Check the game and connect to NekoWsServer."))
    async def connect_server(self, **_):
        result = await self._client.start()
        # startup 在临时事件循环中执行；长期任务要随手动连接进入命令循环。
        if self._client.desired and (self._companion_task is None or self._companion_task.done()):
            self._companion_task = asyncio.create_task(self._companion_loop())
        return Ok(result)

    @ui.action(label=tr("actions.disconnect", default="Disconnect"))
    @plugin_entry(id="disconnect", name=tr("actions.disconnect", default="Disconnect"),
                  description=tr("entries.disconnect", default="Disconnect and stop automatic reconnection."))
    async def disconnect_server(self, **_):
        return Ok(await self._client.stop())

    @ui.action(label=tr("actions.setMode", default="Switch mode"), tone="primary")
    @plugin_entry(
        id="set_mode", name=tr("actions.setMode", default="Switch mode"),
        description=tr("entries.setMode", default="Request and confirm a game mode change."),
        input_schema={"type": "object", "properties": {"mode": {"type": "string", "enum": ["companion", "playmate"]}},
                      "required": ["mode"]},
    )
    async def set_mode(self, mode: str, **_):
        return Ok(await self._client.set_mode(mode))

    @ui.action(label=tr("actions.playmate", default="Local playmate"), tone="primary")
    @plugin_entry(
        id="playmate_action", name=tr("actions.playmate", default="Local playmate"),
        description=tr("entries.playmate", default="Join or leave P2 and start or stop a local playmate task."),
        input_schema={"type": "object", "properties": {"action": {"type": "string", "enum": list(PLAYMATE_ACTIONS)}},
                      "required": ["action"]},
    )
    async def playmate_action(self, action: str, **_):
        return Ok(await self._client.playmate_action(action))

    @ui.action(label=tr("actions.saveProfile", default="Save playmate profile"))
    @plugin_entry(
        id="save_playmate_profile", name=tr("actions.saveProfile", default="Save playmate profile"),
        description=tr("entries.saveProfile", default="Save the local P2 name, PNG avatar and profile link."),
        input_schema={"type": "object", "properties": {"name": {"type": "string"}, "avatar": {"type": "string"},
            "profile_url": {"type": "string"}}, "required": ["name", "avatar", "profile_url"]},
    )
    async def save_playmate_profile(self, name: str, avatar: str, profile_url: str, **_):
        async with self._settings_lock:
            try:
                profile = normalize_profile(name, avatar, profile_url)
            except (ValueError, UnicodeError):
                self._client.report_error("invalid_playmate_profile", "请输入有效昵称、PNG 头像和 HTTP(S) 资料链接")
                return Ok(self._snapshot())
            try:
                await self.config.set("playmate_profile", profile)
                self._client.playmate_profile = profile
                self._client.last_error = None
            except Exception as exc:
                self._client.report_error("playmate_profile_save_failed", f"保存副厨资料失败：{type(exc).__name__}")
            return Ok(self._snapshot())
