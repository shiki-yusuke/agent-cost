"""GPT-5.6 Terra / Luna price cut of 2026-07-30 and per-period credits.

Spec: docs/spec/I-2026-12-31-gpt-5-6-price-cut/spec.md (TEST-01 to TEST-05).
Prices: the API changelog's Jul 30 entry and the Codex rate card, retrieved
2026-12-31. Synthetic data only.
"""

import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from importlib import resources

import pytest

from agent_cost import cli
from agent_cost.aggregate import price_fact
from agent_cost.facts import Fact
from agent_cost.rates import RatesValidationError, load_rates

BEFORE, AT_CUT = "2026-07-29T23:59:59.999999+00:00", "2026-07-30T00:00:00+00:00"
KINDS = ("input_nocache", "cache_read", "output")
OLD = {"gpt-5.6-terra": (("2.50", "0.25", "15"), ("62.5", "6.25", "375")),
       "gpt-5.6-luna": (("1", "0.10", "6"), ("25", "2.5", "150"))}
NEW = {"gpt-5.6-terra": (("2", "0.20", "12"), ("50", "5", "300")),
       "gpt-5.6-luna": (("0.20", "0.02", "1.20"), ("5", "0.5", "30"))}


def _fact(model, kind, at):
    return Fact(datetime.fromisoformat(at), "codex", "s", model, model, kind, 1_000_000, "normal")


def _bundled():
    return json.loads(resources.files("agent_cost").joinpath("rates.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("model", sorted(OLD))
@pytest.mark.parametrize("at,table", [(BEFORE, OLD), (AT_CUT, NEW), ("2026-11-20T00:00:00+00:00", NEW)],
                         ids=["test_02_before", "test_01_at_cut", "test_01_later"])
def test_01_02_price_depends_on_the_day_of_use(model, at, table):
    catalog = load_rates()
    usd, credits = table[model]
    for kind, cost, credit in zip(KINDS, usd, credits):
        assert price_fact(catalog, _fact(model, kind, at)) == (Decimal(cost), "priced", Decimal(credit))
        assert Decimal(credit) * catalog.usd_per_credit == Decimal(cost)


def test_03_only_terra_and_luna_carry_period_credits():
    catalog = load_rates()
    with_credits = {k for k, e in catalog.models.items() if any(p.credits_per_mtok for p in e.rates)}
    assert with_credits == set(OLD)
    for model in OLD:
        assert [p.credits_per_mtok is None for p in catalog.models[model].rates] == [True, False]
    sol = (Decimal("5"), "priced", Decimal("125"))
    assert price_fact(catalog, _fact("gpt-5.6-sol", "input_nocache", AT_CUT)) == sol


@pytest.mark.parametrize("schema_version", ["1", "2", "3"])
def test_04_older_schema_versions_reject_period_credits(tmp_path, schema_version):
    data = _bundled()
    data["models"] = [m for m in data["models"] if m["model_key"] in OLD]
    data["schema_version"] = schema_version
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RatesValidationError, match='requires schema_version "4"'):
        load_rates(path)


@pytest.mark.parametrize("credits", [
    None, [], {}, {"input_nocache": "1"},
    {"input_nocache": "1", "cache_read": "1", "cache_write_5m": None, "cache_write_1h": None, "outputs": "1"},
    {"input_nocache": "-1", "cache_read": "1", "cache_write_5m": None, "cache_write_1h": None, "output": "1"},
    {"input_nocache": 1.5, "cache_read": "1", "cache_write_5m": None, "cache_write_1h": None, "output": "1"},
    {"input_nocache": "NaN", "cache_read": "1", "cache_write_5m": None, "cache_write_1h": None, "output": "1"},
    {"input_nocache": "Infinity", "cache_read": "1", "cache_write_5m": None, "cache_write_1h": None, "output": "1"},
], ids=["null", "list", "empty", "partial", "misspelled", "negative", "number", "nan", "infinity"])
def test_04_malformed_period_credits_are_rejected(tmp_path, credits):
    data = _bundled()
    model = next(m for m in data["models"] if m["model_key"] == "gpt-5.6-terra")
    model["rates"][1]["credits_per_mtok"] = credits
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RatesValidationError, match="credits_per_mtok"):
        load_rates(path)


def test_04_unknown_period_key_is_rejected_in_schema_4(tmp_path):
    data = _bundled()
    period = next(m for m in data["models"] if m["model_key"] == "gpt-5.6-terra")["rates"][1]
    period["credit_per_mtok"] = period.pop("credits_per_mtok")
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RatesValidationError, match="unknown keys"):
        load_rates(path)


def test_04_schema_4_rejects_a_numeric_fast_multiplier(tmp_path):
    data = _bundled()
    data["models"][0]["fast_multiplier"] = 2.5
    path = tmp_path / "rates.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RatesValidationError, match="must be a decimal string"):
        load_rates(path)


def test_05_report_export_and_measure_agree_across_the_cut(tmp_path, monkeypatch, capsys):
    events = [
        {"type": "event_msg", "timestamp": at, "payload": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": n * 1_000_000, "cached_input_tokens": 0, "output_tokens": 0}}}}
        for n, at in enumerate(("2026-07-29T12:00:00Z", "2026-07-30T12:00:00Z"), start=1)
    ]
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
    with sqlite3.connect(tmp_path / "state_5.sqlite") as conn:
        conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, model TEXT, rollout_path TEXT, tokens_used INTEGER)")
        conn.execute("INSERT INTO threads VALUES (?, ?, ?, ?)", ("t1", "gpt-5.6-terra", rollout.name, 2_000_000))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_HOME", str(tmp_path / "no-claude"))
    monkeypatch.setenv("AGENT_COST_CONFIG", str(tmp_path / "absent.json"))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "plan_schema_version": "1", "plan_id": "bp-test", "nonce": "0123456789abcdef0123456789abcdef",
        "applies_to": {"agent": "claude", "scope": "seat"}, "basis": "agent-cost-list-price",
        "periods": [
            {"period_id": "p1", "effective_from": "2026-07-01T00:00:00+00:00", "window_subscription_usd": "10",
             "allowance_usd": "50", "overage": {"type": "charge_multiplier", "value": "0.5"}},
            {"period_id": "end", "effective_from": "2026-08-01T00:00:00+00:00", "terminates": True}]}),
        encoding="utf-8")
    plan.chmod(0o600)

    def run(*argv):
        assert cli.main(list(argv)) == 0
        return capsys.readouterr().out

    # $2.50 / 62.5 credits before the cut plus $2.00 / 50 credits after it.
    window = ("--since", "2026-07-01T00:00:00Z", "--until", "2026-08-01T00:00:00Z")
    for extra in ((), ("--billing-plan", str(plan))):
        rows = json.loads(run("report", "--format", "json", *window, *extra))["rows"]
        assert (sum(r["estimated_cost_usd"] for r in rows), sum(r["credits"] for r in rows)) == (4.5, 112.5)
    totals = json.loads(run("measure", "--agent", "codex", "--session-id", "t1"))["total"]["totals"]
    assert (totals["estimated_cost_usd"], totals["credits"]) == (4.5, 112.5)
    exported = [json.loads(line) for line in run("export", "--agent", "codex").splitlines()]
    assert sum(f["tokens"] for f in exported) == 2_000_000
