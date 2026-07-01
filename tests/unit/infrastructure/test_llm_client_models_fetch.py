import pytest

from slicead.infrastructure.llm_client import LlmClient


def test_fetch_openai_models_azure_fallback_to_github_catalog(monkeypatch):
    client = LlmClient()
    called_urls = []

    def _fake_get_json(url, _headers):
        called_urls.append(url)
        if url == "https://models.inference.ai.azure.com/models":
            raise RuntimeError("primary failed")
        if url == "https://api.github.com/models":
            return {"models": [{"name": "gpt-4.1"}, {"id": "gpt-4.1-mini"}]}
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(client, "_get_json", _fake_get_json)

    models = client.fetch_openai_compatible_models(
        "https://models.inference.ai.azure.com",
        "token",
    )

    assert models == ["gpt-4.1", "gpt-4.1-mini"]
    assert called_urls == [
        "https://models.inference.ai.azure.com/models",
        "https://api.github.com/models",
    ]


def test_fetch_openai_models_raises_aggregated_error_when_all_failed(monkeypatch):
    client = LlmClient()

    def _fake_get_json(url, _headers):
        if url == "https://models.inference.ai.azure.com/models":
            raise RuntimeError("primary down")
        if url == "https://api.github.com/models":
            raise RuntimeError("github down")
        if url == "https://models.github.ai/catalog/models":
            return {"models": [{"foo": "bar"}]}
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(client, "_get_json", _fake_get_json)

    with pytest.raises(RuntimeError) as exc_info:
        client.fetch_openai_compatible_models(
            "https://models.inference.ai.azure.com",
            "token",
        )

    message = str(exc_info.value)
    assert "no_model_name" in message
    assert "catalog" in message


def test_extract_model_ids_from_multiple_payload_shapes():
    client = LlmClient()

    payload_data = {"data": [{"id": "m1"}, {"id": "m2"}]}
    payload_models = {"models": [{"name": "m3"}, {"model": "m4"}]}
    payload_list = [{"id": "m5"}, {"name": "m6"}, {"model": "m7"}]

    assert client._extract_model_ids_flexible(payload_data) == ["m1", "m2"]
    assert client._extract_model_ids_flexible(payload_models) == ["m3", "m4"]
    assert client._extract_model_ids_flexible(payload_list) == ["m5", "m6", "m7"]


def test_fetch_openai_model_infos_preserves_context_window(monkeypatch):
    client = LlmClient()

    def _fake_get_json(url, _headers):
        assert url == "https://example.test/v1/models"
        return {
            "data": [
                {"id": "m-128k", "context_length": "128k"},
                {"id": "m-1m", "top_provider": {"context_length": 1_000_000}},
            ]
        }

    monkeypatch.setattr(client, "_get_json", _fake_get_json)

    infos = client.fetch_openai_compatible_model_infos("https://example.test/v1", "token")

    assert infos == [
        {"id": "m-128k", "context_window": 128000, "context_window_source": "context_length"},
        {"id": "m-1m", "context_window": 1000000, "context_window_source": "top_provider.context_length"},
    ]
    assert client.fetch_openai_compatible_models("https://example.test/v1", "token") == ["m-128k", "m-1m"]
