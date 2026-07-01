import pytest
import http.client
import io
import socket
import ssl
import urllib.error
from email.message import Message

from slicead.infrastructure.llm_client import LlmClient


@pytest.mark.parametrize(
    ("base_url", "chat_path", "models_path"),
    [
        (
            "https://models.inference.ai.azure.com",
            "/chat/completions",
            "/models",
        ),
        (
            "https://api.openai.com",
            "/v1/chat/completions",
            "/v1/models",
        ),
        (
            "https://api.openai.com/v1",
            "/chat/completions",
            "/models",
        ),
    ],
)
def test_openai_compatible_urls(base_url, chat_path, models_path):
    client = LlmClient()

    assert client._openai_chat_url(base_url) == f"{base_url}{chat_path}"
    assert client._openai_models_url(base_url) == f"{base_url}{models_path}"


def test_request_json_wraps_ssl_eof_urlerror(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "1")

    def _raise_ssl_eof(_request, timeout):
        raise urllib.error.URLError(ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING"))

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _raise_ssl_eof)

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "Network SSL error" in text
    assert "HTTPS/TLS 连接在握手或传输中被中断" in text
    assert "代理/VPN" in text
    assert exc_info.value.__cause__ is None


def test_request_json_wraps_ssl_record_layer_failure(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "1")

    def _raise_ssl_record_layer(_request, timeout):
        raise urllib.error.URLError("[SSL] record layer failure (_ssl.c:1016)")

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _raise_ssl_record_layer)

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "Network SSL error" in text
    assert "record layer failure" in text
    assert "代理/VPN" in text
    assert exc_info.value.__cause__ is None


def test_request_json_wraps_dns_resolution_failure(monkeypatch):
    monitor_events = []
    client = LlmClient(lambda event_type, payload: monitor_events.append((event_type, dict(payload))))
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "2")
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda _seconds: None)

    def _raise_dns_error(_request, timeout):
        _ = timeout
        raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _raise_dns_error)

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://missing.example.invalid/v1/chat/completions", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "failed after 2 attempt" in text
    assert "Network DNS error" in text
    assert "missing.example.invalid" in text
    assert "URLError" not in text
    assert exc_info.value.__cause__ is None
    assert [event_type for event_type, _payload in monitor_events] == [
        "llm_network_retry",
        "llm_network_failed",
    ]


def test_chat_openai_compatible_wraps_ssl_eof_urlerror(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "1")

    def _raise_ssl_eof(_request, timeout):
        raise urllib.error.URLError(ssl.SSLEOFError("UNEXPECTED_EOF_WHILE_READING"))

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _raise_ssl_eof)

    with pytest.raises(RuntimeError) as exc_info:
        client.chat_openai_compatible(
            "https://example.test",
            "key",
            "model",
            [{"role": "user", "content": "hello"}],
        )

    assert "Network SSL error" in str(exc_info.value)
    assert exc_info.value.__cause__ is None


class _JsonResponse:
    def __init__(self, payload: bytes = b'{"ok": true}'):
        self._payload = payload
        self.fp = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._payload

    def getheader(self, name, default=""):
        if str(name).lower() == "content-length":
            return str(len(self._payload))
        return default


class _TimeoutingRawFp:
    def read(self):
        raise TimeoutError("The read operation timed out")


class _KeepAliveJsonResponse(_JsonResponse):
    def __init__(self, payload: bytes = b'{"ok": true}'):
        super().__init__(payload)
        self.fp = _TimeoutingRawFp()
        self.response_read_count = 0

    def read(self):
        self.response_read_count += 1
        return self._payload


def _http_error(url: str, code: int, body: bytes = b'{"error":"busy"}', retry_after: str = ""):
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(url, code, "error", headers, io.BytesIO(body))


def test_request_json_prefers_http_response_read_over_raw_fp_for_keep_alive(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "1")
    response = _KeepAliveJsonResponse(b'{"ok": true, "source": "response.read"}')

    monkeypatch.setattr(
        "slicead.infrastructure.llm_client.urllib.request.urlopen",
        lambda _request, timeout: response,
    )

    result = client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    assert result == {"ok": True, "source": "response.read"}
    assert response.response_read_count == 1


def test_request_json_retries_remote_disconnected_then_succeeds(monkeypatch):
    monitor_events = []
    client = LlmClient(lambda event_type, payload: monitor_events.append((event_type, dict(payload))))
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "4")
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda _seconds: None)
    calls = {"count": 0}

    def _urlopen(_request, timeout):
        _ = timeout
        calls["count"] += 1
        if calls["count"] < 3:
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        return _JsonResponse(b'{"ok": true, "attempt": 3}')

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen)

    result = client._request_json("https://example.test/v1/embeddings", headers={}, method="POST", data=b"{}")

    assert result == {"ok": True, "attempt": 3}
    assert calls["count"] == 3
    assert [event_type for event_type, _payload in monitor_events] == [
        "llm_network_retry",
        "llm_network_retry",
    ]
    assert monitor_events[0][1]["endpoint"] == "example.test"
    assert monitor_events[0][1]["path"] == "/v1/embeddings"
    assert monitor_events[0][1]["attempt"] == 1
    assert monitor_events[0][1]["next_attempt"] == 2
    assert monitor_events[1][1]["attempt"] == 2
    assert monitor_events[1][1]["next_attempt"] == 3


def test_request_json_remote_disconnected_exhaustion_has_retry_context(monkeypatch):
    monitor_events = []
    client = LlmClient(lambda event_type, payload: monitor_events.append((event_type, dict(payload))))
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "2")
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda _seconds: None)

    def _urlopen(_request, timeout):
        _ = timeout
        raise http.client.RemoteDisconnected("Remote end closed connection without response")

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen)

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/embeddings", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "failed after 2 attempt" in text
    assert "retried=yes" in text
    assert "endpoint=example.test" in text
    assert "RemoteDisconnected" not in text
    assert [event_type for event_type, _payload in monitor_events] == [
        "llm_network_retry",
        "llm_network_failed",
    ]
    failed_payload = monitor_events[-1][1]
    assert failed_payload["endpoint"] == "example.test"
    assert failed_payload["attempt"] == 2
    assert failed_payload["max_attempts"] == 2
    assert failed_payload["retried"] is True
    assert failed_payload["retry_exhausted"] is True
    assert failed_payload["transient"] is True


def test_request_json_retries_empty_response_body_then_succeeds(monkeypatch):
    monitor_events = []
    client = LlmClient(lambda event_type, payload: monitor_events.append((event_type, dict(payload))))
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "3")
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda _seconds: None)
    calls = {"count": 0}

    def _urlopen(_request, timeout):
        _ = timeout
        calls["count"] += 1
        if calls["count"] == 1:
            return _JsonResponse(b"")
        return _JsonResponse(b'{"ok": true}')

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen)

    result = client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    assert result == {"ok": True}
    assert calls["count"] == 2
    assert [event_type for event_type, _payload in monitor_events] == ["llm_network_retry"]
    assert monitor_events[0][1]["error"] == "Network error: empty response body"


def test_request_json_empty_response_body_exhaustion_has_retry_context(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "1")
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "slicead.infrastructure.llm_client.urllib.request.urlopen",
        lambda _request, timeout: _JsonResponse(b""),
    )

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "failed after 1 attempt" in text
    assert "endpoint=example.test" in text
    assert "empty response body" in text


def test_request_json_retries_http_429_and_502_but_not_401(monkeypatch):
    client = LlmClient()
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "3")
    sleeps = []
    monkeypatch.setattr("slicead.infrastructure.llm_client.time.sleep", lambda seconds: sleeps.append(seconds))
    calls = {"count": 0}

    def _urlopen_retryable(request, timeout):
        _ = timeout
        calls["count"] += 1
        if calls["count"] == 1:
            raise _http_error(request.full_url, 429, retry_after="1.25")
        if calls["count"] == 2:
            raise _http_error(request.full_url, 502)
        return _JsonResponse(b'{"ok": true}')

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen_retryable)
    assert client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}") == {"ok": True}
    assert calls["count"] == 3
    assert sleeps[0] == 1.25

    def _urlopen_unauthorized(request, timeout):
        _ = timeout
        raise _http_error(request.full_url, 401, body=b"bad key")

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen_unauthorized)
    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")
    assert "HTTP 401" in str(exc_info.value)


def test_request_json_wraps_http_400_bad_request_with_body(monkeypatch):
    monitor_events = []
    client = LlmClient(lambda event_type, payload: monitor_events.append((event_type, dict(payload))))
    monkeypatch.setenv("SLICEAD_LLM_NETWORK_RETRIES", "3")

    def _urlopen_bad_request(request, timeout):
        _ = timeout
        raise _http_error(
            request.full_url,
            400,
            body=b'{"error":{"message":"max_tokens is too large for this model"}}',
        )

    monkeypatch.setattr("slicead.infrastructure.llm_client.urllib.request.urlopen", _urlopen_bad_request)

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json("https://example.test/v1/chat/completions", headers={}, method="POST", data=b"{}")

    text = str(exc_info.value)
    assert "HTTP 400 Bad Request" in text
    assert "example.test" in text
    assert "max_tokens is too large" in text
    assert not isinstance(exc_info.value, urllib.error.HTTPError)
    assert monitor_events[-1][0] == "llm_network_failed"
    assert monitor_events[-1][1]["status_code"] == 400


def test_chat_openai_compatible_wraps_direct_http_error(monkeypatch):
    client = LlmClient()

    def _post_json_http_error(url, payload, headers, **_kwargs):
        _ = payload
        _ = headers
        raise _http_error(url, 400, body=b'{"error":{"message":"bad request payload"}}')

    monkeypatch.setattr(client, "_post_json", _post_json_http_error)

    with pytest.raises(RuntimeError) as exc_info:
        client.chat_openai_compatible(
            "https://example.test",
            "key",
            "model",
            [{"role": "user", "content": "hello"}],
        )

    assert "HTTP 400 Bad Request" in str(exc_info.value)
    assert "bad request payload" in str(exc_info.value)
