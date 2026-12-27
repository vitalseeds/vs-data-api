"""Write application warnings for vsdata-doctor independently of the console."""

import configparser
import logging
import os
import re
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from vs_data_api.config import get_config_dir


def log_path():
    config = configparser.ConfigParser(interpolation=None)
    config.read(get_config_dir() / "config.ini", encoding="utf-8-sig")
    configured = config.get("logging", "log_file", fallback="").strip()
    if configured:
        return Path(configured)
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) / "VSData" if local else get_config_dir()
    return base / "logs" / "vsdata-api.log"


class WarningFormatter(logging.Formatter):
    """Keep one searchable line, excluding tracebacks and credential-bearing URLs."""

    def format(self, record):
        timestamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds")
        # Positional data (SKUs, batch numbers, etc.) belongs on the local
        # console only. Do not format arguments or exception text into reports.
        message = " ".join(str(record.msg).splitlines()).replace("%s", "[omitted]")
        if re.search(r"(?i)@|://|[{}]|password|pwd\s*=|secret|token|authorization|consumer_key|wc_key|bearer |c[ks]_", message):
            message = "[sensitive details omitted]"
        return f"{timestamp} {record.levelname} {record.name} {message}"


def warning_handler(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=4, encoding="utf-8")
    handler.setLevel(logging.WARNING)
    handler.setFormatter(WarningFormatter())
    return handler
