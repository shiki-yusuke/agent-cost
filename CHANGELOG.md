# Changelog

## Unreleased

`report` and `export` now count Claude Code subagent usage. Totals for Claude
go up wherever subagents were used, so regenerate reports you compare with
new ones. `measure` output is unchanged by default.

### Added

- `measure --include-subagents`: counts Claude subagent transcripts under
  their parent session and reports `accounting_basis`
  `agent-cost-raw-total/v2+claude-subagents`.
- `doctor` shows the number of subagent files.

### Changed

- The bundled catalog is now `schema_version` `"4"` (`catalog_version`
  `2026-12-31.1`). A rate period can carry its own `credits_per_mtok`.
  agent-cost 0.6.1 and earlier reject this catalog instead of mispricing it.
- A custom `--rates` catalog with `schema_version` `"1"` to `"3"` that has
  `credits_per_mtok` inside a rate period is now rejected; the key was ignored
  before. An unknown key in a `"4"` rate period is an error.

### Fixed

- `gpt-5.6-terra` and `gpt-5.6-luna` usage from 2026-07-30 is priced after that
  day's price cut (20% and 80%); it was overstated before. Earlier usage is
  unchanged. No official page dates the matching credits change, so credits
  are assumed to have changed on the same day.
- `report` (including `--billing-plan`) and `export` ignored
  `<session>/subagents/**/*.jsonl`, so all Claude subagent usage was missing.
  A message present in both a session file and a subagent file, or in several
  subagent files, is counted once; the extra rows are added to
  `duplicate_rows_skipped`.
- A Claude log that is not valid UTF-8 is now counted in `skipped_files`, and
  a JSON line of an unexpected shape in `malformed_events`, instead of
  stopping the command.

## 0.6.1

Catalog entries for three new models, and the conservative Astra reader path
extended to gpt-6.3-astra. No schema change; existing entries are unchanged.

### Added

- `claude-opus-5-6` and `claude-sonnet-5-6` rate entries (catalog_version
  `2026-12-31`), effective 2026-12-21 (official release notes date):
  $4 / $0.20 cache read / $5 5m write / $8 1h write / $20 output with fast
  mode 2x, and $2 / $0.10 / $2.50 / $4 / $10 per MTok. Previously their rows
  were unpriced.
- `gpt-6.3-astra` rate entry, effective 2026-12-11 (official API changelog
  date): $8 / $0.40 cache read / $40 output per MTok, fast mode 2x, credits
  200 / 10 / 1000 per MTok. Inputs over 272K tokens on the API (long-context
  pricing) are not represented.

### Changed

- Codex reader: rollouts containing `gpt-6.3-astra` now take the same
  conservative path as `gpt-6-astra` and `gpt-6.2-astra` (exact raw ID and a
  known per-turn mode are required to price a row). Some of their rows were
  reported as model `(unknown)`, so regenerate reports that cover 2026-12-11
  or later.

## 0.6.0

Drops Python 3.9 and 3.10. No reader, catalog or schema change.

### Removed

- Python 3.9 and 3.10 support (both past end-of-life: 2025-10 and 2026-10).
  `requires-python` is now `>=3.11`, and CI tests 3.11-3.14. Runtime
  behavior is unchanged: date-parsing code written for older versions is
  kept as is, so inputs accepted by 0.5.9 are still accepted.

## 0.5.9

Reader fix: Codex turns whose service_tier snapshot is written at turn setup
(right after the first turn_context, before any usage) now use that tier on
both the ordinary and the Astra path. No catalog or schema change.

### Fixed

- Codex reader: a `thread_settings_applied` snapshot written while a turn is
  initialized (the record directly after the turn's first `turn_context`, with
  only turn-setup records — tools, non-assistant messages, `world_state` —
  between the start and that context, same turn ID and model, a valid owned
  snapshot, timestamps with an offset and up to 9 fractional digits at most
  1 second apart compared exactly with integer arithmetic (minute-precision,
  naive or out-of-range timestamps are not adopted), no earlier snapshot in or
  captured for the turn, no overlap under the path's existing turn state, and no
  malformed record or invalid snapshot; contexts are tracked per turn ID, and
  unexpected values never stop the aggregation, they only prevent adoption) now sets
  that turn's tier, as if it had arrived before `task_started`. Codex builds in
  use from 2026-11-25 write the Fast (`priority`) snapshot this way, so those
  turns were reported as model `(unknown)` / mode `unknown` and unpriced; they
  are now `fast` (ordinary path, which also requires the DB model to match) or
  priced Astra turns. Any other mid-turn snapshot keeps the previous handling.
  Rollouts without such snapshots are unchanged. Astra rollouts from before
  2026-11-25 can also contain such snapshots and newly become priced, so
  regenerate any report that covers 2026-11-25 or later, or any Astra usage.
- Codex reader: lines whose payload is missing or not an object are now
  counted in `malformed_events` on the ordinary path too (and a missing payload
  on the Astra path). Token totals and costs are unchanged; only the count grows.

## 0.5.8

Catalog schema "3" adds optional `promotions` that override the fast
multiplier for an (agent, mode) within a time window, for use in a
`--rates` catalog. The bundled catalog is unchanged (schema "2").

Catalog promotions: a local catalog can now express a time-bounded fast
multiplier override (e.g. Codex Fast billed at the standard rate). The bundled
catalog is unchanged (still `schema_version` `"2"`, no promotion), so reports
that use it are identical to 0.5.7.

### Added

- Catalog `schema_version` `"3"` with an optional top-level `promotions` array.
  Each promotion (`id`, `agent`, `mode` `"fast"`, `fast_multiplier`,
  `effective_from`, exclusive `effective_until`, optional `uncertain_from`,
  `source`, `note`) makes matching `fast` facts use
  `min(model fast_multiplier, promotion fast_multiplier)` for USD and credits;
  facts in `[uncertain_from, effective_until)` are `lower_bound`. Existing
  checks (strict Astra raw ID / agent / mode, rate periods, token kinds) run
  first and are unchanged. Validation is fail-closed (unknown / missing keys,
  duplicate ids, overlapping promotions per agent and mode, timezone-less
  datetimes, more than 6 fractional-second digits, multipliers that are not
  finite non-negative decimal JSON strings, empty or inverted windows, an
  `uncertain_from` that is `null` or outside the window). `promotions` in a `"1"`/`"2"` catalog is rejected;
  agent-cost 0.5.7 and earlier reject a `"3"` catalog as unsupported. The
  README shows how to add the Codex "Fast at the standard rate through
  December 7th" promotion to a catalog passed with `--rates`.

## 0.5.7

Reader fix: the Codex Astra path recovers the exact Astra model name for
turns it cannot price and keeps identical settings re-sends priced. No catalog
or schema change.

### Fixed

- Codex reader (Astra path): an identical owned snapshot re-sent mid-turn (same
  exact Astra model and tier) no longer invalidates the turn, so it stays priced.
  When Astra attribution still fails (tier changed mid-turn, first snapshot after
  the turn start, no snapshot), the exact Astra model is recovered from the
  turn's `turn_context` instead of `(unknown)`, with mode `unknown` so it stays
  unpriced. Recovery is refused on any contradiction (other context model,
  snapshot model mismatch, owned-but-invalid snapshot, overlapping turn,
  malformed record). A `collaboration_mode` that is present but not an object
  (e.g. `[]`) makes the snapshot invalid instead of being read as absent.
  Non-Astra models and the ordinary path are unchanged.

## 0.5.6

Reader fix: the normal Codex path now prices Fast (`service_tier: "priority"`)
turns at the fast multiplier. No catalog or schema change.

### Fixed

- Codex reader: the ordinary (non-Astra) path now reads
  `thread_settings.service_tier` from `thread_settings_applied` snapshots
  owned by the rollout's thread (other threads' snapshots are ignored; with no
  known owner the tier is not used). `priority` marks usage as mode `fast`
  (fast_multiplier applies, e.g. 2x for gpt-6.2-sol) and `default` as `normal`,
  taking precedence over the model-name suffix and `collaboration_mode_kind`.
  Any other explicit value (unknown name, case variant, non-string) is mode
  `unknown` and stays unpriced. A new tier takes effect only at the next turn
  start; the rest of an in-flight turn keeps its previous tier. If the turn
  started without one, the rest of the turn keeps the existing detection when
  the new tier agrees with it and is `unknown` otherwise. Usage outside a turn
  (no turn markers, before the first turn start, between turns) uses the
  existing detection, and a completion carrying another turn's ID does not
  end the active turn. Each snapshot replaces the previous tier;
  absent/null falls back to the previous suffix/collaboration detection, so
  rollouts without `service_tier` are unchanged. Reports covering Fast usage
  of ordinary-path models were previously priced at 1x and should be
  regenerated. The Astra path is unchanged. Known limitation: a custom catalog
  that aliases `(unknown)` to a priced model prices unknown-tier usage; the
  Astra path has the same limitation.

## 0.5.5

Catalog only: gpt-6-sol added and the gpt-6.1-sol start date corrected. No
code or schema change.

### Added

- `gpt-6-sol` rate entry (catalog_version `2026-11-24`), effective 2026-09-22
  (official API changelog release date): $2 / $0.20 cache read / $10 output
  per MTok, fast mode 2x, credits 50 / 5 / 250 per MTok (Enterprise rate
  card). Inputs over 272K tokens on the API (long-context pricing) are not
  represented. Previously its rows were unpriced.

### Fixed

- `gpt-6.1-sol` now starts at its official release date 2026-09-29 instead of
  the 2026-10-01 placeholder (rate period replaced, prices unchanged), so rows
  from 2026-09-29 to 2026-10-01 are priced.

## 0.5.4

Catalog entries, a fast_multiplier correction for gpt-6.1-sol / gpt-6.1-terra,
and the conservative Astra reader path extended to gpt-6.2-astra. No schema
change.

### Added

- `gpt-6.2-sol` and `gpt-6.2-astra` rate entries (catalog_version
  `2026-11-20`), effective 2026-11-17 (official Model Release Notes date):
  standard tier, short context $2 / $0.10 cache read / $10 output and
  $8 / $0.40 / $40 per MTok, fast mode 2x (Fast = former Priority). Inputs
  over 272K tokens on the API (long-context pricing) are not represented and
  may be underpriced. Separate entries, not aliases; existing entries are
  unchanged.
  `gpt-6.2-astra` takes the same conservative Codex path as `gpt-6-astra`:
  turn-level model attribution, `service_tier=priority` as fast, and pricing
  only for Codex rows whose raw model ID is exactly `gpt-6.2-astra` with a
  known mode (other rows stay unpriced). `fast_multiplier` applies only when
  the reader marks a fact as mode fast; in the current Codex reader only the
  Astra conservative path (`gpt-6-astra` / `gpt-6.2-astra`) maps
  `service_tier=priority` to fast. The ordinary path does not read
  `service_tier` (an existing limitation, to be addressed separately), so
  Fast usage of `gpt-6.1-*` / `gpt-6.2-sol` / `gpt-6-luna` on the ordinary
  path may be reported at standard rates.
- `gpt-reserve` (hidden in codex-cli 0.171.0) is intentionally left without
  an entry and stays unpriced: it has no published price.
- `gpt-6-luna` rate entry, effective 2026-09-22 (official API changelog
  release date): $0.10 / $0.01 cache read / $0.50 output per MTok, 2.5 /
  0.25 / 12.5 credits, fast mode 2x. A separate entry, not an alias of
  `gpt-5.6-luna` (unchanged). Inputs over 272K tokens on the API are not
  represented; Codex signed in with ChatGPT has no long-context multiplier.
  `gpt-6-sol` stays unpriced: its price is unconfirmed.

### Fixed

- `gpt-6.1-sol` and `gpt-6.1-terra` fast mode is now 2x standard
  (`fast_multiplier` 1.0 -> 2.0, per both model pages and the Enterprise
  rate card). catalog `2026-11-10` underpriced fast-mode GPT-6.1 rows by
  half; regenerate reports that cover them. `codex-auto-review` is
  unchanged. The placeholder `effective_from` 2026-10-01 is kept, so
  `gpt-6.1-sol` rows from its 2026-09-29 release to 2026-10-01 stay
  unpriced.

## 0.5.3

### Added

Catalog entries only; no code or schema change. Every existing entry is
identical to 0.5.2.

- `claude-fable-5-2` and `claude-mythos-5-2` rate entries (catalog_version
  `2026-11-10`), effective 2026-11-09 (official announcement date): $8 input /
  $0.20 cache read (0.025x) / $10 5m cache write / $16 1h cache write / $40
  output per MTok, fast mode 2x ($16 / $80). Separate entries, not aliases.
  `claude-fable-5-1` is unchanged; `claude-mythos-5-1` stays unpriced until
  its release date is confirmed.
- `gpt-6.1-terra`, `gpt-6.1-sol` and `codex-auto-review` rate entries
  (released in catalog_version `2026-11-10`; the intermediate `2026-11-09`
  was never published); `codex-auto-review` is priced as `gpt-6.1-terra` by
  a human decision (no published price).

## 0.5.2

### Changed

- `claude-sonnet-5-5` `cache_read` lowered from $0.20 to $0.10 per MTok
  effective 2026-10-07 (catalog_version `2026-10-13`). The launch period now
  ends at 2026-10-07T00:00:00Z and a new period starts there with the other
  four values unchanged ($2 / $2.50 / $4 / $10). Sources:
  anthropic.com/claude-haiku-5-5 (dated 2026-10-07: "starting today" Sonnet
  5.5 cache reads cost $0.10 rather than $0.20), the pricing page (retrieved
  2026-10-13: footnote 2, cache hits on Opus 5.5 and Sonnet 5.5 are 0.05x
  base input) and Claude Code's 2.1.296 changelog entry. Catalog
  `2026-10-09` overstated `claude-sonnet-5-5` cache-read cost 2x from
  2026-10-07; regenerate reports covering that range. `claude-sonnet-5` is
  unchanged. Rows before 2026-10-07 and every other model are identical to
  0.5.1.

## 0.5.1

### Fixed

- `--since` / `--until` whose UTC normalization overflows are now rejected
  with the usual `[error] invalid date/time` message instead of a traceback.

## 0.5.0

Adds an opt-in, confidential internal billing layer to `report`. Without the
new flag, `report` (json / table / csv), `measure` and `export` produce the
same output as 0.4.0 (apart from `generated_at`, which is the run time).

### Added

- `report --billing-plan PATH`: reads a local billing plan and appends an
  `internal_billing` block to json output (and a `CONFIDENTIAL` section to
  table output). Claude facts are priced at the packaged public catalog as
  usual (`list_cost_usd`, summed as Decimal straight from `price_fact`), then
  each plan window applies `internal_cost_usd = window_subscription_usd +
  g(max(0, list_cost_usd - allowance_usd))`.
- Plan schema `plan_schema_version` `"1"`: exact key sets everywhere,
  duplicate keys rejected at every level, amounts as decimal strings only
  (finite, `>= 0`, at most 28 significant digits, `|adjusted exponent| <=
  12`), `applies_to` `{agent: "claude", scope: "seat"}`, `basis`
  `"agent-cost-list-price"`, and `periods` as a list of finite billing windows
  (`effective_from` with a UTC offset and no sub-second part, strictly
  ascending; the last period is `{period_id, effective_from, terminates:
  true}`; at least one regular window). `allowance_usd: null` means no
  overage concept (with `overage: null`); otherwise `overage` is
  `{type: "charge_multiplier", value}` (`0 <= value <= 1`) or `{type:
  "block_discount", block_usd, discount_usd}` (`0 < discount_usd <=
  block_usd`; the discount is `floor(overage / block_usd) * discount_usd`).
- `internal_billing` block (`calc_schema_version` `"1"`): `plan_id`,
  `revision_id` (sha256 of the validated plan's canonical JSON, nonce
  included), `basis`, `catalog_version` / `catalog_sha256`, `since` /
  `until` / `generated_at`, `plan_coverage` (`full` / `partial`) with
  `uncovered` ranges of `[since, until)` that no window covers, and one entry
  per window intersecting `[since, until)` with counts, 4-decimal string
  amounts, `query_coverage`, `window_state` (`closed` once the window's end
  is `<= generated_at`), `list_cost_pricing` (`priced` / `lower_bound` /
  `no_usage_observed`) and `internal_cost_certainty` (`estimate` /
  `lower_bound` / `indeterminate`). Arithmetic runs at prec 60 with
  Inexact/Rounded trapped; only the output is rounded (half-even, 4 places).
- `AGENT_COST_NOW` environment variable: an ISO 8601 instant with a UTC
  offset that `report` and `measure` use as `generated_at` (and, with a
  plan, for `window_state`) instead of the current time. An invalid value
  exits 2.

### Behavior

- `--billing-plan` exits 2 with nothing on stdout when combined with
  `--rates`, `--format csv`, an `--agent` list without `claude`, a missing
  `--since` or `--until`, or `since >= until`, and when the plan cannot be
  read, fails validation or would need rounding mid-calculation.
- `measure` and `export` have no billing plan option, deliberately: a
  per-session internal cost would mean allocating a window-level charge
  across sessions.

### Security notes

- The plan file must be a regular file owned by the current user with no
  group/other permission bits (e.g. `chmod 600`), reached without any
  symlink in its path, and not inside a git repository or worktree (no
  `.git` entry in any ancestor directory). It is opened with `O_NOFOLLOW`
  and re-checked with `fstat` before being read from that descriptor.
- Error messages name a field, a period index or a rule only -- never a plan
  value, the plan's path or its file name.
- Output produced with `--billing-plan` is confidential. agent-cost has no
  redaction; keep it out of shared logs, CI, artifacts and ledgers.

## 0.4.0

Adds `claude-haiku-5-5`, whose price depends on each request's prompt length,
and the catalog / fact fields needed to express that. Rows and totals for
every model without prompt tiers are identical to 0.3.0; only
`claude-haiku-5-5` rows differ (they were `unpriced` and are now priced).

### Added

- `claude-haiku-5-5` rate entry (catalog_version `2026-10-09`), effective
  from the release date 2026-10-07 (platform.claude.com model overview), fast
  multiplier 1.0, a separate entry rather than an alias of
  `claude-haiku-4-5`. Per the pricing page (retrieved 2026-10-09): prompts up
  to 100,000 tokens $0.10 / $0.01 / $0.125 / $0.20 / $0.50 per MTok
  (input / cache read / 5m cache write / 1h cache write / output), prompts
  over 100,000 tokens $0.50 / $0.05 / $0.625 / $1 / $2.50; `cache_read` is the
  standard 0.1x. Claude Code's 2.1.293 changelog entry makes Haiku 5.5 the
  default Haiku model, so `model: haiku` rows now carry this raw ID.
- Optional `prompt_tiers` on a rate period: the period's own values are the
  base tier (prompt length <= the first threshold); each tier applies to
  prompts strictly over its `prompt_tokens_over`, and a request uses the
  largest threshold it exceeds. Validation: thresholds are positive ints,
  ascending, no duplicates; in a tiered period every value of the base and of
  every tier is present and non-null; every value is >= the same value in the
  previous tier (so the base is a true lower bound).
- `Fact.prompt_tokens` (appended after `source_quality`, default `None`): the
  request's prompt length, `input_tokens + cache_read_input_tokens +
  cache_creation_input_tokens`, matching the pricing page's Long context
  pricing definition (cache reads and writes count; each request is priced on
  its own, output included). The Claude reader sets it on every fact of a row;
  it is `None` for a conflicting dedup group, for a row whose cache-write TTL
  breakdown exceeds `cache_creation_input_tokens`, and for every Codex fact
  (a delta of cumulative totals, not one request). `export` JSONL records
  carry it as `prompt_tokens` (int or null).
- `rates show --model` prints a period's tiers under a `prompt_tiers:` line,
  e.g. `> 100000: input_nocache=0.50 cache_read=0.05 cache_write_5m=0.625
  cache_write_1h=1.0 output=2.50`.

### Changed

- The packaged `rates.json` is `schema_version` `"2"`. The loader accepts
  `"1"` and `"2"`, and rejects a `"1"` catalog that contains `prompt_tiers`.
  agent-cost 0.3.0 and earlier reject a `"2"` catalog as an unsupported
  schema_version -- it fails to load rather than pricing every request at
  the cheaper tier.
- Pricing: a fact for a tiered period is priced at its tier and is
  `priced`; one whose `prompt_tokens` is unknown is priced at the base tier
  and is `lower_bound`. `cache_write_unknown` keeps its 5-minute-rate
  `lower_bound` treatment, at the selected tier's 5-minute rate. `report` /
  `measure` row shapes are unchanged.

### Upgrade notes

- A downstream consumer that validates `export` JSONL against a fixed schema
  must allow the new `prompt_tokens` key (int or null).
- A custom catalog passed with `--rates` must declare `schema_version` `"2"`
  to use `prompt_tiers`; an existing `"1"` catalog without tiers keeps
  working unchanged.

## 0.3.0

Reader flag-only release: no token amount, dedup adoption or conflict
counting changes. Reports computed with 0.2.2 have the same rows and totals;
only some Claude `output` facts' `source_quality` changes from `"ok"` to the
new value below.

### Added

- `source_quality` value `"output_lower_bound"` (appended to
  `SOURCE_QUALITY_VALUES`): the fact's tokens are the observed lower bound of
  that message's `output_tokens`, not guaranteed to be >= the true count. The
  Claude reader sets it on a dedup group's `output` fact when the row it
  adopts has no valid `stop_reason` (a non-empty string) -- including a final
  row overridden by a later, differing non-final row. In Claude Code subagent
  transcripts roughly 35% of messages ending in `tool_use` never write their
  final line, so the adopted row's `output_tokens` is the streaming head's
  value; top-level transcripts showed no such groups in a 2026-10-07 check.
  Input-side facts from the same group stay `"ok"`, identity-missing rows
  stay `"identity_missing"`, and the Codex reader is unchanged.
- `measure`'s `data_quality.source_quality` now always carries an
  `output_lower_bound` key (0 when absent), like every other value.

### Upgrade notes

- A downstream consumer that validates `source_quality` (in `export` JSONL or
  `measure`'s `data_quality.source_quality`) against a fixed enum must add
  `"output_lower_bound"`.

## 0.2.2

Catalog-only release: no reader or aggregation logic changes. Reports
computed with 0.2.1 differ only for `claude-sonnet-5-5` rows (now priced).

### Added

- `claude-sonnet-5-5` rate entry (catalog_version `2026-09-29`): $2 / $0.20 /
  $2.50 / $4 / $10 per MTok, fast multiplier 1.0, effective from the public
  launch date 2026-09-28. Claude Code's 2.1.284 changelog entry makes Sonnet
  5.5 the default Sonnet model (the `sonnet` alias in agent frontmatter now
  resolves to it), so rows whose raw model ID is `claude-sonnet-5-5` would
  otherwise have been reported as `unpriced`. The values equal
  `claude-sonnet-5`'s ongoing values, but the model is a separate entry, not
  an alias: the pricing page lists the two rows independently. `cache_read`
  is the standard 0.1x for this model (no pricing-page footnote), unlike
  `claude-opus-5-5`'s 0.05x.

## 0.2.1

Catalog-only release: no reader or aggregation logic changes. Reports
computed with 0.2.0 differ only for `claude-opus-5-5` rows (now priced) and
for `claude-opus-5` rows dated 2026-07-01..2026-07-23 (now `unpriced`).

### Added

- `claude-opus-5-5` rate entry (catalog_version `2026-09-23`): $4 / $0.20 /
  $5 / $8 / $20 per MTok, fast multiplier 2.0, effective from the public
  launch date 2026-09-22. Claude Code's 2.1.280 changelog entry makes Opus
  5.5 the default model, so rows whose raw model ID is `claude-opus-5-5`
  would otherwise have been reported as `unpriced`. `cache_read` is 0.05x
  base input for this model (pricing-page footnote), not the standard 0.1x.

### Changed

- `claude-opus-5`'s `effective_from` placeholder (2026-07-01) replaced by the
  official launch date 2026-07-24 (rate_id `claude-opus-5-launch-2026-07-24`).
  The earliest local transcript row for the model is 2026-07-28, so no
  observed event changes from priced to unpriced.

## 0.2.0

**Breaking for anyone comparing raw numbers across versions**: Claude Code
facts from 0.1.x and 0.2.0+ are not directly comparable. See "Fixed" below.

### Fixed

- Claude reader over-counting: Claude Code's JSONL transcript writes one
  line per *content block* of an assistant message, not one line per
  message, and every one of those lines carries a `message.usage` block
  for the *same* logical message -- but not always an identical one:
  input-side fields (`input_tokens`, `cache_read_input_tokens`, the
  `cache_creation` TTL breakdown) and `model` stay constant across a
  message's lines, while `output_tokens` grows line by line as the
  response streams in, and `usage.speed` (which determines `mode`) is
  typically absent on every line but the last, which alone carries the
  concrete mode. `agent_cost/readers/claude.py`'s `parse_session_facts`
  treated each line as its own billing event regardless, so a single
  message could be counted 3-7x. `parse_session_facts` (and the new
  `parse_session_detailed`) now deduplicate rows that share the same
  logical message within one session file. This is a bug fix, not a
  behavior change anyone should have relied on: 0.1.x's Claude token
  totals were inflated.

  Dedup only applies when a row carries **both** a `message.id` and a
  `requestId` (both non-empty strings) -- that full pair is the dedup key.
  A single identifier alone is not enough to dedup on, since two genuinely
  different messages could coincidentally share just one half of the pair;
  a row missing either half is emitted individually (never merged with
  another row) and flagged both in `data_quality.missing_dedup_identity_rows`
  and, on the fact itself, via a new `source_quality` value,
  `"identity_missing"` (see `agent_cost/facts.py`'s `SOURCE_QUALITY_VALUES`).
  Within a dedup group, the emitted fact's `occurred_at_utc` is the
  *adopted* row's own timestamp (the row whose usage is actually billed),
  not the group's first-seen timestamp -- using an earlier placeholder
  row's timestamp could shift real tokens across a month or rate-period
  boundary they don't belong to. Only the group's *position* in the
  output stays first-seen-ordered.

### Added

- `data_quality.duplicate_rows_skipped`, `data_quality.conflicting_duplicate_groups`,
  and `data_quality.missing_dedup_identity_rows` in `report` and `measure`
  JSON output -- diagnostics for the dedup above (how many duplicate lines
  were collapsed, how many dedup groups actually disagreed on billing, and
  how many rows had neither a full `message.id` + `requestId` pair to dedup
  on at all). All three are scoped to match the rest of that command's
  output: `report`'s to its `--since`/`--until` window, `measure`'s to its
  requested `--session-id`s *and* window -- an unrequested session's
  conflict never affects a requested session's counters.

  `conflicting_duplicate_groups` does **not** flag ordinary Claude Code
  streaming, per the pattern described under "Fixed" above: `model` and
  the input-side fields (`input_tokens`, `cache_read_input_tokens`, the
  `cache_creation` TTL breakdown) staying identical across a group's rows
  while `output_tokens` grows row by row (the final, `stop_reason`-bearing
  row carrying the largest value) and intermediate rows report `mode` as
  `"unknown"` (absent `usage.speed`) are both counted only in
  `duplicate_rows_skipped`, not as a conflict. `"unknown"` mode is a
  wildcard for conflict purposes -- it means "no speed reported on this
  row", not "this row ran at some other speed" -- so `"unknown"` mixed
  with a single concrete mode (`"normal"`/`"fast"`) is not a conflict, but
  two *different* concrete modes are. A group is flagged as conflicting
  only when `model` or an input-side field actually differs across its
  rows, its concrete modes disagree, or `output_tokens` decreases or is
  non-monotonic across them (all three are actual billing disagreements,
  not streaming progress). The emitted fact's `mode` prefers a group's one
  concrete mode over an adopted row's `"unknown"`, so a fact never reports
  an unknown mode when the group actually knows it.
- A new `source_quality` value, `"identity_missing"` (see "Fixed" above),
  alongside the existing `"ok"` and `"first_event_delta"`.
- `measure`'s JSON output now also carries `producer_version` (the
  installed `agent-cost` version) and `accounting_basis` (currently
  `"agent-cost-raw-total/v2"`) at the top level, alongside
  `protocol_version`. `protocol_version` itself is unchanged
  (`"measure/v1"`) -- these are additive fields, not a shape-breaking
  change, so an existing consumer that only checks `protocol_version`
  keeps working. A consumer that persists historical measurements should
  key on `accounting_basis`, since Claude numbers computed under
  `agent-cost-raw-total/v1` (0.1.x) semantics are not comparable to
  `agent-cost-raw-total/v2` (0.2.0+) numbers for the same session.

### Not comparable across versions

Do not diff or backfill a 0.1.x Claude measurement against a 0.2.0+ one as
if they measure the same thing -- the 0.1.x number is inflated by the bug
above. Don't assume a fixed multiplier to "correct" it, either, since the
amount of over-counting depends on how many content blocks each message
happened to have.

If a consumer already recorded a 0.1.x measurement, apply a correction on
the consumer side (e.g. a recorded note or adjustment factor keyed on
`accounting_basis`) rather than re-running `measure` and overwriting the
stored value -- the original figure is what was actually acted on at the
time, and overwriting it erases that record. If you do choose to
re-measure, keep both numbers: record the new `producer_version` and
`accounting_basis` alongside the new figure, and do not overwrite the old
value.
