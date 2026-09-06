"""Exceptions raised by the OpenAI Responses API adapter."""

from __future__ import annotations


class ProviderError(Exception):
    """Base exception for provider request failures."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id


class AuthError(ProviderError):
    """Authentication is missing or was rejected."""


class RateLimitError(ProviderError):
    """The provider rate limit remained exhausted after retries."""


class InsufficientCreditError(ProviderError):
    """The account has insufficient credits or billing capacity."""


class ModelUnavailableError(ProviderError):
    """The requested model is unavailable."""


class InvalidRequestError(ProviderError):
    """The provider rejected the request as invalid."""


class UnsupportedActionError(ProviderError):
    """A requested action cannot be executed by this host."""
