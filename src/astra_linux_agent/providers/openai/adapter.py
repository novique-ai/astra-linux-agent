"""Async OpenAI Responses API adapter."""

from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from astra_linux_agent.providers.base import ModelProvider, ProviderTurn
from astra_linux_agent.providers.openai.errors import (
    AuthError,
    InsufficientCreditError,
    InvalidRequestError,
    ModelUnavailableError,
    ProviderError,
    RateLimitError,
)
from astra_linux_agent.providers.openai.schema import build_request, parse_response

DEFAULT_BASE_URL = "https://api.openai.com/v1"
Sleep = Callable[[float], Awaitable[None]]
RandomValue = Callable[[], float]


class OpenAIResponsesProvider(ModelProvider):
    """Model provider backed by OpenAI's Responses API."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: httpx.Timeout | None = None,
        max_attempts: int = 5,
        sleep: Sleep = asyncio.sleep,
        random_value: RandomValue = random.random,
        transport: httpx.AsyncBaseTransport | None = None,
        reasoning: dict[str, Any] | None = None,
        store: bool | None = None,
        truncation: str | None = "auto",
        max_output_tokens: int | None = None,
    ) -> None:
        resolved_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not resolved_key:
            raise AuthError("OpenAI API key is required")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

        self.model = model
        self._api_key = resolved_key
        self._base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip(
            "/"
        )
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._random_value = random_value
        self._reasoning = reasoning
        self._store = store
        self._truncation = truncation
        self._max_output_tokens = max_output_tokens
        self._tools: list[dict[str, Any]] = []
        request_timeout = timeout or httpx.Timeout(
            connect=10.0,
            read=120.0,
            write=120.0,
            pool=10.0,
        )
        self._client = httpx.AsyncClient(
            base_url=f"{self._base_url}/",
            headers={"Authorization": f"Bearer {resolved_key}"},
            timeout=request_timeout,
            transport=transport,
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(model={self.model!r}, "
            f"base_url={self._base_url!r}, max_attempts={self._max_attempts})"
        )

    async def start(
        self,
        instructions: str,
        user_input: str,
        *,
        tools: list[dict[str, Any]],
    ) -> ProviderTurn:
        self._tools = list(tools)
        request = build_request(
            self.model,
            input=user_input,
            tools=self._tools,
            instructions=instructions,
            reasoning=self._reasoning,
            store=self._store,
            truncation=self._truncation,
            max_output_tokens=self._max_output_tokens,
        )
        return await self._request(request)

    async def continue_turn(
        self,
        previous_response_id: str,
        outputs: list[dict[str, Any]],
    ) -> ProviderTurn:
        request = build_request(
            self.model,
            input=outputs,
            tools=self._tools,
            previous_response_id=previous_response_id,
            reasoning=self._reasoning,
            store=self._store,
            truncation=self._truncation,
            max_output_tokens=self._max_output_tokens,
        )
        return await self._request(request)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, request: dict[str, Any]) -> ProviderTurn:
        for attempt in range(self._max_attempts):
            try:
                response = await self._client.post("responses", json=request)
            except httpx.TransportError:
                if attempt + 1 >= self._max_attempts:
                    raise ProviderError(
                        "OpenAI request failed due to a transport error",
                        code="transport_error",
                    ) from None
                await self._sleep(self._backoff_delay(attempt))
                continue

            if response.status_code >= 400:
                if self._is_retryable(response.status_code) and attempt + 1 < self._max_attempts:
                    await self._sleep(self._retry_delay(response, attempt))
                    continue
                raise self._error_from_response(response)

            try:
                payload = response.json()
            except ValueError:
                raise ProviderError(
                    "OpenAI returned an invalid JSON response",
                    status=response.status_code,
                    code="invalid_response",
                    request_id=response.headers.get("x-request-id"),
                ) from None
            if not isinstance(payload, dict):
                raise ProviderError(
                    "OpenAI returned a non-object response",
                    status=response.status_code,
                    code="invalid_response",
                    request_id=response.headers.get("x-request-id"),
                )
            return parse_response(payload)

        raise AssertionError("retry loop exited unexpectedly")

    @staticmethod
    def _is_retryable(status: int) -> bool:
        return status == 429 or 500 <= status <= 599

    def _backoff_delay(self, attempt: int) -> float:
        maximum = min(30.0, 0.5 * (2**attempt))
        return max(0.0, min(1.0, self._random_value())) * maximum

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("retry-after")
        parsed = self._parse_retry_after(retry_after) if retry_after is not None else None
        return parsed if parsed is not None else self._backoff_delay(attempt)

    @staticmethod
    def _parse_retry_after(value: str) -> float | None:
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())

    def _error_from_response(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        request_id = response.headers.get("x-request-id")
        code: str | None = None
        message = f"OpenAI API request failed with status {status}"
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                if isinstance(error.get("code"), str):
                    code = error["code"]
                if isinstance(error.get("message"), str):
                    message = error["message"]
        message = message.replace(self._api_key, "[REDACTED]")
        details = {"status": status, "code": code, "request_id": request_id}
        lowered = message.lower()
        if code == "credit_balance_exhausted" or "credit" in lowered or "billing" in lowered:
            return InsufficientCreditError(message, **details)
        if status in {401, 403}:
            return AuthError(message, **details)
        if status == 429:
            return RateLimitError(message, **details)
        if status == 404 or code == "model_not_found":
            return ModelUnavailableError(message, **details)
        if status == 400:
            return InvalidRequestError(message, **details)
        return ProviderError(message, **details)
