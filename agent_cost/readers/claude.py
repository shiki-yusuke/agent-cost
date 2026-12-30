"""Claude Code reader: ``~/.claude/projects/**/*.jsonl`` -> facts.

Each session file is a JSONL transcript. Every *logical* ``assistant``
message that carries a ``message.usage`` block is one billing event and
becomes its own set of facts, attributed to the model recorded on *that*
event (``message.model``) -- never to a session-wide majority model, since
a single session can span multiple models. "Logical" matters: Claude Code
writes one JSONL line per content block of a message, and those lines
sharing the same message are deduplicated first -- not because every line
repeats an identical ``usage`` (it doesn't: ``output_tokens`` typically
grows line by line as the response streams in, and intermediate lines
usually lack ``usage.speed``), but because they're all billing for the
same logical message and dedup picks the one row whose usage actually
gets billed -- see ``parse_session_detailed``.

Subagent transcripts live in ``<project>/<session>/subagents/**/*.jsonl``
and are read only on request (``read_claude_facts(include_subagents=True)``).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AbstractSet, Callable, Iterator, Optional, Tuple

from . import ReadResult
from ..facts import Fact, normalize_model_key


@dataclass
class ClaudeDedupUnit:
    """One dedup group, or one identity-missing row, carrying just enough
    (``session_id``, the timestamp actually used for the fact(s) it
    produced) for a caller to re-scope the three file-level dedup totals
    to a specific window and/or set of session ids after the fact -- see
    ``agent_cost.aggregate.scope_dedup_units`` and its callers in
    ``cli.py``'s ``cmd_report``/``cmd_measure``. Only emitted when it
    contributes something (a group with no duplicate and no conflict adds
    nothing, so it's skipped -- this list stays proportional to actual
    duplication, not to every message in the file).
    """

    session_id: Optional[str]
    occurred_at_utc: datetime
    duplicate_rows_skipped: int = 0
    conflicting: bool = False
    missing_identity: bool = False


@dataclass
class ClaudeParseResult:
    """Detailed result of parsing one Claude Code session file.

    ``duplicate_rows_skipped``, ``conflicting_duplicate_groups`` and
    ``missing_dedup_identity_rows`` are file-level dedup diagnostic totals
    -- see ``parse_session_detailed``'s docstring for what each counts.
    ``dedup_units`` carries the same information broken out per group/row
    so a caller can re-scope it (see ``ClaudeDedupUnit``).
    ``message_keys`` holds every ``(message.id, requestId)`` pair seen, for
    cross-file dedup of subagent transcripts (see ``read_claude_facts``).
    """

    facts: list = field(default_factory=list)
    malformed_events: int = 0
    duplicate_rows_skipped: int = 0
    conflicting_duplicate_groups: int = 0
    missing_dedup_identity_rows: int = 0
    dedup_units: list = field(default_factory=list)
    message_keys: set = field(default_factory=set)


def _parse_timestamp(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        text = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _detect_mode(usage: dict) -> str:
    speed = usage.get("speed")
    if not speed:
        return "unknown"
    return "fast" if "fast" in str(speed).strip().lower() else "normal"


def _extract_tokens(usage: dict) -> Optional[dict]:
    """Convert a raw ``usage`` block into ``{token_kind: amount}`` (amount > 0
    only). Returns ``None`` if any field fails int conversion -- the caller
    counts that as one malformed event, matching the pre-dedup behavior of
    dropping the whole line's facts on a single bad field.
    """
    tokens: dict = {}
    try:
        input_nocache = int(usage.get("input_tokens") or 0)
        cache_read = int(usage.get("cache_read_input_tokens") or 0)

        cache_creation = usage.get("cache_creation")
        cache_creation_total = int(usage.get("cache_creation_input_tokens") or 0)
        cache_write_5m = 0
        cache_write_1h = 0
        cache_write_unknown = 0
        if isinstance(cache_creation, dict):
            cache_write_5m = int(cache_creation.get("ephemeral_5m_input_tokens") or 0)
            cache_write_1h = int(cache_creation.get("ephemeral_1h_input_tokens") or 0)
            leftover = cache_creation_total - (cache_write_5m + cache_write_1h)
            if leftover > 0:
                cache_write_unknown = leftover
        elif cache_creation_total:
            cache_write_unknown = cache_creation_total

        output = int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        return None

    for kind, amount in (
        ("input_nocache", input_nocache),
        ("cache_read", cache_read),
        ("cache_write_5m", cache_write_5m),
        ("cache_write_1h", cache_write_1h),
        ("cache_write_unknown", cache_write_unknown),
        ("output", output),
    ):
        if amount > 0:
            tokens[kind] = amount
    return tokens


def _prompt_tokens(usage: dict) -> Optional[int]:
    """The request's prompt length -- ``input_tokens`` +
    ``cache_read_input_tokens`` + ``cache_creation_input_tokens`` (missing
    counts as 0), the definition the pricing page's long-context tiers use.

    Returns ``None`` when the usage is inconsistent: a ``cache_creation`` TTL
    breakdown larger than ``cache_creation_input_tokens``, or a negative
    field (including either TTL breakdown field). Raises
    ``TypeError``/``ValueError`` on a field that fails int conversion, which
    the caller counts as malformed (as for ``_extract_tokens``).
    """
    input_tokens = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_creation_total = int(usage.get("cache_creation_input_tokens") or 0)
    cache_creation = usage.get("cache_creation")
    if isinstance(cache_creation, dict):
        ephemeral_5m = int(cache_creation.get("ephemeral_5m_input_tokens") or 0)
        ephemeral_1h = int(cache_creation.get("ephemeral_1h_input_tokens") or 0)
        if ephemeral_5m < 0 or ephemeral_1h < 0:
            return None
        if ephemeral_5m + ephemeral_1h > cache_creation_total:
            return None
    if input_tokens < 0 or cache_read < 0 or cache_creation_total < 0:
        return None
    return input_tokens + cache_read + cache_creation_total


def _valid_id(value) -> Optional[str]:
    """Accept only a non-empty ``str`` as a dedup identifier.

    ``message.id``/``requestId`` are expected to be strings, but nothing
    guarantees it -- a malformed or unexpected transcript could carry a
    list/dict/int/bool there. Those are not hashable-safe (or meaningful)
    dedup keys, so they're treated the same as "absent" rather than risking
    a ``TypeError`` from an unhashable dict key.
    """
    return value if isinstance(value, str) and value else None


def _input_signature(model_raw, tokens: dict) -> tuple:
    """A duplicate-comparable fingerprint of a row's *input*-side billing
    fields only -- ``model`` plus the 5 input-side token amounts.
    Deliberately excludes ``output`` (see ``parse_session_detailed``'s
    docstring for why: real Claude Code streaming grows ``output_tokens``
    monotonically across a group's rows, which is expected and not itself
    a conflict) and ``mode`` (real streaming's intermediate rows lack
    ``usage.speed`` entirely -- ``_detect_mode`` reports ``"unknown"`` for
    them, with only the final row carrying the real mode -- comparing mode
    here would flag that as a conflict every single time; see
    ``_mode_conflict`` for the wildcard-aware comparison used instead).
    Also excludes non-billing ``usage`` fields (e.g. ``iterations``,
    ``server_tool_use``), timestamp and session id -- the actual rate
    period a fact prices against is resolved later from
    ``occurred_at_utc`` (``aggregate.price_fact``), not compared here, and
    a session-id mismatch within one dedup group would be a different
    kind of anomaly than a usage conflict, worth a separate diagnostic
    rather than folding into this one.

    ``model_raw`` goes into the tuple via ``_hashable_model_key``, not
    ``normalize_model_key`` -- see that helper's docstring for why: this
    signature must keep raw models that differ only in a cosmetic suffix
    (``-latest``, ``-fast``, ``[1m]``) apart, since the contract is "a
    model difference is a conflict" and ``normalize_model_key`` would
    collapse exactly those differences away. Emitted ``Fact.model_raw`` /
    ``Fact.model_key`` are untouched by this -- they still come from
    ``normalize_model_key`` where the ``Fact`` is built (see below); this
    tuple is purely an internal dedup-comparison key.
    """
    return (
        _hashable_model_key(model_raw),
        tokens.get("input_nocache", 0),
        tokens.get("cache_read", 0),
        tokens.get("cache_write_5m", 0),
        tokens.get("cache_write_1h", 0),
        tokens.get("cache_write_unknown", 0),
    )


def _hashable_model_key(model_raw):
    """Canonical, hashable serialization of ``model_raw`` for
    ``_input_signature``'s tuple -- deliberately *not* normalization.

    A ``str`` is returned as-is, byte-for-byte, suffix and all: two raw
    model strings that differ only in a cosmetic suffix (``-latest``,
    ``-fast``, ``[1m]``) must produce different signatures here, so a
    genuine model difference between two rows is never silently folded
    into one dedup-group entry -- this signature backs both
    ``conflicting_duplicate_groups`` classification's ``input_signatures``
    set (``parse_session_detailed``) and ``_rows_differ``'s adoption
    override check, and normalizing here would make both blind to the
    difference.

    A non-``str`` ``model_raw`` (a malformed transcript can carry a
    list/dict on ``message.model``) is serialized via
    ``json.dumps(value, sort_keys=True, separators=(",", ":"),
    default=str)`` instead: this keeps it hashable (so it can go into the
    ``set`` built in ``parse_session_detailed``) and keeps two
    structurally-equal values comparing equal, without going through
    ``normalize_model_key``'s lossy reduction.
    """
    if isinstance(model_raw, str):
        return model_raw
    return json.dumps(model_raw, sort_keys=True, separators=(",", ":"), default=str)


def _mode_conflict(mode_a: str, mode_b: str) -> bool:
    """Whether two rows' ``mode`` values actually disagree.

    ``"unknown"`` is a wildcard, not a value of its own: real Claude Code
    streaming leaves ``usage.speed`` off every row but the last (see
    ``_input_signature``), so ``"unknown"`` paired with any single concrete
    mode (``"normal"``/``"fast"``) is not a conflict -- only two *different*
    concrete modes are.
    """
    return mode_a != "unknown" and mode_b != "unknown" and mode_a != mode_b


def _rows_differ(row_a: dict, row_b: dict) -> bool:
    """Whether two rows disagree on anything that would change what gets
    billed -- used **only** by ``_select_adopted_row``'s override check
    (which row's usage becomes the emitted fact), *not* for
    ``conflicting_duplicate_groups`` classification. A row "differs" from
    another when its ``model``, any of its 5 input-side token amounts (via
    ``_input_signature``), or its ``output`` amount is different, or its
    ``mode`` is a *different concrete* mode (``_mode_conflict`` -- two
    modes that are both ``"normal"``/``"fast"`` but unequal).

    Conflict classification is a separate, stricter rule computed directly
    in ``parse_session_detailed`` (see its docstring): adoption reacts to
    *any* output difference between the pick and a later row, while
    conflict classification only flags output that decreases or is
    non-monotonic across the whole group, since normal streaming grows
    ``output_tokens`` monotonically and that alone must not be flagged.

    ``"unknown"`` mode is deliberately **not** treated as differing from a
    concrete mode here, for the override: ``"unknown"`` means
    ``usage.speed`` was simply absent on that row, not that the row
    actually ran at some other, different speed -- it is missing
    information, not a competing value. Real transcript data backs this up
    for the override specifically: the completing (``stop_reason``-bearing)
    row is always the group's last row, and an ``"unknown"``-mode row has
    never been observed *after* a completing row -- the "override to the
    last row because a later row differs" path is there for determinism
    against undocumented future transcript shapes, not because a later
    ``"unknown"``-mode row need be picked over an earlier, complete,
    concrete-mode row today.
    """
    if _input_signature(row_a["model_raw"], row_a["tokens"]) != _input_signature(row_b["model_raw"], row_b["tokens"]):
        return True
    if _mode_conflict(row_a["mode"], row_b["mode"]):
        return True
    return row_a["tokens"].get("output", 0) != row_b["tokens"].get("output", 0)


def _resolve_mode(rows: list, adopted: dict) -> str:
    """The mode to emit on a dedup group's fact(s) -- part of the group's
    adoption contract, alongside ``_select_adopted_row`` and
    ``_rows_differ``: the adopted row's fields are emitted as-is *except*
    ``mode``, which goes through this normalization step instead of being
    taken blindly.

    Normally the adopted row's own mode. But if the adopted row's mode is
    the ``"unknown"`` wildcard (its ``usage.speed`` was absent -- typical
    of an intermediate streaming row that ended up adopted via
    ``_select_adopted_row``'s override) and the group has exactly one
    concrete mode elsewhere, that concrete mode is the real answer and is
    used instead of reporting a knowable mode as unknown. If the group's
    concrete modes disagree (already flagged as a conflict) or there are
    none, the adopted row's own mode is used as-is.
    """
    if adopted["mode"] != "unknown":
        return adopted["mode"]
    concrete_modes = {r["mode"] for r in rows if r["mode"] != "unknown"}
    if len(concrete_modes) == 1:
        return next(iter(concrete_modes))
    return adopted["mode"]


def _is_final(row: dict) -> bool:
    """Whether a row carries a real ``message.stop_reason`` -- a non-empty
    ``str``. Null, missing, ``False``, ``""`` and non-string values all
    fail to qualify."""
    stop_reason = row["stop_reason"]
    return isinstance(stop_reason, str) and bool(stop_reason)


def _select_adopted_row(rows: list) -> dict:
    """Pick the row within one dedup group whose usage gets emitted.

    Primary rule: the last row whose ``message.stop_reason`` is a
    non-empty string (null, missing, ``False``, ``""`` and non-string
    values all fail to qualify -- only a real stop-reason string counts as
    "complete"). Falls back to the group's last row if none qualifies.

    Override: if any row *after* that primary pick differs from it (see
    ``_rows_differ`` for exactly what "differs" means -- model, an
    input-side token amount, a genuinely different concrete mode, or
    output; ``"unknown"`` mode is not itself a difference from a concrete
    mode), the group's actual last row is adopted instead. A "complete"
    row followed by a further, differently-valued row is not something
    Claude Code is documented to do, but if it happens the most recently
    observed state should win over an earlier "complete" marker that
    turned out not to be final -- this keeps the rule deterministic
    (always resolvable to one specific row) rather than guessing which of
    two candidates is more trustworthy. The row this function returns then
    has its ``mode`` normalized separately by ``_resolve_mode`` before
    being emitted.
    """
    adopted_idx = None
    for idx in range(len(rows) - 1, -1, -1):
        if _is_final(rows[idx]):
            adopted_idx = idx
            break

    if adopted_idx is None:
        return rows[-1]

    adopted_row = rows[adopted_idx]
    for later_row in rows[adopted_idx + 1 :]:
        if _rows_differ(adopted_row, later_row):
            return rows[-1]

    return adopted_row


def parse_session_detailed(
    jsonl_path: Path, *, already_counted: AbstractSet = frozenset()
) -> ClaudeParseResult:
    """Stream one session file into facts, deduplicating rows that share the
    same logical message.

    Claude Code's transcript writes one JSONL line per *content block* of an
    assistant message, not one line per message: every line belonging to the
    same message carries the same ``message.id`` / ``requestId``, but not
    necessarily an identical ``message.usage`` -- ``model`` and the 5
    input-side token amounts stay constant across the message's lines,
    while ``output_tokens`` typically grows line by line as the response
    streams in and ``usage.speed`` is usually present only on the final
    line (observed behavior; not a documented, stable schema -- see the
    design review this implements). Treating every line as its own billing
    event over-counts a single message 3-7x regardless. Dedup is per-file
    only (a global, cross-file dedup would risk merging facts across
    sessions), except that a group whose key is in ``already_counted`` emits
    no fact and counts all its rows as skipped duplicates -- used only for
    subagent transcripts, see ``read_claude_facts``.

    Dedup key: ``(message.id, requestId)`` -- **only** when *both* are
    present and are non-empty strings (see ``_valid_id``). A single
    identifier alone is not enough: without the other half, two genuinely
    different messages could coincidentally share it (e.g. ``message.id``
    without ``requestId`` in a context where ``requestId`` isn't always
    populated), silently merging unrelated billing events. A row missing
    either half of the pair is therefore never deduplicated -- it's
    emitted as its own fact, counted in ``missing_dedup_identity_rows``,
    and gets ``source_quality="identity_missing"`` rather than ``"ok"``,
    so downstream consumers can see it wasn't dedup-verified.

    Within a dedup group, the adopted row (whose usage becomes the emitted
    fact) is chosen by ``_select_adopted_row``: the last row with a
    non-empty-string ``message.stop_reason``, falling back to the group's
    last row if none qualifies, *unless* a row after that pick actually
    differs from it (see ``_rows_differ``) -- differs meaning ``model``,
    an input-side token amount, a genuinely different *concrete* mode, or
    ``output``, in which case the group's actual last row is adopted
    instead. ``"unknown"`` mode is deliberately not itself a difference
    from a concrete mode for this override, the same as for
    ``conflicting_duplicate_groups`` classification below: real transcript
    data shows the completing (``stop_reason``-bearing) row is always the
    group's last row, and an ``"unknown"``-mode row has never been
    observed to follow it, so this never causes an override to pick the
    wrong row in practice -- it exists for determinism against
    undocumented future transcript shapes. The emitted fact's ``mode`` is
    then resolved separately by ``_resolve_mode``, not read directly off
    the adopted row: if the adopted row's own mode is ``"unknown"`` but
    the group has exactly one concrete mode elsewhere, that concrete mode
    is emitted instead (see its docstring).

    If the adopted row itself is not final (no non-empty-string
    ``stop_reason`` -- see ``_is_final``), the group's ``output`` fact gets
    ``source_quality="output_lower_bound"``: that row's ``output_tokens``
    is a streaming head's value, observed to be a lower bound on the
    message's real output count (subagent transcripts often end a
    tool_use message without ever writing its final row). This keys off
    the *adopted* row, not "does the group contain a final row", so a
    final row overridden by a later, differing non-final row is flagged
    too. The group's input-side facts stay ``"ok"`` (those fields don't
    grow while streaming), and token amounts are emitted unchanged --
    this only marks the caveat. Identity-missing rows never form a group
    and keep ``"identity_missing"``.

    ``occurred_at_utc`` on the emitted fact is the *adopted* row's own
    timestamp (not the group's first-seen timestamp): the adopted row is
    what determines the actual token counts, and pricing/month-bucketing
    both key off ``occurred_at_utc``, so using an earlier placeholder row's
    timestamp here could shift real tokens across a rate-period or month
    boundary that they don't actually belong to. Only the group's
    *position* in the output ``facts`` list follows first-seen order, so a
    later-arriving duplicate of an earlier message doesn't reorder it past
    messages that came after it in the original transcript.

    A group is flagged in ``conflicting_duplicate_groups`` unless it looks
    like ordinary Claude Code streaming: real transcript data (415
    subagent sessions, 14,624 full-pair groups) shows every row in a group
    sharing identical ``model`` and input-side fields (``input_tokens``,
    ``cache_read_input_tokens``, the ``cache_creation`` TTL breakdown) while
    ``output_tokens`` alone grows monotonically line-by-line as the
    response streams in, non-decreasing across the group's rows in file
    order, with the final (``stop_reason``-bearing) row carrying the
    largest value -- 0 of those 14,624 groups disagreed on ``model`` or an
    input field.

    A separate real-data check (60 more subagent transcripts, 2026-09-10)
    found 814 groups the *input*-only rule above would still miss: every
    one of those 814 was a ``mode`` mismatch caused by ``usage.speed``
    being absent on intermediate streaming rows (``_detect_mode`` reports
    ``"unknown"``) and present only on the final row (a concrete mode) --
    not a real billing disagreement. So a group is **not** a conflict when
    (a) ``_input_signature`` (model + the 5 input-side token amounts) is
    identical across every row, (b) the group's mode values don't actually
    disagree (``"unknown"`` is a wildcard -- see ``_mode_conflict`` --
    so ``"unknown"`` mixed with one concrete mode is fine; two *different*
    concrete modes is not), and (c) ``output`` is non-decreasing from row
    to row in file order; growing output alone, and an unknown-then-known
    mode, are both expected streaming progression, not a billing
    disagreement. Anything else -- an input field that differs, two
    disagreeing concrete modes, or an output value that decreases/is
    non-monotonic -- **is** a conflict. Either way the adopted row is
    still emitted, never dropped, since silently discarding a differing
    usage would just trade over-counting for under-counting. The emitted
    fact's ``mode`` is resolved by ``_resolve_mode`` (see its docstring)
    rather than blindly taken from the adopted row, so an adopted row that
    happens to be an "unknown"-mode intermediate row doesn't report a
    knowable mode as unknown.

    Raises ``OSError`` if the file cannot be read at all (the caller counts
    that as a skipped file, distinct from a malformed *line*).
    """
    malformed = 0
    duplicate_rows_skipped = 0
    conflicting_duplicate_groups = 0
    missing_dedup_identity_rows = 0
    session_id: Optional[str] = None

    groups: dict = {}
    # Order in which each dedup key (or standalone row) was first seen, so
    # the final facts list preserves Claude Code's original line ordering
    # regardless of which line within a group ends up "adopted".
    emit_order: list = []
    standalone_rows: dict = {}

    with jsonl_path.open() as fh:
        for line_no, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                continue
            if not isinstance(event, dict):
                malformed += 1
                continue

            if not session_id and event.get("sessionId"):
                session_id = event.get("sessionId")

            if event.get("type") != "assistant":
                continue
            message = event.get("message") or {}
            if not isinstance(message, dict):
                malformed += 1
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue

            occurred_at = _parse_timestamp(event.get("timestamp"))
            if occurred_at is None:
                malformed += 1
                continue

            tokens = _extract_tokens(usage)
            if tokens is None:
                malformed += 1
                continue
            try:
                prompt_tokens = _prompt_tokens(usage)
            except (TypeError, ValueError):
                malformed += 1
                continue

            model_raw = message.get("model") or "(unknown)"
            mode = _detect_mode(usage)
            sid = event.get("sessionId") or session_id
            stop_reason = message.get("stop_reason")
            msg_id = _valid_id(message.get("id"))
            req_id = _valid_id(event.get("requestId"))

            row = {
                "occurred_at": occurred_at,
                "model_raw": model_raw,
                "mode": mode,
                "sid": sid,
                "stop_reason": stop_reason,
                "tokens": tokens,
                "prompt_tokens": prompt_tokens,
            }

            key = (msg_id, req_id) if (msg_id is not None and req_id is not None) else None

            if key is None:
                missing_dedup_identity_rows += 1
                marker = ("__single__", line_no)
                standalone_rows[marker] = row
                emit_order.append(marker)
                continue

            if key not in groups:
                groups[key] = []
                emit_order.append(key)
            groups[key].append(row)

    facts: list = []
    dedup_units: list = []
    for marker in emit_order:
        if marker in standalone_rows:
            row = standalone_rows[marker]
            source_quality = "identity_missing"
            output_source_quality = source_quality
            dedup_units.append(
                ClaudeDedupUnit(
                    session_id=row["sid"],
                    occurred_at_utc=row["occurred_at"],
                    missing_identity=True,
                )
            )
        else:
            rows = groups[marker]
            adopted = _select_adopted_row(rows)
            if marker in already_counted:
                duplicate_rows_skipped += len(rows)
                dedup_units.append(
                    ClaudeDedupUnit(
                        session_id=adopted["sid"],
                        occurred_at_utc=adopted["occurred_at"],
                        duplicate_rows_skipped=len(rows),
                    )
                )
                continue

            group_skipped = len(rows) - 1
            duplicate_rows_skipped += group_skipped

            # Not a conflict when the group looks like ordinary Claude Code
            # streaming: every row's input-side fields identical, mode
            # values don't actually disagree ("unknown" is a wildcard --
            # see _mode_conflict), and output is growing (or staying
            # equal) row by row in file order -- see this function's
            # docstring for the real-data basis.
            input_signatures = {_input_signature(r["model_raw"], r["tokens"]) for r in rows}
            concrete_modes = {r["mode"] for r in rows if r["mode"] != "unknown"}
            output_non_decreasing = all(
                rows[i]["tokens"].get("output", 0) <= rows[i + 1]["tokens"].get("output", 0)
                for i in range(len(rows) - 1)
            )
            is_streaming_progression = (
                len(input_signatures) == 1 and len(concrete_modes) <= 1 and output_non_decreasing
            )
            group_conflicting = not is_streaming_progression
            if group_conflicting:
                conflicting_duplicate_groups += 1
            prompt_lengths = {r["prompt_tokens"] for r in rows}
            prompt_lengths_agree = len(prompt_lengths) == 1 and None not in prompt_lengths

            if group_skipped > 0 or group_conflicting:
                dedup_units.append(
                    ClaudeDedupUnit(
                        session_id=adopted["sid"],
                        occurred_at_utc=adopted["occurred_at"],
                        duplicate_rows_skipped=group_skipped,
                        conflicting=group_conflicting,
                    )
                )

            row = {
                "occurred_at": adopted["occurred_at"],
                "model_raw": adopted["model_raw"],
                "mode": _resolve_mode(rows, adopted),
                "sid": adopted["sid"],
                "tokens": adopted["tokens"],
                # A conflicting group's rows disagree (possibly on the input
                # side), and a non-conflicting group's rows can still
                # disagree on prompt length (one row's usage inconsistent,
                # so None). Either way the adopted row's prompt length isn't
                # a settled fact: leave it unknown (priced as a lower bound)
                # rather than pick a tier from it.
                "prompt_tokens": (
                    adopted["prompt_tokens"]
                    if not group_conflicting and prompt_lengths_agree
                    else None
                ),
            }
            source_quality = "ok"
            output_source_quality = "ok" if _is_final(adopted) else "output_lower_bound"

        model_key = normalize_model_key(row["model_raw"])
        for kind, amount in row["tokens"].items():
            facts.append(
                Fact(
                    occurred_at_utc=row["occurred_at"],
                    agent="claude",
                    session_id=row["sid"],
                    model_raw=row["model_raw"],
                    model_key=model_key,
                    token_kind=kind,
                    tokens=amount,
                    mode=row["mode"],
                    source_quality=output_source_quality if kind == "output" else source_quality,
                    prompt_tokens=row["prompt_tokens"],
                )
            )

    return ClaudeParseResult(
        facts=facts,
        malformed_events=malformed,
        duplicate_rows_skipped=duplicate_rows_skipped,
        conflicting_duplicate_groups=conflicting_duplicate_groups,
        missing_dedup_identity_rows=missing_dedup_identity_rows,
        dedup_units=dedup_units,
        message_keys=set(groups),
    )


def parse_session_facts(jsonl_path: Path) -> Tuple[list, int]:
    """Stream one session file into facts. Returns ``(facts, malformed_events)``.

    Compatibility wrapper around ``parse_session_detailed`` -- prefer that
    for callers that also want the dedup diagnostics.
    """
    result = parse_session_detailed(jsonl_path)
    return result.facts, result.malformed_events


def iter_project_files(claude_projects_dir: Path) -> Iterator[Path]:
    if not claude_projects_dir.exists():
        return
    for project_dir in sorted(claude_projects_dir.iterdir()):
        if not project_dir.is_dir():
            continue
        yield from sorted(project_dir.glob("*.jsonl"))


def iter_subagent_files(
    claude_projects_dir: Path, *, on_error: Optional[Callable[[OSError], None]] = None
) -> Iterator[Path]:
    """Yield ``<project>/<session>/subagents/**/*.jsonl`` in a stable order.

    Symlinked directories below ``subagents/`` are not followed. A directory that exists but can't
    be listed is reported to ``on_error`` instead of being dropped silently.
    """

    def report(exc: OSError) -> None:
        # Most session directories simply have no subagents/ directory.
        if on_error is not None and not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            on_error(exc)

    if not claude_projects_dir.exists():
        return
    for project_dir in sorted(claude_projects_dir.iterdir()):
        if not project_dir.is_dir():
            continue
        try:
            session_dirs = sorted(project_dir.iterdir())
        except OSError as exc:
            report(exc)
            continue
        for session_dir in session_dirs:
            for root, dirs, files in os.walk(session_dir / "subagents", onerror=report):
                dirs.sort()
                for name in sorted(files):
                    if name.endswith(".jsonl"):
                        yield Path(root) / name


def read_claude_facts(
    claude_projects_dir: Path,
    *,
    include_subagents: bool = False,
    since_utc: Optional[datetime] = None,
    until_utc: Optional[datetime] = None,
) -> ReadResult:
    """Read every session file under ``claude_projects_dir`` into facts.

    A file's mtime is used only as a coarse "can we skip reading this
    file entirely" optimization on the *since* side: a file untouched
    since well before the window cannot contain any event inside it
    (every event's timestamp is <= the file's mtime), so skipping it is
    safe. There is no equivalent skip on the *until* side -- a file
    modified after the window can easily still contain earlier events
    that fall inside it, so skipping on a late mtime would silently drop
    real in-window data. The exact since/until boundary is always
    re-checked per fact below regardless.

    With ``include_subagents``, subagent transcripts are read after every
    session file. Their rows carry the parent's ``sessionId``, so their facts
    belong to the parent session. A message already counted from a session
    file or an earlier subagent file is not counted again; session files are
    still deduplicated only within themselves, as without the flag.
    """
    all_facts: list = []
    malformed_total = 0
    skipped_files = 0
    duplicate_rows_skipped_total = 0
    conflicting_duplicate_groups_total = 0
    missing_dedup_identity_rows_total = 0
    all_dedup_units: list = []

    unlistable_dirs: list = []
    sources = [(path, False) for path in iter_project_files(claude_projects_dir)]
    if include_subagents:
        subagent_files = iter_subagent_files(claude_projects_dir, on_error=unlistable_dirs.append)
        sources.extend((path, True) for path in subagent_files)
    skipped_files += len(unlistable_dirs)
    counted_keys: set = set()

    for jsonl_path, is_subagent in sources:
        if since_utc is not None:
            try:
                mtime = datetime.fromtimestamp(jsonl_path.stat().st_mtime, tz=timezone.utc)
            except OSError:
                skipped_files += 1
                continue
            if mtime < since_utc - timedelta(days=1):
                continue

        try:
            result = parse_session_detailed(
                jsonl_path, already_counted=counted_keys if is_subagent else frozenset()
            )
        except (OSError, UnicodeDecodeError):
            skipped_files += 1
            continue
        if include_subagents:
            counted_keys |= result.message_keys
        facts, malformed = result.facts, result.malformed_events
        duplicate_rows_skipped_total += result.duplicate_rows_skipped
        conflicting_duplicate_groups_total += result.conflicting_duplicate_groups
        missing_dedup_identity_rows_total += result.missing_dedup_identity_rows

        malformed_total += malformed
        for fact in facts:
            if since_utc is not None and fact.occurred_at_utc < since_utc:
                continue
            if until_utc is not None and fact.occurred_at_utc >= until_utc:
                continue
            all_facts.append(fact)

        # Mirror the same [since, until) window on dedup_units as on facts
        # above, so a caller that passed a window here sees a consistent
        # picture between the two -- the file-level totals accumulated
        # just above are intentionally NOT windowed (same as
        # malformed_events elsewhere), only this per-unit list is.
        for unit in result.dedup_units:
            if since_utc is not None and unit.occurred_at_utc < since_utc:
                continue
            if until_utc is not None and unit.occurred_at_utc >= until_utc:
                continue
            all_dedup_units.append(unit)

    return ReadResult(
        facts=all_facts,
        malformed_events=malformed_total,
        skipped_files=skipped_files,
        duplicate_rows_skipped=duplicate_rows_skipped_total,
        conflicting_duplicate_groups=conflicting_duplicate_groups_total,
        missing_dedup_identity_rows=missing_dedup_identity_rows_total,
        claude_dedup_units=all_dedup_units,
    )
