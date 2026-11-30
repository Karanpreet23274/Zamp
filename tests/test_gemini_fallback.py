"""Gemini model fallback, tested with a fake client (no network, no quota)."""
import json
import types as pytypes

import pytest
from google.genai import errors

from tests.conftest import ROOT

pytestmark = pytest.mark.anyio
TRUTH = json.loads((ROOT / "data" / "samples" / "manifest.json").read_text(encoding="utf-8"))[0]["ground_truth"]


def make_extractor(behaviour):
    """behaviour: dict model -> list of outcomes ('ok' or an exception), consumed per call."""
    from app.extract import GeminiExtractor
    from app.schemas import InvoiceExtraction

    ex = GeminiExtractor.__new__(GeminiExtractor)
    ex.models = ["primary", "backup-1", "backup-2"]
    ex.model = "primary"
    ex.thinking_level = "LOW"
    ex.PAUSE_BETWEEN_ROUNDS_S = 0
    calls = []

    async def generate_content(model, contents, config):
        calls.append(model)
        outcome = behaviour[model].pop(0) if behaviour[model] else "ok"
        if outcome != "ok":
            raise outcome
        parsed = InvoiceExtraction.model_validate(TRUTH)
        return pytypes.SimpleNamespace(parsed=parsed, text=None, usage_metadata=None)

    ex.client = pytypes.SimpleNamespace(aio=pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content=generate_content)))
    return ex, calls


def overloaded():
    return errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})


def quota():
    return errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})


async def test_falls_back_to_next_model_on_overload_and_quota():
    ex, calls = make_extractor({"primary": [overloaded()], "backup-1": [quota()], "backup-2": []})
    result, meta = await ex.extract(b"%PDF-", "application/pdf", "x")
    assert result.vendor_name == TRUTH["vendor_name"]
    assert calls == ["primary", "backup-1", "backup-2"] and meta["model"] == "backup-2" and meta["attempts"] == 3


async def test_second_round_after_all_models_fail_once():
    ex, calls = make_extractor({"primary": [overloaded(), "ok"], "backup-1": [overloaded()], "backup-2": [overloaded()]})
    _, meta = await ex.extract(b"%PDF-", "application/pdf", "x")
    assert calls == ["primary", "backup-1", "backup-2", "primary"] and meta["model"] == "primary"


async def test_gives_clear_error_when_everything_is_down():
    from app.extract import ExtractionError

    ex, _ = make_extractor({m: [overloaded()] * 5 for m in ("primary", "backup-1", "backup-2")})
    with pytest.raises(ExtractionError, match="temporarily unavailable"):
        await ex.extract(b"%PDF-", "application/pdf", "x")


async def test_bad_api_key_is_not_retried_across_models():
    from app.extract import ExtractionError

    bad_key = errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid", "status": "INVALID_ARGUMENT"}})
    ex, calls = make_extractor({"primary": [bad_key], "backup-1": [], "backup-2": []})
    with pytest.raises(ExtractionError, match="API key"):
        await ex.extract(b"%PDF-", "application/pdf", "x")
    assert calls == ["primary"]
