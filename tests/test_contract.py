"""The platform contract (shared/contract/): the document is valid OpenAPI and
holds every route both ways; a call the contract allows passes, and each way
of breaking it is caught; the transport checks every call through a fake and
keeps what it caught even when the caller swallows the failure."""
import asyncio
import json

import httpx2
import pytest
import yaml
from openapi_spec_validator import validate

from fastapi import Depends, FastAPI, Response

from shared.contract import ContractClient, ContractDocument, ContractTransport, ContractViolation
from shared.contract.document import DOCUMENT
from shared.internal_auth import SERVICE_TOKEN_HEADER, internal_caller
from shared.internal_client import InternalClient

TOKEN = {SERVICE_TOKEN_HEADER: "t", "Content-Type": "application/json"}
JSON = {"Content-Type": "application/json"}
FILE = {"asset_id": "a1", "sha256": "f00"}
MEDIA = {"art": [{"ref": "npc:n1", **FILE, "license": {"name": "CC-BY"}}], "music": [],
         "campaign": {"title": "T", "version": "1.0", "description": "", "author": None}}
CHARACTER = {"name": "Hero", "anything": ["the product's own"]}

# One call the contract allows on every route: (method, path, request body, status, answer).
ALLOWED = [
    ("POST", "/internal/game-servers/game-1/heartbeat",
     {"product": "p", "base_url": "http://g:8000", "ws_url": "ws://p/ws/game-1/", "load": 0, "capacity": 10,
      "draining": False}, 204, None),
    ("POST", "/internal/billing/charges", {"charge_id": "s1:1", "sub": "u1", "session_id": "s1", "block_minutes": 30},
     200, {"balance": 9, "charged_now": True}),
    ("POST", "/internal/sessions/s1/reports", {"report_id": "r1", "kind": "player_left", "user_id": "u2"},
     200, {"applied_now": True}),
    ("GET", "/internal/sessions/s1/media", None, 200, MEDIA),
    ("GET", "/internal/matchmaking/pinned-versions?product=p", None, 200, [{"campaign_id": "c1", "version": "1.0"}]),
    ("POST", "/internal/users/u1/touch", None, 200, {"roles": ["creator"], "profile": {"display_name": "U"}}),
    ("POST", "/internal/users/display-names", {"subs": ["u1", "u2"]}, 200, {"u1": "U", "u2": None}),
    ("POST", "/internal/sessions",
     {"session_id": "s1", "host_user_id": "u1", "participants": [{"user_id": "u1", "display_name": None}],
      "characters": {"u1": CHARACTER},
      "campaign": {"campaign_id": "c1", "campaign_version": "1.0", "campaign_title": "T", "theme": FILE},
      "sitting": {"block_minutes": 30, "auto_extend": True}}, 200, {"ws_url": "ws://p/ws/game-1/"}),
    ("POST", "/internal/sessions/s1/participants", {"user_id": "u2", "display_name": "V", "character": CHARACTER},
     204, None),
    ("POST", "/internal/sessions/s1/close", {}, 202, None),
    ("POST", "/internal/campaigns/c1/versions/1.0/playable", {"sub": "u1", "is_admin": False},
     200, {"campaign_id": "c1", "version": "1.0", "title": "T", "theme": None}),
    ("GET", "/internal/campaigns/c1/versions/1.0/media", None, 200, MEDIA),
    ("POST", "/internal/assets/sign", {"files": [FILE]}, 200, {"urls": {"a1/f00": "https://x"}, "renew_at": None}),
    ("POST", "/internal/characters/check", {"character": CHARACTER, "others": []}, 200, {"character": CHARACTER}),
]


def body(value) -> bytes | None:
    return None if value is None else json.dumps(value).encode()


@pytest.fixture(scope="module")
def contract() -> ContractDocument:
    return ContractDocument.load()


def test_the_document_is_valid_openapi_and_versioned_with_the_package(contract):
    validate(yaml.safe_load(DOCUMENT.read_text(encoding="utf-8")))
    assert contract.version == "1.2.0"


def test_every_route_is_served_by_one_side(contract):
    served = {side: contract.operations(side) for side in ("hub-service", "game-server", "authoring-service")}
    assert [len(served[side]) for side in served] == [7, 3, 4]
    assert set().union(*served.values()) == contract.operations()
    # The examples below cover every route, once each.
    assert sorted(contract.operation(method, f"http://service{path}") for method, path, *_ in ALLOWED) ==         sorted(contract.operations())


@pytest.mark.parametrize("method, path, sent, status, answer", ALLOWED, ids=[f"{m} {p}" for m, p, *_ in ALLOWED])
def test_a_call_the_contract_allows_passes(contract, method, path, sent, status, answer):
    url = f"http://service{path}"
    contract.check_request(method, url, TOKEN, body(sent))
    contract.check_response(method, url, status, JSON if answer is not None else {}, body(answer))


def test_a_request_missing_a_field_is_caught_by_name(contract):
    with pytest.raises(ContractViolation, match="'block_minutes' is a required property"):
        contract.check_request("POST", "http://hub/internal/billing/charges", TOKEN,
                               body({"charge_id": "s1:1", "sub": "u1", "session_id": "s1"}))


def test_a_field_the_contract_doesnt_name_is_caught(contract):
    with pytest.raises(ContractViolation, match="campaign"):
        contract.check_request("POST", "http://g/internal/sessions", TOKEN, body({
            **ALLOWED[7][2], "campaign": {**ALLOWED[7][2]["campaign"], "zone": "a"}}))


def test_a_request_without_the_service_token_is_caught(contract):
    with pytest.raises(ContractViolation, match="serviceToken"):
        contract.check_request("POST", "http://hub/internal/users/display-names", JSON, body({"subs": []}))


def test_a_wrong_answer_and_an_unnamed_status_are_caught(contract):
    with pytest.raises(ContractViolation, match="'ws_url' is a required property"):
        contract.check_response("POST", "http://g/internal/sessions", 200, JSON, body({}))
    with pytest.raises(ContractViolation, match="418 is not an answer"):
        contract.check_response("POST", "http://hub/internal/billing/charges", 418, {}, None)


def test_a_server_failing_is_outside_the_contract(contract):
    contract.check_response("POST", "http://hub/internal/sessions/s1/reports", 500, {}, None)


def test_a_products_own_routes_are_not_the_contracts(contract):
    assert not contract.covers("GET", "http://a/internal/campaigns/c1/versions/1.0/files")
    with pytest.raises(ContractViolation, match="not a route of the contract"):
        contract.check_request("GET", "http://a/internal/campaigns/c1/versions/1.0/files", TOKEN, None)


# ── the transport ────────────────────────────────────────────────────────

def fake_hub(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/internal/billing/charges":
        return httpx2.Response(200, json={"balance": 9, "charged_now": True})
    if request.url.path == "/internal/sessions/s1/reports":
        return httpx2.Response(200, json={"applied": True})          # the wrong answer
    return httpx2.Response(404, json={"detail": "nope"})


def test_the_transport_checks_both_halves_of_every_call():
    transport = ContractTransport(fake_hub)
    client = InternalClient("t", transport=transport)

    async def calls():
        charged = await client.post("http://hub/internal/billing/charges",
                                    {"charge_id": "s1:1", "sub": "u1", "session_id": "s1", "block_minutes": 30})
        assert charged.json()["charged_now"]
        with pytest.raises(ContractViolation, match="'applied_now' is a required property"):
            await client.post("http://hub/internal/sessions/s1/reports", {"report_id": "r1", "kind": "started"})
        with pytest.raises(ContractViolation, match="'kind' is a required property"):
            await client.post("http://hub/internal/sessions/s1/reports", {"report_id": "r1"})

    asyncio.run(calls())
    assert len(transport.violations) == 2 and transport.unchecked == []


def test_a_swallowed_violation_is_still_kept_and_other_routes_pass_unchecked():
    transport = ContractTransport(fake_hub)
    client = InternalClient("t", transport=transport)

    async def calls():
        try:
            await client.post("http://hub/internal/sessions/s1/reports", {"report_id": "r1", "kind": "ended"})
        except Exception:
            pass                                                          # a caller that retries later
        assert (await client.get("http://a/internal/campaigns/c1/versions/1.0/files")).status_code == 404

    asyncio.run(calls())
    assert len(transport.violations) == 1
    assert transport.unchecked == ["GET /internal/campaigns/c1/versions/1.0/files"]


def test_the_transport_takes_an_async_fake_too():
    async def fake(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ws_url": "ws://p/ws/game-1/"})

    transport = ContractTransport(fake)
    client = InternalClient("t", transport=transport)
    answer = asyncio.run(client.post("http://g/internal/sessions", ALLOWED[7][2]))
    assert answer.json() == {"ws_url": "ws://p/ws/game-1/"} and transport.violations == []


# ── the client ───────────────────────────────────────────────────────────

def game_server(answer: dict) -> FastAPI:
    """A game server whose placement answers `answer`."""
    app = FastAPI()
    app.state.shared = type("Shared", (), {"internal_token": "t"})()

    @app.post("/internal/sessions", dependencies=[Depends(internal_caller)])
    def place(body: dict) -> dict:
        return answer

    @app.get("/health")
    def health() -> Response:
        return Response(status_code=204)

    return app


def test_the_client_checks_the_answers_on_the_routes_its_service_serves():
    placed = ALLOWED[7][2]
    with ContractClient(game_server({"ws_url": "ws://p/ws/game-1/"}), "game-server") as client:
        assert client.post("/internal/sessions", headers=TOKEN, json=placed).status_code == 200
        assert client.get("/health").status_code == 204                 # not the contract's
    with ContractClient(game_server({"url": "ws://p/ws/game-1/"}), "game-server") as client:
        with pytest.raises(ContractViolation, match="'ws_url' is a required property"):
            client.post("/internal/sessions", headers=TOKEN, json=placed)


def test_the_client_leaves_a_request_the_contract_refuses_unchecked():
    with ContractClient(game_server({"url": "wrong"}), "game-server") as client:
        assert client.post("/internal/sessions", json=ALLOWED[7][2]).status_code == 401      # no token
        assert client.post("/internal/sessions", headers=TOKEN, json={}).status_code == 200  # a body it refuses


def test_the_client_checks_only_its_own_sides_routes():
    with ContractClient(game_server({"url": "wrong"}), "hub-service") as client:
        assert client.post("/internal/sessions", headers=TOKEN, json=ALLOWED[7][2]).json() == {"url": "wrong"}
