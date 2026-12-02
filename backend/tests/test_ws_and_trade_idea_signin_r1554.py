"""R-IV.1554(c): /ws and GET /api/trade-ideas/{signal_id} refuse anonymous callers."""

import pytest
from starlette.websockets import WebSocketDisconnect

HUB_ORIGIN = "https://pandoras-box-production.up.railway.app"


def _cookie_header():
    from utils.session import COOKIE_NAME, issue_session
    token = issue_session()
    assert token, "DASHBOARD_SESSION_SECRET not set in the test env"
    return f"{COOKIE_NAME}={token}"


class _StubManager:
    """The conftest swaps the broadcaster for a MagicMock, which cannot be awaited."""

    def __init__(self):
        self.active_connections = []

    async def connect(self, websocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket):
        self.active_connections.remove(websocket)


@pytest.fixture
def hub_host(monkeypatch):
    monkeypatch.delenv("RAILWAY_PUBLIC_DOMAIN", raising=False)


def _refused_code(client, headers):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws", headers=headers):
            pass
    return exc.value.code


class TestWebSocketSignIn:
    def test_anonymous_connect_is_refused(self, client, hub_host):
        assert _refused_code(client, {"origin": HUB_ORIGIN}) == 1008

    def test_bad_cookie_is_refused(self, client, hub_host):
        from utils.session import COOKIE_NAME
        headers = {"origin": HUB_ORIGIN, "cookie": f"{COOKIE_NAME}=garbage.notasig"}
        assert _refused_code(client, headers) == 1008

    def test_signed_in_from_another_site_is_refused(self, client, hub_host):
        headers = {"origin": "https://evil.example", "cookie": _cookie_header()}
        assert _refused_code(client, headers) == 1008

    def test_signed_in_without_origin_is_refused(self, client, hub_host):
        assert _refused_code(client, {"cookie": _cookie_header()}) == 1008

    def test_signed_in_from_the_hub_is_accepted(self, client, hub_host, monkeypatch):
        import main
        monkeypatch.setattr(main, "manager", _StubManager())
        headers = {"origin": HUB_ORIGIN, "cookie": _cookie_header()}
        with client.websocket_connect("/ws", headers=headers) as ws:
            ws.send_text("ping")
            assert ws.receive_text() == "pong"

    def test_origin_follows_the_railway_domain(self, client, monkeypatch):
        import main
        monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "hub.example.test")
        monkeypatch.setattr(main, "manager", _StubManager())
        assert _refused_code(client, {"origin": HUB_ORIGIN, "cookie": _cookie_header()}) == 1008
        headers = {"origin": "https://hub.example.test", "cookie": _cookie_header()}
        with client.websocket_connect("/ws", headers=headers) as ws:
            ws.send_text("ping")
            assert ws.receive_text() == "pong"


class TestTradeIdeaDetailSignIn:
    PATH = "/api/trade-ideas/made-up-signal-id"

    def test_anonymous_is_refused(self, client):
        assert client.get(self.PATH).status_code == 401

    def test_bad_key_is_refused(self, client):
        assert client.get(self.PATH, headers={"X-API-Key": "wrong"}).status_code == 401

    def test_signed_in_is_accepted(self, client):
        r = client.get(self.PATH, headers={"cookie": _cookie_header()})
        assert r.status_code == 404, r.text   # past the gate; the mock pool has no such row

    def test_api_key_is_accepted(self, client, test_api_key):
        r = client.get(self.PATH, headers={"X-API-Key": test_api_key})
        assert r.status_code == 404, r.text

    def test_static_routes_still_resolve_first(self, client):
        """/notices is declared before /{signal_id}; the new gate must not swallow it."""
        assert client.get("/api/trade-ideas/notices").status_code != 401
