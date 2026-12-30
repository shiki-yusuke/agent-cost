"""Price facts and aggregate them into report rows.

Pricing and grouping are pure functions over a list of ``Fact`` and a
``RateCatalog`` -- they know nothing about where the facts came from, so
they're testable independently of any reader.
"""

from __future__ import annotations

import decimal
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

from .facts import Fact
from .rates import RateCatalog

GROUP_DIMENSIONS = ("month", "agent", "model", "token-kind")
_STATUS_RANK = {"unpriced": 0, "lower_bound": 1, "priced": 2}

# Codex model keys priced only through the conservative Astra reader path
# (agent_cost.readers.codex._ASTRA_MODEL_IDS): exact raw ID and a known mode.
_STRICT_CODEX_MODEL_KEYS = frozenset({"gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra"})

# Working precision for price_fact's multiplications (see there).
_PRICE_PREC = 100


def price_fact(catalog: RateCatalog, fact: Fact) -> Tuple[Optional[Decimal], str, Optional[Decimal]]:
    """Price one fact. Returns ``(estimated_cost_usd, pricing_status, credits)``.

    ``cache_write_unknown`` (a cache write whose TTL couldn't be
    determined) is priced at the 5-minute rate as a *lower bound* --
    never at the more expensive 1-hour rate -- and flagged accordingly.
    An unrecognized model or an unpriced token kind for an otherwise-known
    model both return ``(None, "unpriced", None)`` rather than a guess.

    For a period with ``prompt_tiers``, the fact is priced at the tier with
    the largest ``prompt_tokens_over`` its ``prompt_tokens`` exceeds (the
    base values when none). A fact whose ``prompt_tokens`` is unknown is
    priced at the base values -- the cheapest tier -- as a lower bound.

    A ``fast`` fact covered by a catalog promotion for its agent uses
    ``min(model fast_multiplier, promotion fast_multiplier)`` for both USD
    and credits; inside the promotion's ``[uncertain_from,
    effective_until)`` stretch it is additionally marked ``lower_bound``.
    """
    resolved_key, period = catalog.rate_for(fact.model_key, fact.occurred_at_utc)
    if resolved_key is None or period is None:
        return None, "unpriced", None

    # The verified rates of the gpt-6*-astra entries each cover only
    # their exact Codex model ID. Generic suffix normalization must not
    # implicitly price unverified snapshots, speed variants, usage from a
    # different agent, or a turn whose mode is unknown with these entries.
    if resolved_key in _STRICT_CODEX_MODEL_KEYS and (
        fact.agent != "codex" or fact.model_raw != resolved_key or fact.mode == "unknown"
    ):
        return None, "unpriced", None

    rate_field = fact.token_kind
    lower_bound = False
    if fact.token_kind == "cache_write_unknown":
        rate_field = "cache_write_5m"
        lower_bound = True

    values = period.values
    if period.prompt_tiers:
        if fact.prompt_tokens is None:
            lower_bound = True
        else:
            for tier in period.prompt_tiers:
                if fact.prompt_tokens > tier.prompt_tokens_over:
                    values = tier.values

    rate = values.get(rate_field)
    if rate is None:
        return None, "unpriced", None

    entry = catalog.models[resolved_key]
    tokens = Decimal(fact.tokens)
    multiplier = entry.fast_multiplier if fact.mode == "fast" else Decimal("1.0")
    if fact.mode == "fast":
        # A catalog promotion (schema "3") can lower the fast multiplier for
        # one agent during a window. It never raises it (min), and inside the
        # promotion's uncertain tail the result is only a lower bound.
        promo = catalog.promotion_for(fact.agent, fact.mode, fact.occurred_at_utc)
        if promo is not None:
            multiplier = min(multiplier, promo.fast_multiplier)
            if promo.is_uncertain(fact.occurred_at_utc):
                lower_bound = True
    # Multiply at high precision: the default 28 digits would round a long
    # multiplier (e.g. "0.999...9" with 29 nines) up to 1, so a lower bound
    # could exceed the exact product. ROUND_FLOOR keeps any residual rounding
    # at or below the exact value (all operands are non-negative). The
    # caller's context is copied, so its traps (billing_plan traps
    # Inexact/Rounded) still apply; prec is only ever raised. Exact results
    # -- every packaged-catalog price -- are unchanged.
    with decimal.localcontext() as ctx:
        ctx.prec = max(ctx.prec, _PRICE_PREC)
        ctx.rounding = decimal.ROUND_FLOOR
        cost = (tokens / Decimal(1_000_000)) * rate * multiplier

        credits = None
        credit_rates = entry.credits_per_mtok if period.credits_per_mtok is None else period.credits_per_mtok
        if credit_rates is not None:
            credit_rate = credit_rates.get(rate_field)
            if credit_rate is not None:
                credits = (tokens / Decimal(1_000_000)) * credit_rate * multiplier

    status = "lower_bound" if lower_bound else "priced"
    return cost, status, credits


def filter_facts(
    facts: Iterable[Fact],
    *,
    since_utc: Optional[datetime] = None,
    until_utc: Optional[datetime] = None,
    agents: Optional[set] = None,
):
    """Apply the ``[since, until)`` half-open window and an agent filter."""
    for f in facts:
        if since_utc is not None and f.occurred_at_utc < since_utc:
            continue
        if until_utc is not None and f.occurred_at_utc >= until_utc:
            continue
        if agents is not None and f.agent not in agents:
            continue
        yield f


def scope_dedup_units(
    units: Iterable,
    *,
    since_utc: Optional[datetime] = None,
    until_utc: Optional[datetime] = None,
    session_ids: Optional[set] = None,
) -> Tuple[int, int, int]:
    """Re-scope Claude's per-group dedup diagnostics to a window and/or a
    set of session ids, after the fact.

    ``units`` is duck-typed (each must have ``.occurred_at_utc``,
    ``.session_id``, ``.duplicate_rows_skipped``, ``.conflicting`` and
    ``.missing_identity``) rather than imported as
    ``readers.claude.ClaudeDedupUnit``, to avoid this module depending on
    a specific reader. Returns
    ``(duplicate_rows_skipped, conflicting_duplicate_groups,
    missing_dedup_identity_rows)`` -- the same three counters
    ``ClaudeParseResult``/``ReadResult`` expose as unscoped file-level
    totals, but summed only over units that fall inside ``[since_utc,
    until_utc)`` and, if given, whose ``session_id`` is in
    ``session_ids``. This mirrors ``filter_facts``'s half-open window
    semantics so a caller's ``report``/``measure`` window matches exactly
    what ``build_rows`` priced.
    """
    duplicate_rows_skipped = 0
    conflicting_duplicate_groups = 0
    missing_dedup_identity_rows = 0
    for unit in units:
        if since_utc is not None and unit.occurred_at_utc < since_utc:
            continue
        if until_utc is not None and unit.occurred_at_utc >= until_utc:
            continue
        if session_ids is not None and unit.session_id not in session_ids:
            continue
        duplicate_rows_skipped += unit.duplicate_rows_skipped
        if unit.conflicting:
            conflicting_duplicate_groups += 1
        if unit.missing_identity:
            missing_dedup_identity_rows += 1
    return duplicate_rows_skipped, conflicting_duplicate_groups, missing_dedup_identity_rows


@dataclass
class DataQuality:
    malformed_events: int = 0
    skipped_files: int = 0
    negative_deltas: int = 0
    unpriced_tokens: int = 0
    # Claude-only dedup diagnostics (see readers/claude.py's
    # parse_session_detailed docstring); always 0 for Codex facts.
    duplicate_rows_skipped: int = 0
    conflicting_duplicate_groups: int = 0
    missing_dedup_identity_rows: int = 0

    def to_dict(self) -> dict:
        return {
            "malformed_events": self.malformed_events,
            "skipped_files": self.skipped_files,
            "negative_deltas": self.negative_deltas,
            "unpriced_tokens": self.unpriced_tokens,
            "duplicate_rows_skipped": self.duplicate_rows_skipped,
            "conflicting_duplicate_groups": self.conflicting_duplicate_groups,
            "missing_dedup_identity_rows": self.missing_dedup_identity_rows,
        }


@dataclass
class Row:
    month: Optional[str] = None
    agent: Optional[str] = None
    model: Optional[str] = None
    token_kind: Optional[str] = None
    tokens: int = 0
    priced_tokens: int = 0
    unpriced_tokens: int = 0
    estimated_cost_usd: Decimal = field(default_factory=lambda: Decimal("0"))
    credits: Decimal = field(default_factory=lambda: Decimal("0"))
    pricing_status: str = "priced"

    def to_dict(self) -> dict:
        return {
            "month": self.month,
            "agent": self.agent,
            "model": self.model,
            "token_kind": self.token_kind,
            "tokens": self.tokens,
            "priced_tokens": self.priced_tokens,
            "unpriced_tokens": self.unpriced_tokens,
            "estimated_cost_usd": float(self.estimated_cost_usd),
            "credits": float(self.credits),
            "pricing_status": self.pricing_status,
        }


def _month_key(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return f"{local.year:04d}-{local.month:02d}"


def build_rows(
    facts: Iterable[Fact],
    catalog: RateCatalog,
    *,
    group_by: Tuple[str, ...] = GROUP_DIMENSIONS,
    timezone_name: str = "UTC",
) -> Tuple[list, DataQuality]:
    """Group priced facts into rows. Dimensions not in ``group_by`` are
    left ``None`` on every row (per-fact filtering/pricing still happens
    on the full, ungrouped dimension set).

    A row's ``pricing_status`` is the worst status among its facts
    (``unpriced`` beats ``lower_bound`` beats ``priced``), so a row is
    never silently reported as fully priced when part of it wasn't.
    """
    tz = ZoneInfo(timezone_name)
    buckets: dict = {}
    unpriced_tokens_total = 0

    for f in facts:
        cost, status, credits = price_fact(catalog, f)
        if status == "unpriced":
            unpriced_tokens_total += f.tokens

        month = _month_key(f.occurred_at_utc, tz) if "month" in group_by else None
        agent = f.agent if "agent" in group_by else None
        model = f.model_key if "model" in group_by else None
        token_kind = f.token_kind if "token-kind" in group_by else None
        key = (month, agent, model, token_kind)

        row = buckets.get(key)
        if row is None:
            row = Row(month=month, agent=agent, model=model, token_kind=token_kind)
            buckets[key] = row

        row.tokens += f.tokens
        if status == "unpriced":
            row.unpriced_tokens += f.tokens
        else:
            row.priced_tokens += f.tokens
            if cost is not None:
                row.estimated_cost_usd += cost
            if credits is not None:
                row.credits += credits

        if _STATUS_RANK[status] < _STATUS_RANK[row.pricing_status]:
            row.pricing_status = status

    rows = sorted(
        buckets.values(),
        key=lambda r: (r.month or "", r.agent or "", r.model or "", r.token_kind or ""),
    )
    return rows, DataQuality(unpriced_tokens=unpriced_tokens_total)


def rows_totals(rows: Iterable[Row]) -> dict:
    """Sum a set of rows into a single scalar totals dict.

    Sums the underlying Decimal cost/credits fields (not their float
    conversions) so precision isn't lost across many rows before
    converting to float once at the end, for callers (like ``measure``)
    that need one aggregate number across rows that were grouped by
    dimensions they don't care about.
    """
    rows = list(rows)
    estimated_cost_usd = sum((r.estimated_cost_usd for r in rows), Decimal("0"))
    credits = sum((r.credits for r in rows), Decimal("0"))
    return {
        "tokens": sum(r.tokens for r in rows),
        "priced_tokens": sum(r.priced_tokens for r in rows),
        "unpriced_tokens": sum(r.unpriced_tokens for r in rows),
        "estimated_cost_usd": float(estimated_cost_usd),
        "credits": float(credits),
    }
