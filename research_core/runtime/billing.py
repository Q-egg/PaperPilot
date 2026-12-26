"""Optional operator-supplied USD pricing. No built-in assumptions about model prices."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from research_core.runtime.admission import Charge, GatewayError, config
from research_core.runtime.runtime_store import digest


def provider_name(url):
    host = urlsplit(url).hostname
    if host == "dashscope.aliyuncs.com":
        return "dashscope"
    # Preserve separate provider quotas without recording a private network name.
    return "endpoint-" + digest(host)[:12]


def _price(row, key):
    value = row.get(key)
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise GatewayError("invalid_request")
    return value


def _rates(model):
    row = config("ORCHESTRA_PRICES_JSON").get(model, {})
    if not isinstance(row, dict):
        raise GatewayError("invalid_request")
    return row


def image_price(model):
    return _price(_rates(model), "image")


def _max_tokens():
    try:
        value = int(os.getenv("ORCHESTRA_MODEL_MAX_OUTPUT") or 8192)
        if value > 0:
            return value
    except ValueError:
        pass
    raise GatewayError("invalid_request")


def _field(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


@dataclass(frozen=True)
class TextEstimate:
    input_tokens: int
    output_tokens: int
    input_rate: float | None
    output_rate: float | None

    @classmethod
    def for_request(cls, model, messages):
        rates = _rates(model)
        input_tokens = 0
        for message in messages:
            input_tokens += 32  # Conservative header allowance per message.
            content = message["content"]
            parts = content if isinstance(content, list) else [content]
            for part in parts:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    allowance = rates.get("image_tokens", 8192)
                    if type(allowance) is not int or allowance <= 0:
                        raise GatewayError("invalid_request")
                    input_tokens += allowance
                else:
                    input_tokens += len(str(part).encode("utf-8"))
        return cls(input_tokens, _max_tokens(), _price(rates, "input"), _price(rates, "output"))

    def cost(self, prompt, reply):
        if self.input_rate is None or self.output_rate is None:
            return None
        return (prompt * self.input_rate + reply * self.output_rate) / 1_000_000

    def measure(self, response):
        """Reconcile the reservation even for an error response reporting usage."""
        usage = (_field(response, "usage") or _field(_field(response, "body"), "usage"))
        # Compatible SDKs may expose only the nested "error" object as .body.
        # The provider's token usage can still be a sibling in the HTTP JSON.
        raw = _field(response, "response")
        if usage is None and raw is not None:
            usage = _field(raw.json(), "usage")
        if usage is None:
            return None
        prompt = _field(usage, "prompt_tokens")
        reply = _field(usage, "completion_tokens")
        if type(prompt) is not int or type(reply) is not int or min(prompt, reply) < 0:
            return None
        cost = self.cost(prompt, reply)
        return Charge(prompt + reply, cost or 0., "unknown" if cost is None else "measured")
