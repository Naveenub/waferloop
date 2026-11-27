"""Model gateway client. Talks to the LiteLLM proxy (OpenAI-compatible); stdlib only.

Usage: LLMFixer(gateway_complete())  -- base URL and key come from WL_GATEWAY_URL / WL_GATEWAY_KEY.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable

DEFAULT_URL = "http://localhost:4000"
DEFAULT_MODEL = "wl-coder"


def gateway_complete(
    base_url: str | None = None,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    timeout: float = 120.0,
) -> Callable[[str], str]:
    url = (base_url or os.environ.get("WL_GATEWAY_URL", DEFAULT_URL)).rstrip("/")
    key = api_key or os.environ.get("WL_GATEWAY_KEY", "")

    def complete(prompt: str) -> str:
        body = json.dumps(
            {"model": model, "temperature": 0, "messages": [{"role": "user", "content": prompt}]}
        ).encode()
        req = urllib.request.Request(
            f"{url}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return json.load(r)["choices"][0]["message"]["content"]

    return complete
