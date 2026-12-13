import httpx
import pytest
from httpx import AsyncClient

from tests.conftest import API

pytestmark = pytest.mark.anyio

ITEM = {"name": "Widget", "description": "A fine widget", "price": "9.99", "stock": 5}
# Smallest valid PNG (1x1 transparent pixel).
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


async def create_item(client: AsyncClient, headers: dict, **overrides: object) -> dict:
    response = await client.post(f"{API}/items", json={**ITEM, **overrides}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def test_items_are_public_and_searchable(client: AsyncClient, admin_headers: dict) -> None:
    await create_item(client, admin_headers, name="Blue Widget")
    await create_item(client, admin_headers, name="Red Gadget")

    response = await client.get(f"{API}/items")
    assert response.json()["total"] == 2
    response = await client.get(f"{API}/items", params={"search": "widget"})
    assert [i["name"] for i in response.json()["items"]] == ["Blue Widget"]


async def test_regular_users_cannot_create_items(client: AsyncClient, user_headers: dict) -> None:
    response = await client.post(f"{API}/items", json=ITEM, headers=user_headers)
    assert response.status_code == 403


async def test_update_and_delete_item(client: AsyncClient, admin_headers: dict) -> None:
    item = await create_item(client, admin_headers)
    response = await client.patch(
        f"{API}/items/{item['id']}", json={"price": "12.50"}, headers=admin_headers
    )
    assert response.json()["price"] == "12.50"

    response = await client.delete(f"{API}/items/{item['id']}", headers=admin_headers)
    assert response.status_code == 204
    assert (await client.get(f"{API}/items/{item['id']}")).status_code == 404


async def test_invalid_price_is_rejected(client: AsyncClient, admin_headers: dict) -> None:
    response = await client.post(
        f"{API}/items", json={**ITEM, "price": "-1"}, headers=admin_headers
    )
    assert response.status_code == 422


async def test_upload_image_to_object_storage(client: AsyncClient, admin_headers: dict) -> None:
    item = await create_item(client, admin_headers)
    response = await client.put(
        f"{API}/items/{item['id']}/image",
        files={"image": ("pixel.png", PNG, "image/png")},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    image_url = response.json()["image_url"]
    assert "X-Amz-Signature" in image_url

    response = await client.put(
        f"{API}/items/{item['id']}/image",
        files={"image": ("notes.txt", b"hello", "text/plain")},
        headers=admin_headers,
    )
    assert response.status_code == 400


async def test_presigned_url_is_downloadable(client: AsyncClient, admin_headers: dict) -> None:
    """The URL is signed for the *public* endpoint; fetch it via the internal one."""
    from app.core.config import settings

    item = await create_item(client, admin_headers)
    response = await client.put(
        f"{API}/items/{item['id']}/image",
        files={"image": ("pixel.png", PNG, "image/png")},
        headers=admin_headers,
    )
    url = response.json()["image_url"]
    public = settings.S3_PUBLIC_ENDPOINT_URL or settings.S3_ENDPOINT_URL
    assert public and settings.S3_ENDPOINT_URL and url.startswith(public)
    # Same signature, reached through the docker network instead of localhost.
    internal = settings.S3_ENDPOINT_URL + url.removeprefix(public)
    host = public.split("://", 1)[1]
    async with httpx.AsyncClient() as raw:
        download = await raw.get(internal, headers={"Host": host})
    assert download.status_code == 200
    assert download.content == PNG
