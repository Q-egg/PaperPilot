"""DeepSeek via the configured OpenAI-compatible chat endpoint."""
import base64
import logging
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from openai import APIError

from research_core.common.file_utils import get_image_mime_type
from research_core.llm.model_config import TEXT_MODEL, model_endpoint, provider_configuration
from research_core.llm.providers.openai_compatible import compatible_client
from research_core.runtime.billing import TextEstimate, provider_name
from research_core.runtime.reliability import (
    GatewayError,
    approved_backup,
    call,
    current_scope,
    degrade,
    request_timeout,
)
from research_core.runtime.runtime_store import safe_label

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_deepseek_client():
    return compatible_client(*model_endpoint(), retries=0)


def image_part(data: bytes, mime: str):
    if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        raise ValueError(f"Unsupported input image type: {mime}")
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def file_image(path):
    return image_part(Path(path).read_bytes(), get_image_mime_type(str(path), default=""))


def _complete(client, model, messages, params, *, operation="chat", validate=None, output_limit=None):
    quote = TextEstimate.for_request(model, messages) if current_scope() else None
    if quote and output_limit:
        quote = replace(quote, output_tokens=min(quote.output_tokens, output_limit))

    def invoke():
        options = dict(params)
        if quote:
            options.update(timeout=request_timeout(240), max_tokens=quote.output_tokens)
        response = client.chat.completions.create(
            model=model, messages=messages, extra_body={"enable_thinking": False}, **options,
        )
        choice = response.choices[0] if getattr(response, "choices", None) else None
        if not choice or choice.finish_reason not in (None, "stop") or not choice.message.content:
            if not quote:
                raise ValueError("DeepSeek returned empty or incomplete content.")
            failure = GatewayError("invalid_output" if validate is not None else "invalid_response")
            failure.usage = getattr(response, "usage", None)
            raise failure
        if validate is not None:
            try:
                parsed = validate(choice.message.content)
            except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
                failure = GatewayError("invalid_output")
                failure.usage = getattr(response, "usage", None)
                raise failure from None
            return response, parsed
        return response

    def measure(outcome):
        # Only a successful structured attempt pairs the SDK response with a parsed value.
        return quote.measure(outcome[0] if isinstance(outcome, tuple) else outcome)

    if not quote:
        return invoke()
    return call(
        "model", provider_name(model_endpoint()[0]), operation, invoke, model=model,
        estimated_cost=quote.cost(quote.input_tokens, quote.output_tokens),
        tokens=quote.input_tokens + quote.output_tokens, measure=measure,
    )


def structured_call(model, operation, system, data, validate, limit):
    """Validate inside the single retry boundary, preserving provider usage on errors."""
    if current_scope() is None:
        raise RuntimeError("structured calls require an execution scope")
    try:
        client = get_deepseek_client()
    except ValueError:
        raise GatewayError("authentication") from None
    messages = [{"role": "system", "content": system}, {"role": "user", "content": data}]
    _, parsed = _complete(client, model, messages, {"temperature": 0}, operation=operation,
                          validate=validate, output_limit=limit)
    return parsed


def chat(content, model_name=TEXT_MODEL, system_prompt=None, temperature=None):
    with provider_configuration(in_workflow=current_scope() is not None):
        client = get_deepseek_client()
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": content})
    params = {} if temperature is None else {"temperature": temperature}
    try:
        response = _complete(client, model_name, messages, params)
    except GatewayError as exc:
        if exc.code not in {"unavailable", "timeout", "throttled", "circuit_open", "budget"}:
            raise
        backup = approved_backup(model_name)
        if not backup:
            degrade(exc.code, "model", "pause")
            raise
        # Same endpoint and credentials. Never route private research via an unapproved model.
        degrade(exc.code, "model", "approved_backup")
        try:
            response = _complete(client, backup, messages, params)
        except GatewayError as failure:
            degrade(failure.code, "model", "pause")
            raise
        model_name = backup
    except APIError as exc:
        status = getattr(exc, "status_code", None) or type(exc).__name__
        raise RuntimeError(f"DeepSeek {safe_label(model_name)}: {status}") from None
    usage = getattr(response, "usage", None)
    tokens = {k: getattr(usage, k, 0) or 0 for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    log.info("model=%s usage=%s", safe_label(model_name), tokens)
    return response.choices[0].message.content, tokens
