"""Thin wrapper around the Gemini API returning validated Pydantic objects."""
from __future__ import annotations

import time
from typing import TypeVar

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from .config import gemini_key, gemini_model

T = TypeVar("T", bound=BaseModel)
_RETRYABLE = {429, 500, 502, 503, 504}
_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=gemini_key())
    return _client


def generate_structured(prompt: str, schema: type[T], system: str | None = None,
                        temperature: float = 0.2, retries: int = 4) -> T:
    config = types.GenerateContentConfig(
        system_instruction=system,
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=schema,
    )
    for attempt in range(retries):
        try:
            resp = _get_client().models.generate_content(
                model=gemini_model(), contents=prompt, config=config)
            if isinstance(resp.parsed, schema):
                return resp.parsed
            return schema.model_validate_json(resp.text or "")
        except errors.APIError as e:
            if e.code not in _RETRYABLE or attempt == retries - 1:
                raise
            wait = 5 * 2 ** attempt
            print(f"[gemini] error {e.code}, retrying in {wait}s...")
            time.sleep(wait)
    raise RuntimeError("unreachable")
