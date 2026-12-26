"""Ollama generate calls whose prompt can outgrow the server's default context.

Ollama's default context can be as small as 4096 tokens. A longer prompt is cut
silently: only the end survives, about half a context worth. These calls therefore
request the context they need and tell Ollama to refuse an oversized prompt.
"""
from __future__ import annotations

import logging
import math

import httpx

from verdikt.inference.resolver import LLMTarget, single_image_message

log = logging.getLogger(__name__)

# Contexts are requested in steps, because Ollama reloads the model on every change.
_CONTEXT_STEP = 4096
_ANSWER_TOKENS = 1024
_TOKENS_PER_IMAGE = 1024   # rough; depends on the model
_BYTES_PER_TOKEN = 3       # cautious; English is closer to 4


class ContextOverflowError(RuntimeError):
    """The prompt does not fit, even with the largest context allowed."""


def context_for(prompt: str, image_count: int = 0) -> int:
    """Estimated context for a prompt and its answer, rounded up to a full step."""
    tokens = len(prompt.encode()) / _BYTES_PER_TOKEN + image_count * _TOKENS_PER_IMAGE + _ANSWER_TOKENS
    return math.ceil(tokens / _CONTEXT_STEP) * _CONTEXT_STEP


def generate(
    target: LLMTarget,
    prompt: str,
    images_b64: list[str] | None = None,
    *,
    max_context: int,
    timeout: float,
    min_context: int = 0,
) -> tuple[dict, int]:
    """Call /api/generate for JSON output. Returns (response body, context used).

    Pass the context of the previous call as min_context to avoid model reloads.
    Raises ContextOverflowError if Ollama refuses the prompt even at max_context.
    """
    payload: dict = {"model": target.model, "prompt": prompt, "format": "json", "stream": False, "truncate": False}
    if images_b64:
        payload["images"] = images_b64
    headers = {"Authorization": f"Bearer {target.api_key}"} if target.api_key else {}

    context = min(max(context_for(prompt, len(images_b64 or [])), min_context), max_context)
    while True:
        try:
            response = httpx.post(
                f"{target.base_url}/api/generate",
                json={**payload, "options": {"num_ctx": context}},
                headers=headers,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            raise RuntimeError(
                f"Ollama did not answer within {timeout:.0f} seconds. "
                "Use a smaller model or raise the Ollama timeout in the server configuration."
            ) from exc
        if response.status_code == 400 and "only supports one image" in response.text.lower():
            raise RuntimeError(single_image_message(target.model))
        if not _is_overflow(response):
            response.raise_for_status()
            return response.json(), context
        if context >= max_context:
            raise ContextOverflowError(
                f"The prompt is too long for model '{target.model}' with a context of up to {max_context} tokens. "
                "Choose a model with a longer context or raise VERDIKT_INFERENCE__OLLAMA_MAX_CONTEXT."
            )
        log.info("ollama: prompt did not fit %d tokens, retrying with %d", context, max_context)
        context = max_context


def _is_overflow(response: httpx.Response) -> bool:
    if response.status_code not in (400, 413):
        return False
    text = response.text.lower()
    return "context" in text and ("exceed" in text or "longer than" in text)
