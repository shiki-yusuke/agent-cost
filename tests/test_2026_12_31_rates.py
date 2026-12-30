"""Acceptance tests for claude-opus-5-6 / claude-sonnet-5-6 / gpt-6.3-astra
(catalog_version 2026-12-31); synthetic data only.

Sources (retrieved 2026-12-31): platform.claude.com pricing and release notes
(December 21, 2026), developers.openai.com model page and changelog (Dec 11),
help.openai.com Enterprise and Edu rate card.
"""
import json
from datetime import datetime
from decimal import Decimal

import pytest

from agent_cost.aggregate import price_fact
from agent_cost.facts import Fact, normalize_model_key
from agent_cost.rates import load_rates
from agent_cost.readers.codex import parse_rollout_facts

KINDS = ("input_nocache", "cache_read", "cache_write_5m", "cache_write_1h", "output")
# model: (agent, launch date, last second before launch, USD per KINDS, fast multiplier)
EXPECTED = {
    "claude-opus-5-6": ("claude", "2026-12-21", "2026-12-20T23:59:59+00:00", ("4", "0.20", "5", "8", "20"), 2),
    "claude-sonnet-5-6": ("claude", "2026-12-21", "2026-12-20T23:59:59+00:00", ("2", "0.10", "2.50", "4", "10"), 1),
    "gpt-6.3-astra": ("codex", "2026-12-11", "2026-12-10T23:59:59+00:00", ("8", "0.40", None, None, "40"), 2),
}
ASTRA = "gpt-6.3-astra"
SESSION = "synthetic-astra-6-3"


def _fact(model, kind="output", mode="normal", at="2026-12-31T00:00:00+00:00", agent=None):
    agent = agent or ("claude" if model.startswith("claude") else "codex")
    return Fact(datetime.fromisoformat(at), agent, SESSION, model, normalize_model_key(model), kind, 1_000_000, mode)


@pytest.mark.parametrize("model", EXPECTED)
def test_official_values_from_release_date(model):
    _agent, launch, before, usd, fast = EXPECTED[model]
    catalog = load_rates()
    entry = catalog.models[model]
    assert [r.rate_id for r in entry.rates] == [f"{model}-launch-{launch}"]
    assert entry.fast_multiplier == fast
    for kind, value in zip(KINDS, usd):
        cost, status, _ = price_fact(catalog, _fact(model, kind, at=f"{launch}T00:00:00+00:00"))
        expected = (None, "unpriced") if value is None else (Decimal(value), "priced")
        assert (cost, status) == expected, kind
        assert price_fact(catalog, _fact(model, kind, at=before)) == (None, "unpriced", None)
    assert price_fact(catalog, _fact(model, mode="fast"))[0] == Decimal(usd[-1]) * fast


def test_separate_entries_never_aliases():
    catalog = load_rates()
    for model in EXPECTED:
        assert catalog.models[model].aliases == ()
        assert all(model not in other.aliases for other in catalog.models.values())


def test_astra_credits_match_usd():
    catalog = load_rates()
    for kind, credits in (("input_nocache", 200), ("cache_read", 10), ("output", 1000)):
        cost, _, actual = price_fact(catalog, _fact(ASTRA, kind))
        assert actual == credits
        assert actual * Decimal(catalog.usd_per_credit) == cost


@pytest.mark.parametrize("fact", [
    _fact(ASTRA, mode="unknown"),
    _fact(ASTRA, agent="claude"),
    _fact(ASTRA + "-2026-12-11"),
    _fact(ASTRA + "-fast"),
])
def test_astra_is_priced_only_for_exact_codex_id_and_known_mode(fact):
    assert price_fact(load_rates(), fact) == (None, "unpriced", None)


def _event(kind, **payload):
    return {"type": "event_msg", "timestamp": "2026-12-15T03:00:00Z", "payload": {"type": kind, **payload}}


def _turn(turn, n, model, tier):
    settings = {"model": model, "model_provider_id": "openai",
                "collaboration_mode": {"mode": "default", "settings": {"model": model}}}
    if tier is not None:
        settings["service_tier"] = tier
    return [
        _event("thread_settings_applied", thread_id=SESSION, thread_settings=settings),
        _event("task_started", turn_id=turn),
        {"type": "turn_context", "payload": {"turn_id": turn, "model": model}},
        _event("token_count", info={"total_token_usage": {
            "input_tokens": n * 1_000_000, "cached_input_tokens": 0, "output_tokens": 0}}),
        _event("task_complete", turn_id=turn),
    ]


def test_reader_takes_the_conservative_path_for_6_3_astra(tmp_path):
    # The DB only knows the final model; Astra turns must still be attributed
    # per turn, and a turn without a service tier must stay unpriced.
    events = (_turn("1", 1, ASTRA, "default") + _turn("2", 2, ASTRA, "priority")
              + _turn("3", 3, ASTRA, None) + _turn("4", 4, "gpt-6.2-sol", "default"))
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    facts, _, _ = parse_rollout_facts(path, model_raw="gpt-6.2-sol", session_id=SESSION)
    assert [(f.model_raw, f.mode) for f in facts] == [
        (ASTRA, "normal"), (ASTRA, "fast"), (ASTRA, "unknown"), ("gpt-6.2-sol", "normal")]
    assert [price_fact(load_rates(), f)[0] for f in facts] == [8, 16, None, 2]
