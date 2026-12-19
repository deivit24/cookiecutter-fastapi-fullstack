"""The only module that talks to language models.

Every chat, completion and embedding call goes through here, via the LiteLLM SDK, so any
provider works and tests have one place to mock. No other module may import `litellm`.

Two modes, picked by `LLM_API_BASE`:

- **Proxy** (set): requests go to your LiteLLM proxy, which routes each model alias using its
  own config.yaml. Fallbacks, budgets and per-key limits belong there, not here.
- **Direct** (blank): the SDK calls providers itself, with keys such as `OPENAI_API_KEY` from
  the environment. Model names then need LiteLLM's provider prefix (`anthropic/claude-...`).

LiteLLM errors are translated into `app.core.exceptions` types, so the API answers with
clean 400, 413, 429, 502 or 503 responses.
"""

import os

# Use the model cost map bundled with LiteLLM instead of downloading it on import.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import litellm
import openai

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    BadGateway,
    BadRequest,
    PayloadTooLarge,
    ServiceUnavailable,
    TooManyRequests,
)
from app.core.redis import redis_client

litellm.drop_params = True  # skip params a provider doesn't support instead of failing
litellm.suppress_debug_info = True  # no "Give Feedback / Get Help" banners in the logs

logger = logging.getLogger(__name__)

type ChatMessage = dict[str, Any]

MODELS_CACHE_KEY = "llm:models"
MODELS_CACHE_SECONDS = 300
MODELS_TIMEOUT_SECONDS = 10


def _model(name: str) -> str:
    # Through a proxy, the "litellm_proxy/" prefix makes the SDK send an OpenAI-shaped request
    # to the proxy, which then routes by the model alias configured in its config.yaml.
    return f"litellm_proxy/{name}" if settings.LLM_API_BASE else name


def _common(user_id: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "timeout": settings.LLM_REQUEST_TIMEOUT,
        "num_retries": settings.LLM_MAX_RETRIES,
    }
    if settings.LLM_API_BASE:
        kwargs |= {"api_base": settings.LLM_API_BASE, "api_key": settings.LLM_API_KEY}
    if user_id:
        kwargs["user"] = user_id  # the proxy attributes spend per end user
    return kwargs


def _to_app_error(exc: openai.APIError) -> AppError:
    if isinstance(exc, litellm.ContextWindowExceededError):  # before BadRequestError: a subclass
        return PayloadTooLarge("The conversation is too long for the model's context")
    if isinstance(exc, litellm.RateLimitError):
        return TooManyRequests("The model is rate limited, try again shortly")
    if isinstance(exc, litellm.BadRequestError):
        return BadRequest("The model rejected the request")
    if isinstance(exc, litellm.AuthenticationError):
        return BadGateway("The LLM provider rejected the configured credentials")
    if isinstance(exc, litellm.ServiceUnavailableError | litellm.APIConnectionError):
        return ServiceUnavailable("The LLM provider is unavailable")
    return BadGateway("The LLM provider returned an error")


@contextmanager
def _translate_errors() -> Iterator[None]:
    """Turn LiteLLM exceptions into AppErrors. Provider messages are logged, not returned."""
    try:
        yield
    except openai.APIError as exc:  # LiteLLM's exceptions all subclass the OpenAI SDK's
        logger.warning("LLM call failed: %s: %s", type(exc).__name__, exc)
        raise _to_app_error(exc) from exc


async def stream_chat(
    messages: list[ChatMessage],
    *,
    model: str | None = None,
    user_id: str | None = None,
    **params: Any,
) -> AsyncIterator[Any]:
    """Yield LiteLLM stream chunks. The last one carries `usage`."""
    with _translate_errors():
        response = await litellm.acompletion(
            model=_model(model or settings.LLM_CHAT_MODEL),
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            **_common(user_id),
            **params,
        )
        async for chunk in response:
            yield chunk


async def complete(
    messages: list[ChatMessage],
    *,
    model: str | None = None,
    user_id: str | None = None,
    **params: Any,
) -> str:
    """Return the full text of one non-streamed completion."""
    with _translate_errors():
        response = await litellm.acompletion(
            model=_model(model or settings.LLM_CHAT_MODEL),
            messages=messages,
            **_common(user_id),
            **params,
        )
    return response.choices[0].message.content or ""


async def embed(texts: list[str], *, user_id: str | None = None) -> list[list[float]]:
    """Embed `texts` with `LLM_EMBEDDING_MODEL`, one vector per text, in order."""
    with _translate_errors():
        response = await litellm.aembedding(
            model=_model(settings.LLM_EMBEDDING_MODEL), input=texts, **_common(user_id)
        )
    return [item["embedding"] for item in response.data]


async def list_models() -> list[str]:
    """Models users may chat with: the proxy's list (cached), filtered by LLM_ALLOWED_MODELS.

    In direct mode there is nothing to ask, so the allow-list (or the default model) is it.
    """
    allowed = settings.LLM_ALLOWED_MODELS
    if not settings.LLM_API_BASE:
        return allowed or [settings.LLM_CHAT_MODEL]
    if cached := await redis_client.get(MODELS_CACHE_KEY):
        models: list[str] = json.loads(cached)
    else:
        models = await _fetch_proxy_models()
        await redis_client.set(MODELS_CACHE_KEY, json.dumps(models), ex=MODELS_CACHE_SECONDS)
    if allowed:
        return [m for m in models if m in allowed]
    not_chat = {settings.LLM_EMBEDDING_MODEL, settings.RERANK_MODEL}
    return [m for m in models if m not in not_chat]


async def _fetch_proxy_models() -> list[str]:
    headers = {"Authorization": f"Bearer {settings.LLM_API_KEY}"} if settings.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=MODELS_TIMEOUT_SECONDS) as client:
            response = await client.get(f"{settings.LLM_API_BASE}/v1/models", headers=headers)
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise BadGateway(f"The LLM proxy answered {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        raise ServiceUnavailable("The LLM proxy is unreachable") from exc
    return sorted(model["id"] for model in response.json()["data"])


def count_tokens(messages: list[ChatMessage], *, model: str | None = None) -> int:
    """Token count of `messages` for `model`, or an estimate (~4 characters per token)."""
    try:
        return litellm.token_counter(model=model or settings.LLM_CHAT_MODEL, messages=messages)
    except Exception:
        return sum(len(str(m.get("content") or "")) for m in messages) // 4


def context_window(model: str | None = None) -> int:
    """Max input tokens of `model`. Proxy aliases may be unknown: then LLM_CONTEXT_WINDOW."""
    try:
        info = litellm.get_model_info(model or settings.LLM_CHAT_MODEL)
    except Exception:
        return settings.LLM_CONTEXT_WINDOW
    return info.get("max_input_tokens") or settings.LLM_CONTEXT_WINDOW
