"""
Health checks for the services vs-data depends on.

Used by the ``/health`` endpoint (and ``vs doctor``-style tooling). Each check
returns a small dict, never raises, and never includes credentials: connection
strings are reduced to ``server``/``database``.
"""

import re
import time
from contextlib import closing
from urllib.parse import urlsplit, urlunsplit

import pypyodbc as pyodbc
from requests.exceptions import HTTPError

from vs_data_api.vs_data.wc import api as wc_api

WC_TIMEOUT_SECONDS = 10
FM_TIMEOUT_SECONDS = 3
FM_QUERY = 'SELECT "batch_number" FROM "packeting_batches" FETCH FIRST 1 ROW ONLY'
FM_LINK_QUERY = 'SELECT "_kf_WooCommerceID" FROM "Orders" FETCH FIRST 1 ROW ONLY'
_ODBC_ATTRIBUTE = re.compile(r'(?:^|;)\s*([^;=]+?)\s*=\s*(\{(?:[^}]|\}\})*\}|[^;]*)')


def describe_connection_string(connection_string: str) -> dict:
    """Return the non-secret parts (server, database or dsn) of a connection string."""
    parts = {}
    for key, value in _ODBC_ATTRIBUTE.findall(connection_string or ""):
        key = key.strip().lower()
        if key in {"dsn", "server", "port", "database"}:
            parts.setdefault(key, value.strip())
    return parts


def _timed(check, operation):
    """Run a probe and report elapsed time without exposing upstream error messages."""
    started = time.perf_counter()
    try:
        check()
        result = {"ok": True}
    except HTTPError as exc:
        # Requests' error message can include the full URL, including authentication parameters.
        code = exc.response.status_code if exc.response is not None else None
        result = {"ok": False, "error": f"{operation}: HTTP {code}" if isinstance(code, int) else operation}
    except Exception as exc:  # noqa: BLE001 - a health check must report, not raise
        # Driver and client messages can echo connection strings, request URLs or server responses.
        result = {"ok": False, "error": f"{operation}: {type(exc).__name__}"}
    result["ms"] = round((time.perf_counter() - started) * 1000)
    return result


def check_fm(connection_string: str, *, link: bool = False) -> dict:
    """Read at most one field from a table used by the main or link database."""

    def read_one():
        with closing(pyodbc.connect(connection_string, timeout=FM_TIMEOUT_SECONDS)) as connection:
            with closing(connection.cursor()) as cursor:
                cursor.set_timeout(FM_TIMEOUT_SECONDS)
                cursor.execute(FM_LINK_QUERY if link else FM_QUERY)
                cursor.fetchone()  # An empty table is healthy as long as it can be read.

    if not connection_string:
        return {"ok": False, "error": "connection string is not set", "ms": 0}
    result = _timed(read_one, "FileMaker read failed")
    result.update(describe_connection_string(connection_string))
    return result


def check_wc(url: str, key: str, secret: str, verify_ssl: bool = True) -> dict:
    """Make one authenticated request to read a WooCommerce product ID."""

    def request():
        api = wc_api.get_api(url, key, secret, verify_ssl=verify_ssl, retry_requests=False)
        api.timeout = WC_TIMEOUT_SECONDS
        response = api.get("products", params={"per_page": 1, "_fields": "id"}, allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise HTTPError(response=response)

    result = _timed(request, "WooCommerce product read failed")
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname:
            result["url"] = urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))
        else:
            result["url"] = ""
    except (ValueError, TypeError):
        result["url"] = ""
    return result


def run_checks(settings) -> dict:
    """Check main db, link db and WooCommerce. ``status`` is ``ok`` or ``degraded``."""
    checks = {
        "filemaker": check_fm(settings.fm_connection_string),
        "filemaker_link": check_fm(settings.fm_link_connection_string, link=True),
        "woocommerce": check_wc(
            settings.vsdata_wc_url, settings.vsdata_wc_key, settings.vsdata_wc_secret, settings.vsdata_wc_verify_ssl
        ),
    }
    status = "ok" if all(c["ok"] for c in checks.values()) else "degraded"
    return {"status": status, "checks": checks}
