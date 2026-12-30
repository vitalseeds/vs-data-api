from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from vs_data_api import health
from vs_data_api.main import app

PWD_STRING = "Driver={FileMaker ODBC};Server=127.0.0.1;Port=2399;Database=test_vs_db;UID=vsdata;PWD=s3cret;"


def test_describe_connection_string_hides_credentials():
    parts = health.describe_connection_string(PWD_STRING)
    assert parts == {"server": "127.0.0.1", "port": "2399", "database": "test_vs_db"}
    assert "s3cret" not in str(parts)
    assert health.describe_connection_string("DSN=vs_db_odbc;UID=u;PWD=p") == {"dsn": "vs_db_odbc"}
    assert health.describe_connection_string("") == {}


@pytest.mark.parametrize(
    ("link", "query"),
    [
        (False, 'SELECT "batch_number" FROM "packeting_batches" FETCH FIRST 1 ROW ONLY'),
        (True, 'SELECT "_kf_WooCommerceID" FROM "Orders" FETCH FIRST 1 ROW ONLY'),
    ],
)
def test_check_fm_reads_one_row_and_closes_resources(link, query):
    with patch.object(health.pyodbc, "connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchone.return_value = None
        result = health.check_fm(PWD_STRING, link=link)
    connect.assert_called_once_with(PWD_STRING, timeout=health.FM_TIMEOUT_SECONDS)
    cursor.set_timeout.assert_called_once_with(health.FM_TIMEOUT_SECONDS)
    cursor.execute.assert_called_once_with(query)
    cursor.fetchone.assert_called_once_with()
    cursor.close.assert_called_once_with()
    connect.return_value.close.assert_called_once()
    assert result["ok"] is True
    assert result["database"] == "test_vs_db"
    assert "ms" in result


def test_check_fm_connection_failure_is_reported_without_credentials():
    with patch.object(health.pyodbc, "connect", side_effect=RuntimeError(PWD_STRING)):
        result = health.check_fm(PWD_STRING)
    assert result["ok"] is False
    assert result["error"] == "FileMaker read failed: RuntimeError"
    assert "s3cret" not in str(result)


def test_check_fm_query_failure_closes_resources_without_exposing_credentials():
    with patch.object(health.pyodbc, "connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.execute.side_effect = RuntimeError(PWD_STRING)
        result = health.check_fm(PWD_STRING, link=True)
    assert result["ok"] is False
    assert "s3cret" not in str(result)
    cursor.fetchone.assert_not_called()
    cursor.close.assert_called_once_with()
    connect.return_value.close.assert_called_once_with()


def test_describe_connection_string_ignores_fields_inside_braced_credentials():
    assert health.describe_connection_string("PWD={first;Server=synthetic-secret};Database=test") == {"database": "test"}


def test_check_fm_without_connection_string():
    result = health.check_fm("")
    assert result["ok"] is False
    assert "not set" in result["error"]


def test_check_wc_uses_short_timeout():
    api = MagicMock()
    api.get.return_value.status_code = 200
    with patch.object(health.wc_api, "get_api", return_value=api) as get_api:
        result = health.check_wc("https://wc.example", "k", "s", verify_ssl=False)
    get_api.assert_called_once_with("https://wc.example", "k", "s", verify_ssl=False, retry_requests=False)
    assert result["ok"] is True
    assert api.timeout == health.WC_TIMEOUT_SECONDS
    api.get.assert_called_once_with("products", params={"per_page": 1, "_fields": "id"}, allow_redirects=False)
    assert result["url"] == "https://wc.example"


def test_check_wc_accepts_an_empty_product_list(mocked_responses):
    mocked_responses.get("https://wc.example/wp-json/wc/v3/products?per_page=1&_fields=id", json=[])
    assert health.check_wc("https://wc.example", "ck_test", "cs_test")["ok"] is True
    assert len(mocked_responses.calls) == 1


@pytest.mark.parametrize("status", [302, 401, 403, 503])
def test_check_wc_rejects_failed_product_reads_without_retry(mocked_responses, status):
    endpoint = "https://wc.example/wp-json/wc/v3/products?per_page=1&_fields=id"
    headers = {"Location": "https://wc.example/other"} if status == 302 else {}
    mocked_responses.get(endpoint, status=status, headers=headers, json={"message": "synthetic-secret"})
    result = health.check_wc("https://wc.example", "ck_test", "cs_test")
    assert result["ok"] is False
    assert result["error"] == f"WooCommerce product read failed: HTTP {status}"
    assert "synthetic-secret" not in str(result)
    assert len(mocked_responses.calls) == 1
    assert mocked_responses.calls[0].request.headers["Authorization"] == "Basic Y2tfdGVzdDpjc190ZXN0"


def test_check_wc_does_not_return_credentials_from_url_or_exception():
    url = "https://test-user:synthetic-secret@wc.example/shop?consumer_secret=synthetic-secret"
    with patch.object(health.wc_api, "get_api", side_effect=RuntimeError(url)):
        result = health.check_wc(url, "ck_test", "synthetic-secret")
    assert result["ok"] is False
    assert result["url"] == "https://wc.example/shop"
    assert "synthetic-secret" not in str(result)


def _settings():
    s = MagicMock()
    s.fm_connection_string = PWD_STRING
    s.fm_link_connection_string = PWD_STRING.replace("test_vs_db", "test_link_db")
    s.vsdata_wc_url, s.vsdata_wc_key, s.vsdata_wc_secret = "http://wc.example", "k", "s"
    return s


def test_run_checks_degraded_when_any_check_fails():
    ok = {"ok": True, "ms": 1}
    bad = {"ok": False, "error": "x", "ms": 1}
    settings = _settings()
    with patch.object(health, "check_fm", side_effect=[ok, bad]) as check_fm, patch.object(
        health, "check_wc", return_value=ok
    ):
        report = health.run_checks(settings)
    assert check_fm.call_args_list[0].args == (settings.fm_connection_string,)
    check_fm.assert_called_with(settings.fm_link_connection_string, link=True)
    assert report["status"] == "degraded"
    assert report["checks"]["filemaker_link"]["ok"] is False


def test_health_endpoint_status_codes(monkeypatch):
    from vs_data_api.main import get_settings

    monkeypatch.setitem(app.dependency_overrides, get_settings, _settings)
    client = TestClient(app)
    with patch.object(health, "run_checks", return_value={"status": "ok", "checks": {}}):
        assert client.get("/health").status_code == 200
    with patch.object(health, "run_checks", return_value={"status": "degraded", "checks": {}}):
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
