"""Загрузка конфигурации и общие утилиты времени."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

DEFAULTS = {
    "organization": "КУАМ",
    "utc_offset_hours": 5,
    "connect_timeout_sec": 10,
    "read_timeout_sec": 20,
    "slow_threshold_sec": 6,
    "renotify_hours": {"critical": 24, "high": 24, "warning": 168},
    "expiry_buckets_days": [1, 3, 7, 14, 30],
    "ca_file": None,
    "connectivity_probes": ["1.1.1.1:443", "8.8.8.8:443", "9.9.9.9:443"],
    "resolve": {},
    "targets": [],
    "paths": {"reports": "reports", "state": "state", "alerts": "alerts"},
    "notify": {"telegram": {"enabled": False}, "email": {"enabled": False}},
    "crawl": {
        "max_pages": 60,
        "delay_sec": 1.0,
        "max_body_kb": 768,
        "skip_extensions": [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip",
                             ".rar", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".mp4", ".mp3"],
    },
    "audit": {"model": "claude-opus-5-5", "effort": "medium", "max_tokens": 16000},
    "checklist": [],
    "addressees": {},
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | Path) -> dict:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Нет файла {path}. Скопируйте config.example.json в config.json и впишите свои адреса.")
    with path.open(encoding="utf-8-sig") as fh:  # -sig: файл мог сохранить Блокнот или PowerShell с BOM
        raw = json.load(fh)
    cfg = _merge(DEFAULTS, raw)
    cfg["_base_dir"] = str(path.parent.resolve())
    if cfg.get("ca_file") and not Path(cfg["ca_file"]).is_absolute():
        cfg["ca_file"] = str(Path(cfg["_base_dir"]) / cfg["ca_file"])
    for target in cfg["targets"]:
        target.setdefault("importance", "normal")
        target.setdefault("owner", "ИТ-отдел")
    return cfg


def resolve_path(cfg: dict, key: str) -> Path:
    p = Path(cfg["paths"][key])
    if not p.is_absolute():
        p = Path(cfg["_base_dir"]) / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def local_tz(cfg: dict) -> dt.timezone:
    hours = cfg.get("utc_offset_hours", 5)
    return dt.timezone(dt.timedelta(hours=hours), name=f"UTC{hours:+d}")


def fmt_local(moment: dt.datetime, cfg: dict, with_time: bool = True) -> str:
    pattern = "%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y"
    try:
        return moment.astimezone(local_tz(cfg)).strftime(pattern)
    except (OverflowError, ValueError):  # например, сертификат «без срока» до 9999-12-31
        return moment.strftime(pattern) + " UTC"
