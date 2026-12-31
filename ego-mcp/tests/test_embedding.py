"""Tests for embedding providers."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
import pytest
import respx

from ego_mcp.config import EgoConfig
from ego_mcp.embedding import (
    _MAX_RETRY_DELAY,
    GeminiEmbeddingProvider,
    OpenAIEmbeddingProvider,
    _parse_retry_after,
    create_embedding_provider,
)

# --- _parse_retry_after ---


class TestParseRetryAfter:
    """Tests for _parse_retry_after helper."""

    def test_none_returns_fallback(self) -> None:
        assert _parse_retry_after(None, 2.0) == 2.0

    def test_valid_seconds(self) -> None:
        assert _parse_retry_after("10", 2.0) == 10.0

    def test_fractional_seconds(self) -> None:
        assert _parse_retry_after("1.5", 2.0) == 1.5

    def test_capped_at_max(self) -> None:
        assert _parse_retry_after("9999", 2.0) == _MAX_RETRY_DELAY

    def test_non_numeric_returns_fallback(self) -> None:
        assert _parse_retry_after("not-a-number", 2.0) == 2.0


# --- Gemini Provider ---


class TestGeminiEmbeddingProvider:
    """Tests for GeminiEmbeddingProvider."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_api_key_stays_out_of_url_logs_and_errors(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        route = respx.post(
            url__startswith="https://generativelanguage.googleapis.com/"
        ).respond(status_code=403)
        provider = GeminiEmbeddingProvider(api_key="gemini-secret-key")

        with caplog.at_level(1):
            with pytest.raises(httpx.HTTPStatusError) as excinfo:
                await provider.embed(["hello"])

        request = route.calls.last.request
        assert request.headers["x-goog-api-key"] == "gemini-secret-key"
        assert "HTTP Request" in caplog.text
        for exposed in (str(request.url), caplog.text, str(excinfo.value)):
            assert "gemini-secret-key" not in exposed

    @respx.mock
    @pytest.mark.asyncio
    async def test_single_text(self) -> None:
        route = respx.post(
            url__startswith="https://generativelanguage.googleapis.com/"
        ).respond(json={"embeddings": [{"values": [0.1, 0.2, 0.3]}]})

        provider = GeminiEmbeddingProvider(api_key="test-key")
        result = await provider.embed(["hello"])

        assert result == [[0.1, 0.2, 0.3]]
        assert route.called

    @respx.mock
    @pytest.mark.asyncio
    async def test_batch_embed(self) -> None:
        respx.post(
            url__startswith="https://generativelanguage.googleapis.com/"
        ).respond(
            json={
                "embeddings": [
                    {"values": [0.1, 0.2]},
                    {"values": [0.3, 0.4]},
                ]
            }
        )

        provider = GeminiEmbeddingProvider(api_key="test-key")
        result = await provider.embed(["hello", "world"])

        assert len(result) == 2
        assert result[0] == [0.1, 0.2]
        assert result[1] == [0.3, 0.4]

    @respx.mock
    @pytest.mark.asyncio
    async def test_429_retry(self) -> None:
        respx.post(
            url__startswith="https://generativelanguage.googleapis.com/"
        ).side_effect = [
            httpx.Response(429, json={"error": "rate limited"}),
            httpx.Response(200, json={"embeddings": [{"values": [0.5]}]}),
        ]

        provider = GeminiEmbeddingProvider(api_key="test-key")
        # Patch sleep to avoid actual waiting
        original_sleep = asyncio.sleep
        sleep_calls: list[float] = []

        async def mock_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        asyncio.sleep = cast(Any, mock_sleep)
        try:
            result = await provider.embed(["hello"])
            assert result == [[0.5]]
            assert len(sleep_calls) == 1
            assert sleep_calls[0] == 1.0
        finally:
            asyncio.sleep = original_sleep

    @respx.mock
    @pytest.mark.asyncio
    async def test_429_respects_retry_after_header(self) -> None:
        respx.post(
            url__startswith="https://generativelanguage.googleapis.com/"
        ).side_effect = [
            httpx.Response(
                429, json={"error": "rate limited"}, headers={"retry-after": "30"}
            ),
            httpx.Response(200, json={"embeddings": [{"values": [0.5]}]}),
        ]

        provider = GeminiEmbeddingProvider(api_key="test-key")
        original_sleep = asyncio.sleep
        sleep_calls: list[float] = []

        async def mock_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        asyncio.sleep = cast(Any, mock_sleep)
        try:
            result = await provider.embed(["hello"])
            assert result == [[0.5]]
            assert sleep_calls == [30.0]
        finally:
            asyncio.sleep = original_sleep


# --- OpenAI Provider ---


class TestOpenAIEmbeddingProvider:
    """Tests for OpenAIEmbeddingProvider."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_single_text(self) -> None:
        respx.post("https://api.openai.com/v1/embeddings").respond(
            json={"data": [{"index": 0, "embedding": [0.4, 0.5, 0.6]}]}
        )

        provider = OpenAIEmbeddingProvider(api_key="sk-test")
        result = await provider.embed(["hello"])

        assert result == [[0.4, 0.5, 0.6]]

    @respx.mock
    @pytest.mark.asyncio
    async def test_batch_embed_reorders_by_index(self) -> None:
        respx.post("https://api.openai.com/v1/embeddings").respond(
            json={
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ]
            }
        )

        provider = OpenAIEmbeddingProvider(api_key="sk-test")
        result = await provider.embed(["hello", "world"])

        assert result[0] == [0.1, 0.2]
        assert result[1] == [0.3, 0.4]

    @respx.mock
    @pytest.mark.asyncio
    async def test_429_retry(self) -> None:
        respx.post("https://api.openai.com/v1/embeddings").side_effect = [
            httpx.Response(429, json={"error": "rate limited"}),
            httpx.Response(429, json={"error": "rate limited"}),
            httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.9]}]}),
        ]

        provider = OpenAIEmbeddingProvider(api_key="sk-test")
        original_sleep = asyncio.sleep
        sleep_calls: list[float] = []

        async def mock_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        asyncio.sleep = cast(Any, mock_sleep)
        try:
            result = await provider.embed(["hello"])
            assert result == [[0.9]]
            assert len(sleep_calls) == 2
        finally:
            asyncio.sleep = original_sleep

    @respx.mock
    @pytest.mark.asyncio
    async def test_429_respects_retry_after_header(self) -> None:
        respx.post("https://api.openai.com/v1/embeddings").side_effect = [
            httpx.Response(
                429, json={"error": "rate limited"}, headers={"retry-after": "15"}
            ),
            httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.9]}]}),
        ]

        provider = OpenAIEmbeddingProvider(api_key="sk-test")
        original_sleep = asyncio.sleep
        sleep_calls: list[float] = []

        async def mock_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        asyncio.sleep = cast(Any, mock_sleep)
        try:
            result = await provider.embed(["hello"])
            assert result == [[0.9]]
            assert sleep_calls == [15.0]
        finally:
            asyncio.sleep = original_sleep

    @respx.mock
    def test_embed_works_across_multiple_event_loops(self) -> None:
        """Provider should not pin HTTP clients to a single closed loop."""
        respx.post("https://api.openai.com/v1/embeddings").respond(
            json={"data": [{"index": 0, "embedding": [0.7, 0.8]}]}
        )

        provider = OpenAIEmbeddingProvider(api_key="sk-test")

        first = asyncio.run(provider.embed(["hello"]))
        second = asyncio.run(provider.embed(["world"]))

        assert first == [[0.7, 0.8]]
        assert second == [[0.7, 0.8]]


# --- Factory ---


class TestFactory:
    """Tests for create_embedding_provider."""

    def test_gemini(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        config = EgoConfig.from_env()
        provider = create_embedding_provider(config)
        assert isinstance(provider, GeminiEmbeddingProvider)

    def test_openai(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("EGO_MCP_EMBEDDING_PROVIDER", "openai")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        config = EgoConfig.from_env()
        provider = create_embedding_provider(config)
        assert isinstance(provider, OpenAIEmbeddingProvider)


class TestRetry:
    URL = "https://api.openai.com/v1/embeddings"
    OK = httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.9]}]})

    @pytest.fixture(autouse=True)
    def sleeps(self, monkeypatch: pytest.MonkeyPatch) -> list[float]:
        calls: list[float] = []

        async def record(delay: float) -> None:
            calls.append(delay)

        monkeypatch.setattr("ego_mcp.embedding.asyncio.sleep", record)
        return calls

    @respx.mock
    @pytest.mark.parametrize(
        "failure",
        [
            httpx.Response(500),
            httpx.Response(503),
            httpx.ConnectError("refused"),
            httpx.ReadTimeout("slow"),
        ],
    )
    async def test_transient_failures_are_retried(
        self, failure: httpx.Response | Exception, sleeps: list[float]
    ) -> None:
        respx.post(self.URL).side_effect = [failure, failure, self.OK]
        assert await OpenAIEmbeddingProvider("k").embed(["x"]) == [[0.9]]
        assert sleeps == [1.0, 2.0]

    @respx.mock
    async def test_permanent_failures_are_not(self, sleeps: list[float]) -> None:
        route = respx.post(self.URL).respond(401)
        with pytest.raises(httpx.HTTPStatusError):
            await OpenAIEmbeddingProvider("k").embed(["x"])
        assert route.call_count == 1
        assert sleeps == []

    @respx.mock
    async def test_gives_up_with_the_last_error(self) -> None:
        route = respx.post(self.URL).respond(503)
        with pytest.raises(httpx.HTTPStatusError):
            await OpenAIEmbeddingProvider("k").embed(["x"])
        assert route.call_count == 4

    @respx.mock
    async def test_hanging_requests_are_not_stacked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("ego_mcp.embedding._RETRY_BUDGET", -1.0)
        route = respx.post(self.URL)
        route.side_effect = httpx.ReadTimeout("slow")
        with pytest.raises(httpx.ReadTimeout):
            await OpenAIEmbeddingProvider("k").embed(["x"])
        assert route.call_count == 1
