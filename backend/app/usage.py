from __future__ import annotations

import os
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any


def _value(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _token_count(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _pricing_config() -> dict[str, Any] | None:
    model = os.getenv("OPENAI_PRICING_MODEL", "").strip()
    source = os.getenv("OPENAI_PRICING_SOURCE", "").strip()
    effective_date = os.getenv("OPENAI_PRICING_EFFECTIVE_DATE", "").strip()
    try:
        date.fromisoformat(effective_date)
        input_rate = Decimal(os.getenv("OPENAI_INPUT_PRICE_PER_MILLION_TOKENS", ""))
        output_rate = Decimal(os.getenv("OPENAI_OUTPUT_PRICE_PER_MILLION_TOKENS", ""))
        cached_rate_text = os.getenv("OPENAI_CACHED_INPUT_PRICE_PER_MILLION_TOKENS", "").strip()
        cached_rate = Decimal(cached_rate_text) if cached_rate_text else None
    except (InvalidOperation, ValueError):
        return None
    rates = [input_rate, output_rate] + ([cached_rate] if cached_rate is not None else [])
    if not model or not source or not effective_date or any(not rate.is_finite() or rate < 0 for rate in rates):
        return None
    return {
        "model": model,
        "source": source,
        "effective_date": effective_date,
        "input_rate": input_rate,
        "output_rate": output_rate,
        "cached_rate": cached_rate,
    }


def record_provider_attempt(response: Any, requested_model: str, attempt: int) -> dict[str, Any]:
    """Capture provider usage before parsing output, including malformed output attempts."""
    actual_model = _value(response, "model") or requested_model
    usage = _value(response, "usage")
    if usage is None:
        provider_response = _value(response, "response")
        try:
            body = provider_response.json() if provider_response is not None else None
        except Exception:
            body = None
        if isinstance(body, dict):
            usage = body.get("usage")
            actual_model = body.get("model") or actual_model
    input_tokens = _token_count(_value(usage, "input_tokens"))
    output_tokens = _token_count(_value(usage, "output_tokens"))
    total_tokens = _token_count(_value(usage, "total_tokens"))
    input_details = _value(usage, "input_tokens_details")
    cached_tokens = _token_count(_value(input_details, "cached_tokens"))
    output_details = _value(usage, "output_tokens_details")
    reasoning_tokens = _token_count(_value(output_details, "reasoning_tokens"))
    record: dict[str, Any] = {
        "attempt": attempt,
        "provider": "openai",
        "billing_tier": "unknown",
        "model": str(actual_model),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cached_input_tokens": cached_tokens,
        "reasoning_tokens": reasoning_tokens,
        "usage_available": any(value is not None for value in (input_tokens, output_tokens, total_tokens)),
        "usage_complete": all(value is not None for value in (input_tokens, output_tokens, total_tokens)),
        "estimated_cost_usd": None,
        "pricing_model": None,
        "pricing_source": None,
        "pricing_effective_date": None,
        "input_price_per_million": None,
        "output_price_per_million": None,
        "cached_input_price_per_million": None,
        "cost_status": "unavailable",
    }
    config = _pricing_config()
    if config is None or str(actual_model) != config["model"] or not record["usage_complete"]:
        return record
    if cached_tokens is None or cached_tokens > input_tokens:
        return record
    cached_rate = config["cached_rate"]
    if cached_tokens and cached_rate is None:
        return record
    cost = (
        Decimal(input_tokens - cached_tokens) * config["input_rate"]
        + Decimal(cached_tokens) * (cached_rate or config["input_rate"])
        + Decimal(output_tokens) * config["output_rate"]
    ) / Decimal(1_000_000)
    record.update({
        "estimated_cost_usd": format(cost, "f"),
        "pricing_model": config["model"],
        "pricing_source": config["source"],
        "pricing_effective_date": config["effective_date"],
        "input_price_per_million": format(config["input_rate"], "f"),
        "output_price_per_million": format(config["output_rate"], "f"),
        "cached_input_price_per_million": format(cached_rate, "f") if cached_rate is not None else None,
        "cost_status": "estimated",
    })
    return record


def _gemini_token_count(usage: Any, name: str) -> int | None:
    # google-genai exposes snake_case attributes; tolerate REST-style camelCase
    # dictionaries as well so tests and recorded responses share one mapping.
    camel = "".join(part.capitalize() if index else part for index, part in enumerate(name.split("_")))
    camel = camel.split("_")[0] + "".join(part.title() for part in camel.split("_")[1:])
    return _token_count(_value(usage, name, _value(usage, camel)))


def _gemini_paid_config() -> dict[str, Any] | None:
    model = os.getenv("GEMINI_PRICING_MODEL", "").strip()
    source = os.getenv("GEMINI_PRICING_SOURCE", "").strip()
    effective_date = os.getenv("GEMINI_PRICING_EFFECTIVE_DATE", "").strip()
    try:
        date.fromisoformat(effective_date)
        input_rate = Decimal(os.getenv("GEMINI_INPUT_PRICE_PER_MILLION_TOKENS", ""))
        output_rate = Decimal(os.getenv("GEMINI_OUTPUT_PRICE_PER_MILLION_TOKENS", ""))
        cached_text = os.getenv("GEMINI_CACHED_INPUT_PRICE_PER_MILLION_TOKENS", "").strip()
        cached_rate = Decimal(cached_text) if cached_text else None
    except (InvalidOperation, ValueError):
        return None
    rates = [input_rate, output_rate] + ([cached_rate] if cached_rate is not None else [])
    if not model or not source or not effective_date or any(not value.is_finite() or value < 0 for value in rates):
        return None
    return {"model": model, "source": source, "effective_date": effective_date,
            "input_rate": input_rate, "output_rate": output_rate, "cached_rate": cached_rate}


def record_gemini_attempt(
    response: Any, requested_model: str, attempt: int, *, billing_tier: str,
) -> dict[str, Any]:
    """Map Gemini usageMetadata exactly and label free-tier vs paid estimates."""
    actual_model = _value(response, "model") or requested_model
    usage = _value(response, "usage_metadata", _value(response, "usageMetadata"))
    input_tokens = _gemini_token_count(usage, "prompt_token_count")
    candidate_tokens = _gemini_token_count(usage, "candidates_token_count")
    thought_tokens = _gemini_token_count(usage, "thoughts_token_count")
    total_tokens = _gemini_token_count(usage, "total_token_count")
    # Gemini total_token_count is authoritative and includes any thinking tokens.
    output_tokens = max(0, total_tokens - input_tokens) if total_tokens is not None and input_tokens is not None else None
    if output_tokens is None and candidate_tokens is not None:
        output_tokens = candidate_tokens + (thought_tokens or 0)
        if input_tokens is not None:
            total_tokens = input_tokens + output_tokens
    cached_tokens = _gemini_token_count(usage, "cached_content_token_count")
    record: dict[str, Any] = {
        "attempt": attempt, "provider": "gemini", "billing_tier": billing_tier,
        "model": str(actual_model), "input_tokens": input_tokens,
        "output_tokens": output_tokens, "total_tokens": total_tokens,
        "cached_input_tokens": cached_tokens, "reasoning_tokens": thought_tokens,
        "usage_available": any(value is not None for value in (input_tokens, output_tokens, total_tokens)),
        "usage_complete": all(value is not None for value in (input_tokens, output_tokens, total_tokens)),
        "estimated_cost_usd": None, "pricing_model": None, "pricing_source": None,
        "pricing_effective_date": None, "input_price_per_million": None,
        "output_price_per_million": None, "cached_input_price_per_million": None,
        "cost_status": "unavailable",
    }
    if billing_tier == "free":
        # This is the selected Free-tier account mode, not a billing-plan API
        # assertion. Google project billing status must be checked in AI Studio.
        record.update({"estimated_cost_usd": "0", "cost_status": "free_tier"})
        return record
    config = _gemini_paid_config()
    if config is None or str(actual_model) != config["model"] or not record["usage_complete"]:
        return record
    if cached_tokens is None or cached_tokens > input_tokens:
        return record
    cached_rate = config["cached_rate"]
    if cached_tokens and cached_rate is None:
        return record
    cost = (Decimal(input_tokens - cached_tokens) * config["input_rate"]
            + Decimal(cached_tokens) * (cached_rate or config["input_rate"])
            + Decimal(output_tokens) * config["output_rate"]) / Decimal(1_000_000)
    record.update({
        "estimated_cost_usd": format(cost, "f"), "cost_status": "estimated",
        "pricing_model": config["model"], "pricing_source": config["source"],
        "pricing_effective_date": config["effective_date"],
        "input_price_per_million": format(config["input_rate"], "f"),
        "output_price_per_million": format(config["output_rate"], "f"),
        "cached_input_price_per_million": format(cached_rate, "f") if cached_rate is not None else None,
    })
    return record


def unavailable_attempt(
    model: str, attempt: int, *, provider: str = "openai", billing_tier: str = "unknown",
) -> dict[str, Any]:
    return {
        "attempt": attempt, "provider": provider, "billing_tier": billing_tier,
        "model": model, "input_tokens": None,
        "output_tokens": None, "total_tokens": None, "cached_input_tokens": None,
        "reasoning_tokens": None,
        "usage_available": False, "usage_complete": False, "estimated_cost_usd": None,
        "pricing_model": None, "pricing_source": None, "pricing_effective_date": None,
        "input_price_per_million": None, "output_price_per_million": None,
        "cached_input_price_per_million": None,
        "cost_status": "unavailable",
    }


def summarize_usage(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    models = sorted({str(item["model"]) for item in attempts if item.get("model")})
    any_usage = any(item.get("usage_available") for item in attempts)
    complete_usage = bool(attempts) and all(item.get("usage_complete") for item in attempts)
    usage_status = "complete" if complete_usage else ("partial" if any_usage else "unavailable")

    def total(field: str) -> int | None:
        values = [item[field] for item in attempts if type(item.get(field)) is int]
        return sum(values) if values else None

    costs = [item.get("estimated_cost_usd") for item in attempts]
    cost_complete = bool(attempts) and all(isinstance(value, str) for value in costs)
    cost_statuses = {item.get("cost_status", "estimated" if item.get("estimated_cost_usd") is not None else "unavailable") for item in attempts}
    pricing = {
        (item.get("pricing_model"), item.get("pricing_source"), item.get("pricing_effective_date"),
         item.get("input_price_per_million"), item.get("output_price_per_million"),
         item.get("cached_input_price_per_million"))
        for item in attempts if item.get("estimated_cost_usd") is not None
    }
    pricing = next(iter(pricing)) if len(pricing) == 1 else (None, None, None, None, None, None)
    cost = sum((Decimal(value) for value in costs), Decimal(0)) if cost_complete else None
    return {
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "total_tokens": total("total_tokens"),
        "cached_input_tokens": total("cached_input_tokens"),
        "reasoning_tokens": total("reasoning_tokens"),
        "models": models,
        "provider": next(iter({item.get("provider", "openai") for item in attempts}), "unknown"),
        "billing_tier": next(iter({item.get("billing_tier", "unknown") for item in attempts}), "unknown"),
        "attempt_count": len(attempts),
        "usage_status": usage_status,
        "estimated_cost_usd": float(cost) if cost is not None else None,
        "cost_status": next(iter(cost_statuses)) if cost_complete and len(cost_statuses) == 1 else "unavailable",
        "pricing_model": pricing[0],
        "pricing_source": pricing[1],
        "pricing_effective_date": pricing[2],
        "input_price_per_million": pricing[3],
        "output_price_per_million": pricing[4],
        "cached_input_price_per_million": pricing[5],
    }
