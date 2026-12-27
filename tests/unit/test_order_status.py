"""
Updating the status of orders selected in the link database.

The link database is a FakeConnection; WooCommerce is the real client with HTTP
intercepted by ``responses``.
"""

import re

import pytest
from responses import matchers

from tests.fakes import FakeConnection
from vs_data_api.vs_data.orders import status
from vs_data_api.vs_data.wc.api import get_api

WC = "https://wc.test/wp-json/wc/v3"
SELECTED_ORDERS = r'FROM "Orders"'


@pytest.fixture
def wcapi():
    return get_api("https://wc.test", "ck_test", "cs_test")


def link_db(*order_ids):
    return FakeConnection({SELECTED_ORDERS: [(order_id, "A Customer", "packing", "Yes") for order_id in order_ids]})


def expect_batch_update(wc, order_ids, target_status, date_completed="2023-02-14T13:47:24"):
    wc.post(
        f"{WC}/orders/batch",
        match=[matchers.json_params_matcher({"update": [{"id": i, "status": target_status} for i in order_ids]})],
        json={
            "update": [
                {"id": i, "order_key": f"wc_order_{i}", "status": target_status, "date_completed": date_completed}
                for i in order_ids
            ]
        },
    )


def test_no_selected_orders_does_nothing(wcapi, mocked_responses):
    linkdb = link_db()

    with pytest.raises(status.OrderUpdateFailed, match="none are selected"):
        status.update_packed_orders_status(linkdb, wcapi)
    assert linkdb.statements("^UPDATE") == []


def test_completed_orders_are_updated_in_woocommerce_then_the_link_db(wcapi, mocked_responses):
    expect_batch_update(mocked_responses, [46011, 46012], "completed")
    linkdb = link_db(46011, 46012)

    updated = status.update_packed_orders_status(linkdb, wcapi)

    assert [order["id"] for order in updated] == [46011, 46012]
    assert linkdb.statements("^UPDATE") == [
        "UPDATE \"Orders\" SET order_status='completed', selected='', "
        "DateCompleted=TIMESTAMP '2023-02-14 13:47:24', DateCompletedGMT=TIMESTAMP '2023-02-14 13:47:24' "
        f'WHERE "_kf_WooCommerceID" = {order_id}'
        for order_id in (46011, 46012)
    ]


def test_completed_order_without_a_completion_date_uses_now(wcapi, mocked_responses):
    expect_batch_update(mocked_responses, [46011], "completed", date_completed=None)
    linkdb = link_db(46011)

    status.update_packed_orders_status(linkdb, wcapi)

    [update] = linkdb.statements("^UPDATE")
    assert re.search(r"DateCompleted=TIMESTAMP '\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'", update)


def test_other_statuses_are_set_only_on_orders_woocommerce_confirmed(wcapi, mocked_responses):
    expect_batch_update(mocked_responses, [46011, 46012], "packing")
    linkdb = link_db(46011, 46012)

    status.update_packed_orders_status(linkdb, wcapi, target_status="packing")

    assert linkdb.statements("^UPDATE") == [
        f"UPDATE \"Orders\" SET selected='', order_status='packing' WHERE \"_kf_WooCommerceID\" = {order_id}"
        for order_id in (46011, 46012)
    ]


def test_rejected_orders_stay_selected_with_their_old_status(wcapi, mocked_responses):
    mocked_responses.post(
        f"{WC}/orders/batch",
        json={
            "update": [
                {"id": 46011, "status": "packing"},
                {"id": 46012, "error": {"code": "rest_invalid_param", "message": "Invalid status."}},
            ]
        },
    )
    linkdb = link_db(46011, 46012)

    with pytest.raises(status.OrderUpdateFailed, match="46012"):
        status.update_packed_orders_status(linkdb, wcapi, target_status="packing")

    [update] = linkdb.statements("^UPDATE")
    assert "46011" in update and "46012" not in update


def test_order_woocommerce_leaves_in_another_status_is_not_counted_as_updated(wcapi, mocked_responses, caplog):
    mocked_responses.post(f"{WC}/orders/batch", json={"update": [{"id": 46011, "status": "on-hold"}]})
    linkdb = link_db(46011)

    with pytest.raises(status.OrderUpdateFailed, match="didn't update any"):
        status.update_packed_orders_status(linkdb, wcapi, target_status="packing")

    assert linkdb.statements("^UPDATE") == []
    assert "different status" in caplog.text


def test_a_failed_later_batch_keeps_earlier_batches_results(wcapi, mocked_responses):
    order_ids = list(range(1, 151))
    expect_batch_update(mocked_responses, order_ids[:100], "packing")
    mocked_responses.post(f"{WC}/orders/batch", status=500, json={"code": "error"})
    linkdb = link_db(*order_ids)

    with pytest.raises(status.OrderUpdateFailed, match="100 of 150") as failure:
        status.update_packed_orders_status(linkdb, wcapi, target_status="packing")

    assert len(failure.value.updated) == 100
    assert len(linkdb.statements("^UPDATE")) == 100


def test_link_db_is_not_changed_if_woocommerce_fails(wcapi, mocked_responses):
    """Orders stay selected so the update can be retried."""
    mocked_responses.post(f"{WC}/orders/batch", status=500, json={"code": "error"})
    linkdb = link_db(46011)

    with pytest.raises(status.OrderUpdateFailed, match="couldn't process the update"):
        status.update_packed_orders_status(linkdb, wcapi)
    assert linkdb.statements("^UPDATE") == []


def test_no_selected_orders_is_logged(wcapi, mocked_responses, caplog):
    with pytest.raises(status.OrderUpdateFailed):
        status.update_packed_orders_status(link_db(), wcapi)

    assert "No orders are selected" in caplog.text


def test_woocommerce_error_logs_status_without_customer_data(wcapi, mocked_responses, caplog):
    mocked_responses.post(
        f"{WC}/orders/batch", status=401, json={"message": "office@example.invalid", "vsdata_wc_secret": "fake-token"}
    )

    with pytest.raises(status.OrderUpdateFailed, match="login or permissions"):
        status.update_packed_orders_status(link_db(46011), wcapi)

    assert "401" in caplog.text
    assert "office@example.invalid" not in caplog.text
    assert "fake-token" not in caplog.text


def test_orders_woocommerce_rejects_in_a_200_response_are_reported_and_left_selected(wcapi, mocked_responses, caplog):
    mocked_responses.post(
        f"{WC}/orders/batch",
        json={
            "update": [
                {"id": 46011, "status": "completed", "date_completed": "2023-02-14T13:47:24"},
                {"id": 46012, "error": {"code": "woocommerce_rest_shop_order_invalid_id", "message": "office@example.invalid"}},
            ]
        },
    )
    linkdb = link_db(46011, 46012)

    with pytest.raises(status.OrderUpdateFailed) as failure:
        status.update_packed_orders_status(linkdb, wcapi)

    assert "1 of 2 orders were updated" in str(failure.value)
    assert "46012" in str(failure.value)
    assert [order["id"] for order in failure.value.updated] == [46011]
    assert "46012" in caplog.text
    assert "office@example.invalid" not in caplog.text
    assert len(linkdb.statements("^UPDATE")) == 1


def test_orders_are_sent_in_batches_of_100(wcapi, mocked_responses):
    """WooCommerce rejects batch requests of more than 100 items."""
    order_ids = list(range(1, 151))
    expect_batch_update(mocked_responses, order_ids[:100], "completed")
    expect_batch_update(mocked_responses, order_ids[100:], "completed")
    linkdb = link_db(*order_ids)

    updated = status.update_packed_orders_status(linkdb, wcapi)

    assert len(updated) == 150
