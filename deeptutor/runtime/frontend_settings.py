"""Read public frontend build settings using only the Python standard library."""
from __future__ import annotations

import json
import os
from pathlib import Path


def source_frontend_settings(
    home: Path, *, process_env: dict[str, str] | None = None
) -> tuple[str, bool]:
    """Read public settings without creating or migrating user configuration.

    Environment values override settings files. ``data/user/settings`` takes
    precedence over the legacy ``data/settings`` location. Invalid values fail
    closed instead of silently producing a frontend with the wrong API or auth.
    """
    env = os.environ if process_env is None else process_env

    def first_existing(name: str) -> dict[str, object]:
        candidates = [
            home / "data" / "user" / "settings" / f"{name}.json",
            home / "data" / "settings" / f"{name}.json",
        ]
        for candidate in candidates:
            if not candidate.is_file():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError) as exc:
                raise RuntimeError(f"前端公开设置无法读取: {candidate}: {exc}") from exc
            if not isinstance(payload, dict):
                raise RuntimeError(f"前端公开设置无法读取: {candidate}: 顶层必须是 JSON 对象")
            return payload
        return {}

    def text(value: object) -> str:
        return value.strip() if isinstance(value, str) else ""

    system = first_existing("system")
    api_base = (
        env.get("NEXT_PUBLIC_API_BASE_EXTERNAL", "").strip()
        or env.get("NEXT_PUBLIC_API_BASE", "").strip()
        or text(system.get("next_public_api_base_external"))
        or text(system.get("public_api_base"))
        or text(system.get("next_public_api_base"))
        or "http://127.0.0.1:8200"
    )
    return api_base, source_auth_enabled(home, process_env=env)


def source_auth_enabled(
    home: Path, *, process_env: dict[str, str] | None = None
) -> bool:
    """Read the effective auth switch from an explicit environment or settings."""
    env = os.environ if process_env is None else process_env
    for key in ("AUTH_ENABLED", "NEXT_PUBLIC_AUTH_ENABLED"):
        raw = env.get(key, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
        if raw in {"0", "false", "no", "off"}:
            return False
        if raw:
            raise RuntimeError(f"认证开关环境变量 {key} 不是有效布尔值")
    candidates = [
        home / "data" / "user" / "settings" / "auth.json",
        home / "data" / "settings" / "auth.json",
    ]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise TypeError("顶层必须是 JSON 对象")
            enabled = payload.get("enabled", False)
            if isinstance(enabled, bool):
                return enabled
            if isinstance(enabled, str) and enabled.strip().lower() in {
                "1", "true", "yes", "on"
            }:
                return True
            if isinstance(enabled, str) and enabled.strip().lower() in {
                "0", "false", "no", "off"
            }:
                return False
            raise TypeError("enabled 不是有效布尔值")
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(f"认证设置无法读取: {candidate}: {exc}") from exc
    return False
