"""Other callers for tests of data that is private to one person."""

import httpx

from tests.conftest import PASSWORD, World

ACCOUNT = "/api/v1/account"


async def add_colleague(world: World, owner: httpx.AsyncClient, email: str) -> httpx.AsyncClient:
    """Somebody else in the owner's organization."""
    assert (await owner.post(f"{ACCOUNT}/invitations", json={"email": email})).status_code == 202
    await world.work()
    client = world.new_client()
    body = {"token": world.outbox.token(email), "name": "Colleague", "password": PASSWORD}
    assert (await client.post("/api/v1/auth/accept-invitation", json=body)).status_code == 204
    return client


async def remove_colleague(owner: httpx.AsyncClient, email: str) -> None:
    members = {m["email"]: m["user_id"] for m in (await owner.get(f"{ACCOUNT}/members")).json()}
    assert (await owner.delete(f"{ACCOUNT}/members/{members[email]}")).status_code == 204


async def program_for(world: World, owner: httpx.AsyncClient) -> httpx.AsyncClient:
    """A program with an API key of the owner's organization."""
    key = (await owner.post(f"{ACCOUNT}/api-keys", json={"name": "program"})).json()["key"]
    program = world.new_client()
    program.headers.pop("origin")
    program.headers["authorization"] = f"Bearer {key}"
    return program
