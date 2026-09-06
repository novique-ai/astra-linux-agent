"""OpenAI Responses API provider."""

from astra_linux_agent.providers.openai.adapter import OpenAIResponsesProvider
from astra_linux_agent.providers.openai.errors import (
    AuthError,
    InsufficientCreditError,
    InvalidRequestError,
    ModelUnavailableError,
    ProviderError,
    RateLimitError,
    UnsupportedActionError,
)
from astra_linux_agent.providers.openai.schema import (
    build_request,
    computer_call_output,
    computer_tool,
    function_call_output,
    function_tool,
    parse_response,
)

__all__ = [
    "AuthError",
    "InsufficientCreditError",
    "InvalidRequestError",
    "ModelUnavailableError",
    "OpenAIResponsesProvider",
    "ProviderError",
    "RateLimitError",
    "UnsupportedActionError",
    "build_request",
    "computer_call_output",
    "computer_tool",
    "function_call_output",
    "function_tool",
    "parse_response",
]
