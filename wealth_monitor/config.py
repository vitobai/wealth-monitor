from __future__ import annotations

import json
import os
from pathlib import Path


APP_VERSION = "1.0.0"
DATA_DIR = Path(
    os.environ.get("WEALTH_MONITOR_DATA_DIR", Path.home() / ".wealth-monitor")
).expanduser()
DATABASE = Path(
    os.environ.get("WEALTH_MONITOR_DB", DATA_DIR / "wealth_monitor.sqlite")
).expanduser()


def local_config() -> dict:
    path = DATA_DIR / "config.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


LOCAL_CONFIG = local_config()
LEGACY_USER_IDS = frozenset(LOCAL_CONFIG.get("legacy_user_ids", ()))
ALIPAY_ACCOUNT_PARENTS = dict(LOCAL_CONFIG.get("alipay_account_parents", {}))
