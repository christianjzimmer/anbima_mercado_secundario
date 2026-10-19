import io
import json
import urllib.error

import pytest

from robobanker_scraper_debentures import http
from robobanker_scraper_debentures.pms import PmsClient, PmsError


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_urlopen(monkeypatch, outcomes):
    """Each call pops the next outcome: bytes (200) or an exception to raise."""
    calls = []

    def urlopen(req, timeout):
        calls.append(req)
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return Response(outcome)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return calls


def http_error(code, body=b""):
    return urllib.error.HTTPError("http://x", code, "error", {}, io.BytesIO(body))


def test_retries_transport_errors_raised_while_reading(monkeypatch):
    # The old scraper only retried URLError; a read timeout surfaced as TimeoutError and killed the day.
    calls = fake_urlopen(monkeypatch, [TimeoutError("read timed out"), ConnectionResetError(), b"ok"])
    assert http.request("GET", "http://x") == (200, b"ok")
    assert len(calls) == 3


def test_retries_rate_limit_and_gateway_errors_but_not_client_errors(monkeypatch):
    fake_urlopen(monkeypatch, [http_error(429), http_error(503), b"ok"])
    assert http.request("GET", "http://x")[1] == b"ok"

    calls = fake_urlopen(monkeypatch, [http_error(400, b"bad field")])
    with pytest.raises(http.HttpError) as info:
        http.request("POST", "http://x")
    assert (info.value.status, info.value.body, len(calls)) == (400, "bad field", 1)


def test_gives_up_after_the_retries(monkeypatch):
    calls = fake_urlopen(monkeypatch, [http_error(503) for _ in range(3)])
    with pytest.raises(http.HttpError, match="503"):
        http.request("GET", "http://x", retries=2)
    assert len(calls) == 3


def test_get_bytes_returns_none_for_404(monkeypatch):
    fake_urlopen(monkeypatch, [http_error(404)])
    assert http.get_bytes("http://x") is None


class FakeTransport:
    def __init__(self, monkeypatch, answers):
        self.answers = answers
        self.calls = []
        monkeypatch.setattr(http, "request", self)

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return 200, json.dumps(answer).encode()


def test_system_key_login_keeps_the_key_out_of_logs(monkeypatch):
    transport = FakeTransport(monkeypatch, [{"jwt": "T1"}, {"assets": []}])
    client = PmsClient("https://pms.example/pms/", system_key="s3cret")
    assert client.get("/assets", {"asset_name": "x y"}) == {"assets": []}

    method, url, kwargs = transport.calls[0]
    assert (method, url) == ("POST", "https://pms.example/pms/system/jwt/system?systemKey=s3cret")
    assert "s3cret" not in kwargs["log_url"]
    method, url, kwargs = transport.calls[1]
    assert url == "https://pms.example/pms/assets?asset_name=x+y"
    assert kwargs["headers"]["Authorization"] == "Bearer T1"  # header, not ?jwt=


def test_api_key_login(monkeypatch):
    transport = FakeTransport(monkeypatch, [{"jwt": "T"}, {}])
    PmsClient("https://p", client_uuid="c", api_key="k").put("/asset/u", {"a": 1})
    assert transport.calls[0][1] == "https://p/system/api_key/auth"
    assert json.loads(transport.calls[0][2]["body"]) == {"client_uuid": "c", "api_key": "k"}
    assert json.loads(transport.calls[1][2]["body"]) == {"a": 1}


def test_expired_token_is_renewed_once(monkeypatch):
    expired = http.HttpError("GET", "u", 401, "token expired")
    transport = FakeTransport(monkeypatch, [{"jwt": "T1"}, expired, {"jwt": "T2"}, {"ok": 1}])
    assert PmsClient("https://p", system_key="k").get("/x") == {"ok": 1}
    assert [c[2]["headers"].get("Authorization") for c in transport.calls] == [None, "Bearer T1", None, "Bearer T2"]


def test_a_given_jwt_is_not_renewed(monkeypatch):
    FakeTransport(monkeypatch, [http.HttpError("GET", "u", 401, "expired")])
    with pytest.raises(PmsError, match="401"):
        PmsClient("https://p", jwt="T").get("/x")


def test_non_retried_calls(monkeypatch):
    transport = FakeTransport(monkeypatch, [{"uuid": "u"}])
    PmsClient("https://p", jwt="T").post("/asset", {}, retry=False)
    assert transport.calls[0][2]["retries"] == 0


def test_credentials_are_required():
    with pytest.raises(ValueError, match="credentials"):
        PmsClient("https://p", client_uuid="only-half")
