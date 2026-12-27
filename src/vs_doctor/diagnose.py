"""Deeper diagnosis: try FileMaker, the server and the website, and turn raw errors into plain English."""

import base64
import collections
import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from vs_doctor.known_warnings import KNOWN_WARNINGS

ODBC_TIMEOUT = 10
LOCAL_TIMEOUT = 30  # /health itself waits up to 10s on the website
WEBSITE_TIMEOUT = 10

HEALTH_NAMES = {
    "filemaker": "the vs_db FileMaker database",
    "filemaker_link": "the wc_link FileMaker database",
    "woocommerce": "the website",
}


def unexpected(error) -> dict:
    return {"message": f"Something unexpected: {error}", "advice": ""}


# --- FileMaker over ODBC ---


def database_name(connection_string: str) -> str:
    for key in ("Database", "DSN"):
        match = re.search(rf"(?:^|;)\s*{key}\s*=\s*([^;]*)", connection_string or "", flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return "the database"


def try_odbc(connection_string: str):
    """Connect and disconnect. Returns the error text, or None if it worked."""
    if not connection_string.strip():
        return "connection string is not set"
    try:
        import pypyodbc  # imported here so a broken ODBC setup can't stop the doctor starting
    except Exception as error:  # noqa: BLE001 - ImportError, or pypyodbc's own OdbcNoLibrary
        return f"ODBC driver manager could not be loaded: {type(error).__name__}: {error}"
    try:
        pypyodbc.connect(connection_string, timeout=ODBC_TIMEOUT).close()
    except Exception as error:  # noqa: BLE001 - every failure is something to explain
        return f"{type(error).__name__}: {error}"
    return None


def explain_odbc_error(error: str, database: str) -> dict:
    text = error.lower()
    if "not set" in text:
        return {
            "message": f"The FileMaker settings for {database} are missing from the settings file.",
            "advice": "",
        }
    if "im002" in text or "could not be loaded" in text or ("driver" in text and "not found" in text):
        return {
            "message": "The FileMaker ODBC driver isn't installed on this computer.",
            "advice": "It needs installing from Claris before the data server can work.",
        }
    if "listener" in text:
        return {
            "message": f"FileMaker isn't sharing {database} over ODBC.",
            "advice": f"Make sure {database} is open in FileMaker, then choose File > Sharing > "
            "Enable ODBC/JDBC and switch sharing on for it.",
        }
    if "password" in text or "login" in text or "account" in text:
        return {
            "message": f"FileMaker rejected the user name or password for {database}.",
            "advice": "The password in the settings file may be out of date.",
        }
    return unexpected(error)


# --- the data server's /health ---


def _get_json(url: str):
    context = ssl._create_unverified_context() if url.startswith("https") else None  # self-signed is fine
    try:
        with urllib.request.urlopen(url, timeout=LOCAL_TIMEOUT, context=context) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 503:  # /health answers 503, with the same body, when degraded
            return json.loads(error.read())
        raise


def get_health(port):
    """The local server's /health report, over http or https, or None if it doesn't answer."""
    for scheme in ("http", "https"):
        try:
            return _get_json(f"{scheme}://localhost:{port}/health")
        except (OSError, ValueError, http.client.HTTPException):
            continue
    return None


def explain_health(report: dict) -> list:
    """One sentence per failing check in a vs_data_api.health report."""
    return [
        f"The data server can't reach {HEALTH_NAMES.get(name, name)}."
        for name, check in report.get("checks", {}).items()
        if not check.get("ok")
    ]


# --- the website ---


def try_website(url: str, key: str, secret: str, verify_ssl: bool = True):
    """Make one small authenticated WooCommerce request. Returns the error, or None if it worked."""
    request = urllib.request.Request(f"{url.rstrip('/')}/wp-json/wc/v3/products?per_page=1&_fields=id")
    token = base64.b64encode(f"{key}:{secret}".encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    request.add_header("User-Agent", "vsdata-doctor")
    try:
        context = None if verify_ssl else ssl._create_unverified_context()
        urllib.request.urlopen(request, timeout=WEBSITE_TIMEOUT, context=context).close()
    except (OSError, http.client.HTTPException) as error:
        return error
    return None


def explain_http_error(error, url: str = "") -> dict:  # noqa: PLR0911
    if isinstance(error, urllib.error.HTTPError):
        if error.code in (401, 403):
            return {
                "message": "The website rejected our key.",
                "advice": "The WooCommerce key in the settings file may have been changed or removed."
                + (f" Keys are managed at {url.rstrip('/')}/wp-admin/admin.php?page=wc-settings&tab=advanced&section=keys" if url else ""),
            }
        if error.code == 404:
            return {
                "message": "I can't find the shop at the website address in the settings file.",
                "advice": "The wc_url setting may be wrong.",
            }
        if error.code >= 500:
            return {
                "message": f"The website is having problems (error {error.code}).",
                "advice": "Wait a few minutes and run me again.",
            }
        return unexpected(error)
    reason = getattr(error, "reason", error)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return {
            "message": "The website's security certificate isn't trusted.",
            "advice": "If this is a test site, add wc_verify_ssl = false to the settings file. Otherwise the certificate needs fixing.",
        }
    if isinstance(reason, socket.gaierror):
        return {
            "message": "I can't find the website.",
            "advice": "Check the internet is working: can you open any website?",
        }
    if isinstance(reason, TimeoutError):
        return {
            "message": "The website is taking too long to answer.",
            "advice": "Check the internet is working, then run me again.",
        }
    return unexpected(error)


# --- the server log ---


def _report_line(line):
    # Older log files may still contain connection details or raw API payloads.
    if re.search(r"(?i)@|://|[{}]|password|pwd\s*=|secret|token|authorization|consumer_key|wc_key|bearer |c[ks]_", line):
        return "[sensitive details omitted]"
    return line


def recent_log_errors(path, lines=200, keep=5, undated_only=False) -> list:
    """The last few error lines among the last `lines` lines of the log."""
    with open(path, encoding="utf-8", errors="replace") as log:
        tail = collections.deque(log, maxlen=lines)
    if undated_only:
        tail = (line for line in tail if not re.match(r"^\d{4}-\d{2}-\d{2}T", line))
    errors = [line.rstrip() for line in tail if any(word in line for word in ("ERROR", "Traceback", "Exception"))]
    return [_report_line(line) for line in errors[-keep:]]


def _recent_records(path, now):
    """Read dated warning records, tolerating legacy, undated stderr logs."""
    cutoff = now - timedelta(hours=24)
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            timestamp, _, message = line.rstrip().partition(" ")
            try:
                when = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(timezone.utc)
            except (ValueError, OverflowError, OSError):
                continue
            if cutoff <= when <= now:
                yield when, message, line.rstrip()


def recent_warnings(path, docs_url="", now=None):
    """Count each known problem once and keep unknown warnings visible."""
    now = now or datetime.now(timezone.utc)
    counts = collections.Counter()
    latest = {}
    unknown = []
    for when, message, line in _recent_records(path, now):
        if not message.startswith(("ERROR ", "CRITICAL ", "WARNING ")):
            continue
        match = next((key for key in KNOWN_WARNINGS if key in message), None)
        if match:
            counts[match] += 1
            latest[match] = max(when, latest.get(match, when))
        else:
            unknown.append(_report_line(line))

    details = []
    for key, count in counts.items():
        info = KNOWN_WARNINGS[key]
        last = latest[key].astimezone().strftime("%Y-%m-%d %H:%M:%S")
        times = "time" if count == 1 else "times"
        text = f"{info['explain']}\nSeen {count} {times}, most recently at {last}."
        if docs_url and info.get("docs"):
            text += f"\n{docs_url.rstrip('/')}/{info['docs']}"
        details.append(text)
    return details + unknown
