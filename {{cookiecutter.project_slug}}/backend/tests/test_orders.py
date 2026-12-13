import pytest
from httpx import AsyncClient

from app.core.email import outbox
from tests.conftest import API, bearer, login, register
from tests.test_items import create_item

pytestmark = pytest.mark.anyio


async def place_order(client: AsyncClient, headers: dict, item_id: str, quantity: int):
    return await client.post(
        f"{API}/orders",
        json={"lines": [{"item_id": item_id, "quantity": quantity}]},
        headers=headers,
    )


async def test_order_reserves_stock_and_sends_confirmation(
    client: AsyncClient, user_headers: dict, admin_headers: dict
) -> None:
    item = await create_item(client, admin_headers, price="10.00", stock=5)
    response = await place_order(client, user_headers, item["id"], 3)
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "pending"
    assert order["total"] == "30.00"
    assert order["lines"][0]["item_name"] == item["name"]

    assert (await client.get(f"{API}/items/{item['id']}")).json()["stock"] == 2
    assert "Order confirmation" in outbox[-1]["Subject"]


async def test_cannot_oversell(
    client: AsyncClient, user_headers: dict, admin_headers: dict
) -> None:
    item = await create_item(client, admin_headers, stock=1)
    response = await place_order(client, user_headers, item["id"], 2)
    assert response.status_code == 409
    assert (await client.get(f"{API}/items/{item['id']}")).json()["stock"] == 1


async def test_unknown_item(client: AsyncClient, user_headers: dict) -> None:
    response = await place_order(client, user_headers, "00000000-0000-0000-0000-000000000000", 1)
    assert response.status_code == 404


async def test_orders_are_private(
    client: AsyncClient, user_headers: dict, admin_headers: dict
) -> None:
    item = await create_item(client, admin_headers)
    order = (await place_order(client, user_headers, item["id"], 1)).json()

    await register(client, "mallory")
    mallory = bearer(await login(client, "mallory"))
    assert (await client.get(f"{API}/orders/{order['id']}", headers=mallory)).status_code == 404
    assert (await client.get(f"{API}/orders", headers=mallory)).json()["total"] == 0

    # Superusers can see every order.
    response = await client.get(f"{API}/orders", params={"all_users": True}, headers=admin_headers)
    assert response.json()["total"] == 1


async def test_cancel_restocks(
    client: AsyncClient, user_headers: dict, admin_headers: dict
) -> None:
    item = await create_item(client, admin_headers, stock=5)
    order = (await place_order(client, user_headers, item["id"], 2)).json()

    response = await client.post(f"{API}/orders/{order['id']}/cancel", headers=user_headers)
    assert response.json()["status"] == "cancelled"
    assert (await client.get(f"{API}/items/{item['id']}")).json()["stock"] == 5

    response = await client.post(f"{API}/orders/{order['id']}/cancel", headers=user_headers)
    assert response.status_code == 400


async def test_status_transitions(
    client: AsyncClient, user_headers: dict, admin_headers: dict
) -> None:
    item = await create_item(client, admin_headers)
    order = (await place_order(client, user_headers, item["id"], 1)).json()
    url = f"{API}/orders/{order['id']}/status"

    assert (
        await client.patch(url, json={"status": "paid"}, headers=user_headers)
    ).status_code == 403
    assert (
        await client.patch(url, json={"status": "shipped"}, headers=admin_headers)
    ).status_code == 400
    assert (await client.patch(url, json={"status": "paid"}, headers=admin_headers)).json()[
        "status"
    ] == "paid"
    assert (await client.patch(url, json={"status": "shipped"}, headers=admin_headers)).json()[
        "status"
    ] == "shipped"
