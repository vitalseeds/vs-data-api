"""Contract between the application's warning log and the standalone doctor."""

import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from vs_data_api import logging_config
from vs_doctor import checks, config, diagnose
from vs_doctor.known_warnings import KNOWN_WARNINGS


def test_known_warning_fragments_still_appear_in_log_calls():
    messages = []
    for path in (Path(__file__).resolve().parents[3] / "src" / "vs_data_api").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"error", "warning", "exception"} and node.args:
                    messages.append(ast.get_source_segment(source, node.args[0]))
    for fragment in KNOWN_WARNINGS:
        assert any(fragment in text for text in messages), fragment


def test_paths_match_and_doctor_override_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(logging_config, "get_config_dir", lambda: tmp_path)
    expected = tmp_path / "VSData" / "logs" / "vsdata-api.log"
    assert logging_config.log_path() == expected
    assert config.defaults()["logging"]["log_file"] == str(expected)
    path = tmp_path / "warnings.log"
    ini = tmp_path / "config.ini"
    ini.write_text(f"[logging]\nlog_file = {path}\n", encoding="utf-8-sig")
    assert logging_config.log_path() == path
    cfg = config.read_config(ini)
    path.touch()
    assert checks.check_server_log(cfg).status == "ok"
    cfg["doctor"]["log_file"] = str(tmp_path / "missing.log")
    assert checks.check_server_log(cfg).status == "skip"
    cfg["doctor"]["log_file"] = str(tmp_path)
    assert checks.check_server_log(cfg).status == "skip"


def test_log_rotates_and_masks_sensitive_text(tmp_path):
    path = tmp_path / "logs" / "warnings.log"
    handler = logging_config.warning_handler(path)
    handler.maxBytes = 120
    try:
        for _ in range(8):
            handler.emit(logging.LogRecord("app", logging.WARNING, "", 0, "Oops\nPWD={dont;share}", (), None))
        handler.emit(logging.LogRecord("app", logging.ERROR, "", 0, "https://shop/?consumer_secret=key", (), None))
    finally:
        handler.close()
    assert len(list(path.parent.glob("warnings.log*"))) == 5
    assert len(path.read_text().splitlines()) == 1
    for log in path.parent.glob("warnings.log*"):
        text = log.read_text()
        assert "dont" not in text and "share" not in text and "secret" not in text


@pytest.mark.parametrize("fragment", KNOWN_WARNINGS)
def test_known_warnings_are_counted_and_explained_once(tmp_path, fragment):
    now = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    latest = now - timedelta(hours=1)
    path = tmp_path / "app.log"
    path.write_text("".join(
        f"{when.isoformat()} WARNING rich {fragment}\n"
        for when in [latest, now - timedelta(hours=24), now - timedelta(hours=25), now + timedelta(hours=1)]
    ), encoding="utf-8")
    details = diagnose.recent_warnings(path, now=now)
    assert len(details) == 1
    assert KNOWN_WARNINGS[fragment]["explain"] in details[0]
    assert "2 time" in details[0]
    assert latest.astimezone().strftime("%Y-%m-%d %H:%M:%S") in details[0]
    assert "http" not in details[0]


def test_doctor_shows_known_and_unknown_warnings(tmp_path):
    cfg = config.defaults()
    cfg["doctor"]["docs_url"] = "https://help.invalid/"
    path = tmp_path / "app.log"
    cfg["logging"]["log_file"] = str(path)
    now = datetime.now(timezone.utc).isoformat()
    path.write_text(
        f"{now} ERROR rich Could not connect to FileMaker\n"
        f"{now} ERROR rich Something new\n"
        "2001-01-01T00:00:00+00:00 ERROR rich Too old\n"
        f"{now} INFO rich WC api did not respond\n"
        "unparseable\n",
        encoding="utf-8",
    )
    result = checks.check_server_log(cfg)
    assert result.status == "warn"
    assert "https://help.invalid/troubleshooting/filemaker-odbc" in result.detail
    assert f"{now} ERROR rich Something new" in result.detail
    assert "Too old" not in result.detail
    assert "WC api did not respond" not in result.detail
    assert KNOWN_WARNINGS["WC api did not respond"]["explain"] not in result.detail


def test_starting_with_a_quiet_console_still_logs_warnings(tmp_path, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VS_DATA_LOGGING_LEVEL", "ERROR")
    result = subprocess.run(
        [sys.executable, "-c", "from vs_data_api.vs_data import log; log.warning('WC api did not respond')"],
        check=True, capture_output=True, text=True,
    )
    assert "WC api did not respond" not in result.stdout
    details = checks.check_server_log(config.defaults()).detail
    assert KNOWN_WARNINGS["WC api did not respond"]["explain"] in details


def test_reports_do_not_store_raw_customer_or_credential_details(tmp_path):
    path = tmp_path / "app.log"
    handler = logging_config.warning_handler(path)
    logger = logging.Logger("vsdata")
    logger.addHandler(handler)
    try:
        logger.error("Unknown failure")
        logger.error("Customer reply %s", "Example Person")
        logger.error("request failed for staff@example.invalid")
        logger.error('{"vsdata_wc_secret":"unknown-key","name":"Example Person"}')
        logger.error("Authorization: Bearer abc123")
        logger.error("vsdata_wc_secret=unknown-key")
        try:
            raise RuntimeError("exception text with customer details")
        except RuntimeError:
            logger.exception("Could not update variation prices for %s", "private-sku")
    finally:
        handler.close()
    text = path.read_text()
    assert "Unknown failure" in text
    assert "Could not update variation prices for" in text
    for private in ("Example Person", "staff@", "unknown-key", "abc123", "exception text", "private-sku"):
        assert private not in text

    # A legacy file explicitly selected by an operator has no formatter.
    now = datetime.now(timezone.utc).isoformat()
    with path.open("a") as log:
        log.write("ERROR user@example.invalid\n")
        log.write(f'{now} ERROR app {{"consumer_secret": "legacy-key"}}\n')
    cfg = config.defaults()
    cfg["doctor"]["log_file"] = str(path)
    detail = checks.check_server_log(cfg).detail
    assert "Unknown failure" in detail
    assert "user@example.invalid" not in detail
    assert "legacy-key" not in detail
    assert KNOWN_WARNINGS["Could not update variation prices for"]["explain"] in detail


def test_each_warning_reaches_the_doctor_through_the_file_handler(tmp_path):
    path = tmp_path / "app.log"
    handler = logging_config.warning_handler(path)
    logger = logging.Logger("vsdata")
    logger.addHandler(handler)
    try:
        for fragment in KNOWN_WARNINGS:
            logger.warning(fragment + " %s", "private-item")
    finally:
        handler.close()
    assert "private-item" not in path.read_text()
    details = diagnose.recent_warnings(path)
    assert len(details) == len(KNOWN_WARNINGS)
    for info in KNOWN_WARNINGS.values():
        assert any(info["explain"] in detail for detail in details)
