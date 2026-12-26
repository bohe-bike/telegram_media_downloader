"""Peach 媒体库整理与维护配置（纯标准库）。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_MOUNTS: Dict[str, str] = {
    "/media/PeachVault": "/data/PeachVault",
    "/media/other": "/data/other",
    "/media/link/teacher": "/data/link/teacher",
}


@dataclass
class PeachConfig:
    enable: bool = False
    library_root: str = ""
    external_sources_dir: str = ""
    external_sources: List[str] = field(default_factory=list)
    rollback_roots: List[str] = field(default_factory=list)
    data_dir: str = "log/peach"
    peach_config_path: str = "/peach/config.toml"
    peach_db_path: str = "/peach/database/ledger.db"
    peach_url: str = ""
    peach_token_file: str = ""
    mounts: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MOUNTS))
    legacy_sources_dir: str = ""
    legacy_target_dir: str = ""
    auto_organize_minutes: int = 0
    auto_clean_tags_minutes: int = 0
    auto_dislike_seconds: int = 60
    maintenance_hours: int = 24


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
    return default


def _as_int(value: Any, default: int, *, min_value: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(min_value, parsed)


def _as_str(value: Any, default: str) -> str:
    if value is None:
        return default
    return str(value).strip()


def _as_str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def _as_mounts(value: Any) -> Dict[str, str]:
    if not isinstance(value, dict):
        return dict(DEFAULT_MOUNTS)
    mounts: Dict[str, str] = {}
    for key, val in value.items():
        k = str(key).strip()
        v = str(val).strip()
        if k and v:
            mounts[k] = v
    return mounts


def assign_peach_config(
    config: PeachConfig,
    raw: Dict[str, Any] | None,
    *,
    apply_env: bool = False,
) -> PeachConfig:
    """从配置字典（及可选环境变量）填充 PeachConfig。"""
    data = raw if isinstance(raw, dict) else {}

    if "enable" in data:
        config.enable = _as_bool(data.get("enable"), config.enable)
    if "library_root" in data:
        config.library_root = _as_str(data.get("library_root"), config.library_root)
    if "external_sources_dir" in data:
        config.external_sources_dir = _as_str(
            data.get("external_sources_dir"), config.external_sources_dir
        )
    if "external_sources" in data:
        config.external_sources = _as_str_list(data.get("external_sources"))
    if "rollback_roots" in data:
        config.rollback_roots = _as_str_list(data.get("rollback_roots"))
    if "data_dir" in data:
        data_dir = _as_str(data.get("data_dir"), config.data_dir)
        config.data_dir = data_dir or "log/peach"
    if "peach_config_path" in data:
        config.peach_config_path = _as_str(
            data.get("peach_config_path"), config.peach_config_path
        )
    if "peach_db_path" in data:
        config.peach_db_path = _as_str(data.get("peach_db_path"), config.peach_db_path)
    if "peach_url" in data:
        config.peach_url = _as_str(data.get("peach_url"), config.peach_url).rstrip("/")
    if "peach_token_file" in data:
        config.peach_token_file = _as_str(
            data.get("peach_token_file"), config.peach_token_file
        )
    if "mounts" in data and data.get("mounts") is not None:
        config.mounts = _as_mounts(data.get("mounts"))
    if "legacy_sources_dir" in data:
        config.legacy_sources_dir = _as_str(
            data.get("legacy_sources_dir"), config.legacy_sources_dir
        )
    if "legacy_target_dir" in data:
        config.legacy_target_dir = _as_str(
            data.get("legacy_target_dir"), config.legacy_target_dir
        )
    if "auto_organize_minutes" in data:
        config.auto_organize_minutes = _as_int(
            data.get("auto_organize_minutes"), config.auto_organize_minutes
        )
    if "auto_clean_tags_minutes" in data:
        config.auto_clean_tags_minutes = _as_int(
            data.get("auto_clean_tags_minutes"), config.auto_clean_tags_minutes
        )
    if "auto_dislike_seconds" in data:
        config.auto_dislike_seconds = _as_int(
            data.get("auto_dislike_seconds"), config.auto_dislike_seconds
        )
    if "maintenance_hours" in data:
        config.maintenance_hours = _as_int(
            data.get("maintenance_hours"), config.maintenance_hours
        )

    if apply_env:
        _apply_env_overrides(config)

    return config


def _apply_env_overrides(config: PeachConfig) -> None:
    env = os.environ
    library_env = env.get("PEACH_LIBRARY_ROOT") or env.get("TARGET_DIR")
    if library_env is not None and library_env.strip():
        config.library_root = library_env.strip()
    if env.get("SOURCES_DIR", "").strip():
        config.external_sources_dir = env["SOURCES_DIR"].strip()
    if env.get("PEACH_LINK_DIR", "").strip():
        config.mounts = dict(config.mounts)
        config.mounts["/media/link/teacher"] = env["PEACH_LINK_DIR"].strip()
    if env.get("PEACH_DB", "").strip():
        config.peach_db_path = env["PEACH_DB"].strip()
    if env.get("PEACH_CONFIG", "").strip():
        config.peach_config_path = env["PEACH_CONFIG"].strip()
    if "PEACH_URL" in env and env["PEACH_URL"].strip():
        config.peach_url = env["PEACH_URL"].strip().rstrip("/")
    if env.get("PEACH_TOKEN_FILE", "").strip():
        config.peach_token_file = env["PEACH_TOKEN_FILE"].strip()
    if env.get("LEGACY_SOURCES_DIR", "").strip():
        config.legacy_sources_dir = env["LEGACY_SOURCES_DIR"].strip()
    if env.get("LEGACY_TARGET_DIR", "").strip():
        config.legacy_target_dir = env["LEGACY_TARGET_DIR"].strip()

    for env_name, attr in (
        ("AUTO_ORGANIZE_MINUTES", "auto_organize_minutes"),
        ("AUTO_CLEAN_TAGS_MINUTES", "auto_clean_tags_minutes"),
        ("AUTO_DISLIKE_SECONDS", "auto_dislike_seconds"),
        ("PEACH_MAINTENANCE_HOURS", "maintenance_hours"),
    ):
        raw_val = env.get(env_name)
        if raw_val is not None and raw_val.strip() != "":
            setattr(config, attr, _as_int(raw_val.strip(), getattr(config, attr)))


def peach_config_to_dict(config: PeachConfig) -> Dict[str, Any]:
    """序列化 PeachConfig 为可安全写入 JSON/YAML 的字典。"""
    return {
        "enable": bool(config.enable),
        "library_root": str(config.library_root),
        "external_sources_dir": str(config.external_sources_dir),
        "external_sources": list(config.external_sources),
        "rollback_roots": list(config.rollback_roots),
        "data_dir": str(config.data_dir),
        "peach_config_path": str(config.peach_config_path),
        "peach_db_path": str(config.peach_db_path),
        "peach_url": str(config.peach_url),
        "peach_token_file": str(config.peach_token_file),
        "mounts": dict(config.mounts),
        "legacy_sources_dir": str(config.legacy_sources_dir),
        "legacy_target_dir": str(config.legacy_target_dir),
        "auto_organize_minutes": int(config.auto_organize_minutes),
        "auto_clean_tags_minutes": int(config.auto_clean_tags_minutes),
        "auto_dislike_seconds": int(config.auto_dislike_seconds),
        "maintenance_hours": int(config.maintenance_hours),
    }


def resolve_mounts(config: PeachConfig) -> Dict[str, Path]:
    """解析挂载点映射并确保 library_root / external_sources_dir 与默认前缀同步。"""
    mounts: Dict[str, Path] = {}
    for prefix, host_path in (config.mounts or {}).items():
        p = str(prefix).strip()
        h = str(host_path).strip()
        if p and h:
            mounts[p] = Path(h)

    if config.library_root and config.library_root.strip():
        mounts["/media/PeachVault"] = Path(config.library_root.strip())

    if config.external_sources_dir and config.external_sources_dir.strip():
        src_path = Path(config.external_sources_dir.strip())
        existing = mounts.get("/media/other")
        if existing is None or existing == Path(DEFAULT_MOUNTS["/media/other"]):
            mounts["/media/other"] = src_path

    return mounts
