"""Vs Data."""
import configparser
import logging
import os

from rich.logging import RichHandler

from vs_data_api.logging_config import log_path, warning_handler

LEVEL = getattr(logging, os.environ.get("VS_DATA_LOGGING_LEVEL", "WARNING"), logging.WARNING)
console = RichHandler(rich_tracebacks=True)
console.setLevel(LEVEL)
logging.basicConfig(level=LEVEL, format="%(message)s", datefmt="[%X]", handlers=[console])

log = logging.getLogger("vsdata")
log.setLevel(min(LEVEL, logging.WARNING))
try:
    log.addHandler(warning_handler(log_path()))
except (OSError, configparser.Error, UnicodeError):
    log.warning("Could not open the VS Data warning log. Check the log path and permissions.")

# Base directory for generated files (exports, caches, audit logs). Must be writable.
TMP_DIR = os.environ.get("VSDATA_TMP_DIR", "tmp")
