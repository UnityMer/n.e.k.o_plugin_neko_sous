"""Validate game-authoritative local companion player status."""
from __future__ import annotations

import base64
import binascii
import struct
import unicodedata
from urllib.parse import urlsplit

PLAYMATE_SKILLS = ("auto_cook", "prepare_ingredients", "serve_orders", "fill_in")
PLAYMATE_TASKS = ("fulfill_order", *PLAYMATE_SKILLS)
PLAYMATE_ACTIONS = ("join", "leave", *PLAYMATE_TASKS, "stop")
DEFAULT_PROFILE = {"name": "N.E.K.O.", "avatar": "", "profile_url": ""}
AVATAR_PREFIX = "data:image/png;base64,"
MAX_AVATAR_LENGTH = 52000


def normalize_profile(name: object, avatar: object, profile_url: object) -> dict[str, str]:
    if not isinstance(name, str) or not isinstance(avatar, str) or not isinstance(profile_url, str):
        raise ValueError("Profile fields must be strings")
    if any(unicodedata.category(char) == "Cc" for char in name) or not name.strip():
        raise ValueError("Nickname is empty or contains control characters")
    name = name.strip()
    if len(name.encode("utf-16-le")) > 96:
        raise ValueError("Nickname is too long")
    profile_url = profile_url.strip()
    if profile_url:
        if len(profile_url.encode("utf-16-le")) > 1024 or any(char.isspace() or unicodedata.category(char) == "Cc" for char in profile_url):
            raise ValueError("Invalid profile link")
        parsed = urlsplit(profile_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("Profile link must be an HTTP or HTTPS URL")
        # Accessing port checks that a supplied port is valid.
        _ = parsed.port
    if avatar:
        if len(avatar) > MAX_AVATAR_LENGTH or not avatar.startswith(AVATAR_PREFIX):
            raise ValueError("Avatar must be a small PNG image")
        encoded = avatar[len(AVATAR_PREFIX):]
        try:
            image = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Avatar is not valid base64") from exc
        if (base64.b64encode(image).decode("ascii") != encoded or len(image) < 33
                or image[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
            raise ValueError("Avatar is not a PNG image")
        width, height = struct.unpack(">II", image[16:24])
        if not 0 < width <= 128 or not 0 < height <= 128:
            raise ValueError("Avatar dimensions exceed 128 pixels")
    return {"name": name, "avatar": avatar, "profile_url": profile_url}


def _optional_text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _position(value: object) -> bool:
    return value is None or (isinstance(value, list) and len(value) == 3
                             and all(type(axis) in (int, float) and -1e6 <= axis <= 1e6 for axis in value))


def valid_playmate_status(payload: dict) -> bool:
    if (payload.get("state") not in ("idle", "joining", "joined", "failed")
            or type(payload.get("slot")) is not int or payload["slot"] != 2
            or any(type(payload.get(key)) is not bool for key in ("input_ready", "holding_item"))
            or type(payload.get("preparation_ready", False)) is not bool
            or type(payload.get("skill_ready", False)) is not bool
            or (payload.get("selected_skill") is not None and payload.get("selected_skill") not in PLAYMATE_SKILLS)
            or not _optional_text(payload.get("skill_request_id"))
            or not _optional_text(payload.get("round_id")) or not _optional_text(payload.get("reason"))
            or not _position(payload.get("position"))):
        return False
    if payload["input_ready"] and (payload["state"] != "joined" or not payload.get("round_id")):
        return False
    profile = payload.get("profile")
    if profile is not None and (not isinstance(profile, dict)
                                or any(not _optional_text(profile.get(key)) for key in ("name", "avatar", "profile_url"))):
        return False
    task = payload.get("preparation")
    if task is None:
        return True
    if not isinstance(task, dict) or task.get("state") not in ("running", "completed", "blocked", "cancelled"):
        return False
    if any(not isinstance(task.get(key), str) or not task[key] for key in ("request_id", "round_id", "task")):
        return False
    if any(not _optional_text(task.get(key)) for key in ("reason", "phase", "assignment", "partner_ingredient", "partner_action")):
        return False
    if any(task.get(key) is not None and type(task[key]) is not int for key in ("order_id", "partner_target_id")):
        return False
    if any(key in task and (type(task[key]) is not int or task[key] < 0) for key in ("washed_plates", "plate_scoops")):
        return False
    return _position(task.get("partner_position"))
