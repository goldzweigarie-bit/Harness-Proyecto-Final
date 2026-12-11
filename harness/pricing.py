"""Milestone 7: what a run cost, from its token usage and data/pricing.json.

    cost = (input * price_in + output * price_out + cache_writes * price_cw + cache_reads * price_cr) / 1e6

`input_tokens` from the API counts only the uncached part of the prompt (see models._usage), so the
four counts never overlap. Unknown models return None: the report says "n/a" instead of guessing.
Local models (Ollama) and the oracle/null test models cost 0.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PRICING_FILE = Path(__file__).resolve().parents[1] / "data" / "pricing.json"


@lru_cache(maxsize=None)
def load(path: str = str(PRICING_FILE)) -> dict:
    return json.loads(Path(path).read_text())


def price_for(model: str, table: dict | None = None) -> dict | None:
    table = table or load()
    if model in table["models"]:
        return table["models"][model]
    if model in table.get("free", []) or any(model.startswith(p) for p in table.get("free_prefixes", [])):
        return {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
    return None


def cost_usd(model: str, usage: dict, table: dict | None = None) -> float | None:
    p = price_for(model, table)
    if p is None:
        return None
    return round((usage.get("input_tokens", 0) * p["input"] + usage.get("output_tokens", 0) * p["output"]
                  + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]
                  + usage.get("cache_read_input_tokens", 0) * p["cache_read"]) / 1e6, 6)
