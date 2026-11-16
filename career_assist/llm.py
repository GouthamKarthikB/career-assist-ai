"""Thin wrapper around the Gemini API returning validated Pydantic objects."""
from __future__ import annotations

import time
from typing import TypeVar

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from .config import gemini_key, gemini_models

T = TypeVar("T", bound=BaseModel)
_RETRYABLE = {429, 500, 502, 503, 504}
_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=gemini_key())
    return _client


_down: set[str] = set()
_SKIP_MODEL = {404, 503, 504}   # model retired / overloaded / timing out -> move on to the next model straight away


def generate_structured(prompt: str, schema: type[T], system: str | None = None,
                        temperature: float = 0.2, retries: int = 3) -> T:
    config = types.GenerateContentConfig(
        system_instruction=system,
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=schema,
        # fail fast (our own loop below handles retries / model fallback)
        http_options=types.HttpOptions(timeout=60_000, retry_options=types.HttpRetryOptions(attempts=1)),
    )
    models = [m for m in gemini_models() if m not in _down] or gemini_models()
    last: Exception | None = None
    for model in models:
        for attempt in range(retries):
            try:
                resp = _get_client().models.generate_content(model=model, contents=prompt, config=config)
                if isinstance(resp.parsed, schema):
                    return resp.parsed
                return schema.model_validate_json(resp.text or "")
            except errors.APIError as e:
                last = e
                daily_quota = e.code == 429   # any rate limit: move on to the next model instead of waiting
                if (e.code in _SKIP_MODEL or daily_quota) and model != models[-1]:
                    _down.add(model)   # don't keep waiting on it for the rest of this run
                    why = "rate-limited / quota used up" if daily_quota else f"unavailable ({e.code})"
                    print(f"[gemini] {model} {why}, trying {models[models.index(model) + 1]}")
                    break
                if daily_quota:
                    raise
                if e.code not in _RETRYABLE or attempt == retries - 1:
                    raise
                wait = 5 * 2 ** attempt
                print(f"[gemini] {model} error {e.code}, retrying in {wait}s...")
                time.sleep(wait)
    raise last or RuntimeError("no Gemini model configured")
