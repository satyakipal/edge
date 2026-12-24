"""Loads config.yaml and applies EDGE__SECTION__KEY environment overrides."""
import copy
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

log = logging.getLogger(__name__)

ENV_PREFIX = "EDGE__"

DEFAULTS: Dict[str, Any] = {
    "app": {"name": "Edge", "secret_key": None, "session_cookie_secure": False,
            "session_lifetime_minutes": 480, "timezone": "Asia/Dubai", "timezone_label": "GST"},
    "mongo": {"uri": "mongodb://localhost:27017", "db_name": "edge", "server_selection_timeout_ms": 5000},
    "agent": {"token": "", "port": 9105, "timeout_seconds": 15, "ca_file": ""},
    "mail": {"host": "", "port": 25, "starttls": True, "ssl": False, "username": "", "password": "",
             "from_address": "", "from_name": "Edge", "allowed_domains": [], "timeout_seconds": 20},
    "bootstrap_admin": {"username": None, "password": None, "display_name": "Super Admin"},
    "logging": {"level": "INFO"},
}


class ConfigError(RuntimeError):
    pass


def _merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _coerce(raw: str, current: Any) -> Any:
    if isinstance(current, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        try:
            return int(raw)
        except ValueError:
            raise ConfigError("Expected a whole number, got %r" % raw)
    if isinstance(current, list):
        return [p.strip() for p in raw.split(",") if p.strip()]
    return raw


def load_config(path: Optional[str] = None, environ=None, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Defaults < YAML file < environment < overrides."""
    environ = os.environ if environ is None else environ
    file = Path(path or environ.get("EDGE_CONFIG") or "config.yaml")
    cfg = copy.deepcopy(DEFAULTS)
    if file.is_file():
        loaded = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ConfigError("%s must contain sections such as app: and mongo:" % file)
        cfg = _merge(cfg, loaded)
    else:
        log.warning("Config file %s not found; using defaults and environment", file)
    for name, raw in environ.items():
        parts = name[len(ENV_PREFIX):].lower().split("__") if name.startswith(ENV_PREFIX) else []
        if len(parts) == 2:
            section = cfg.setdefault(parts[0], {})
            section[parts[1]] = _coerce(raw, section.get(parts[1]))
    cfg = _merge(cfg, overrides or {})
    if cfg["mongo"]["db_name"].strip().lower() == "pulse":
        raise ConfigError("mongo.db_name is the Pulse database. Edge needs its own, such as: edge")
    return cfg
