"""Model gateway client. Talks to the LiteLLM proxy (OpenAI-compatible); stdlib only.

Usage: LLMFixer(gateway_complete())  -- base URL and key come from WL_GATEWAY_URL / WL_GATEWAY_KEY.

Cost metering: pass a `CostMeter` to `gateway_complete`. Spend per call is the LiteLLM
`x-litellm-response-cost` header when the proxy sends it, else tokens x WL_PRICE_IN_PER_MTOK /
WL_PRICE_OUT_PER_MTOK. A call with neither is counted in `unpriced_calls` and adds 0.0, so a
nonzero `unpriced_calls` means `usd` is a lower bound.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable

DEFAULT_URL = "http://localhost:4000"
DEFAULT_MODEL = "wl-coder"
COST_HEADER = "x-litellm-response-cost"


def _price(var: str) -> float | None:
    try:
        v = float(os.environ[var])
    except (KeyError, ValueError):
        return None
    return v if v >= 0 else None


class CostMeter:
    """Accumulates LLM spend across `complete` calls; share one meter per eval run."""

    def __init__(self) -> None:
        self.usd = 0.0
        self.calls = 0
        self.unpriced_calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def record(self, usage: dict | None, header_cost: str | None) -> None:
        usage = usage or {}
        self.calls += 1
        t_in = int(usage.get("prompt_tokens") or 0)
        t_out = int(usage.get("completion_tokens") or 0)
        self.tokens_in += t_in
        self.tokens_out += t_out
        try:
            cost = float(header_cost) if header_cost is not None else None
        except ValueError:
            cost = None
        if cost is None or cost < 0:
            p_in, p_out = _price("WL_PRICE_IN_PER_MTOK"), _price("WL_PRICE_OUT_PER_MTOK")
            if p_in is None or p_out is None or not usage:
                self.unpriced_calls += 1
                return
            cost = (t_in * p_in + t_out * p_out) / 1_000_000
        self.usd += cost


def gateway_complete(
    base_url: str | None = None,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    timeout: float = 120.0,
    meter: CostMeter | None = None,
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
            data = json.load(r)
            if meter is not None:
                meter.record(data.get("usage"), r.headers.get(COST_HEADER))
            return data["choices"][0]["message"]["content"]
            
    return complete
