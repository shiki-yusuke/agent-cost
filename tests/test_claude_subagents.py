"""Claude subagent transcripts (``<session>/subagents/**/*.jsonl``).

Spec: docs/spec/I-2026-12-31-claude-subagent-reader/spec.md (TEST-01 to
TEST-08). All logs are synthetic. ``claude-opus-5-5`` output is $20 per MTok,
so each message below, 1M output tokens, costs exactly $20.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_cost import cli
from agent_cost.readers.claude import read_claude_facts

M = 1_000_000
SID = "sess-1"
BASIS = "agent-cost-raw-total/v2"


needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions")


def _msg(ident, *, sid=SID, output=M, at="2026-10-01T00:00:00Z", final=True):
    return json.dumps({
        "type": "assistant", "timestamp": at, "sessionId": sid, "requestId": f"req-{ident}",
        "message": {"id": f"msg-{ident}", "model": "claude-opus-5-5",
                    "stop_reason": "end_turn" if final else None,
                    "usage": {"input_tokens": 0, "output_tokens": output, "speed": "standard"}}})


def _write(path: Path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_HOME", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("AGENT_COST_CONFIG", str(tmp_path / "absent.json"))
    monkeypatch.setenv("AGENT_COST_NOW", "2027-01-01T00:00:00+00:00")
    project = tmp_path / "claude" / "projects" / "proj"
    _write(project / f"{SID}.jsonl", _msg("parent"))
    return project


def _subagents(home):
    return home / SID / "subagents"


def _run(capsys, *argv):
    assert cli.main(list(argv)) == 0
    return capsys.readouterr().out


def _report(capsys, *extra):
    return json.loads(_run(capsys, "report", "--agent", "claude", "--format", "json", *extra))


def _tokens(report):
    return sum(row["tokens"] for row in report["rows"])


def _measure(capsys, *extra):
    return json.loads(_run(capsys, "measure", "--session-id", SID, *extra))


def test_01_report_and_export_count_flat_and_nested_subagents(home, capsys):
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    _write(_subagents(home) / "workflows" / "wf_1" / "agent-b.jsonl", _msg("b"))
    _write(_subagents(home) / "agent-a.meta.json", _msg("not-a-transcript"))
    report = _report(capsys)
    assert _tokens(report) == 3 * M
    assert sum(row["estimated_cost_usd"] for row in report["rows"]) == 60
    facts = [json.loads(line) for line in _run(capsys, "export", "--agent", "claude").splitlines()]
    assert sum(f["tokens"] for f in facts) == 3 * M
    assert {f["session_id"] for f in facts} == {SID}


def test_02_billing_plan_list_cost_includes_subagents(home, tmp_path, capsys):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "plan_schema_version": "1", "plan_id": "bp-test", "nonce": "0123456789abcdef0123456789abcdef",
        "applies_to": {"agent": "claude", "scope": "seat"}, "basis": "agent-cost-list-price",
        "periods": [
            {"period_id": "p1", "effective_from": "2026-10-01T00:00:00+00:00", "window_subscription_usd": "10",
             "allowance_usd": "50", "overage": {"type": "charge_multiplier", "value": "0.5"}},
            {"period_id": "end", "effective_from": "2026-11-01T00:00:00+00:00", "terminates": True}]}))
    plan.chmod(0o600)
    window = ("--since", "2026-10-01T00:00:00Z", "--until", "2026-11-01T00:00:00Z", "--billing-plan", str(plan))

    def list_cost():
        windows = _report(capsys, *window)["internal_billing"]["windows"]
        return sum(float(w["list_cost_usd"]) for w in windows if w.get("list_cost_usd") is not None)

    assert list_cost() == 20
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    assert list_cost() == 40


def test_03_default_measure_is_identical_with_and_without_subagents(home, capsys):
    before = _measure(capsys)
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"), "{broken")
    (_subagents(home) / "agent-b.jsonl").write_bytes(b"\xff\xfe\n")
    assert _measure(capsys) == before
    assert before["accounting_basis"] == BASIS
    assert before["total"]["totals"]["tokens"] == M


def test_04_measure_opt_in_counts_subagents_under_another_basis(home, capsys):
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    _write(home / "other" / "subagents" / "agent-x.jsonl", _msg("x", sid="other"))
    payload = _measure(capsys, "--include-subagents")
    assert payload["sessions"][SID]["totals"]["tokens"] == 2 * M
    assert payload["accounting_basis"] == BASIS + "+claude-subagents"
    assert payload["protocol_version"] == "measure/v1"


def test_05_message_in_parent_and_subagent_files_is_counted_once(home, capsys):
    # "parent" is copied into both subagent files; "a" is shared by the two.
    _write(_subagents(home) / "agent-a.jsonl", _msg("parent", output=1, final=False), _msg("parent"), _msg("a"))
    _write(_subagents(home) / "agent-b.jsonl", _msg("parent"), _msg("a"), _msg("b"))
    report = _report(capsys)
    assert _tokens(report) == 3 * M
    assert report["data_quality"]["duplicate_rows_skipped"] == 4
    assert report["data_quality"]["conflicting_duplicate_groups"] == 0


def test_05_the_session_file_copy_wins_over_the_subagent_copy(home, capsys):
    _write(_subagents(home) / "agent-a.jsonl", _msg("parent", output=5 * M))
    assert _tokens(_report(capsys)) == M


def test_05_session_files_are_still_not_deduplicated_against_each_other(home, capsys):
    _write(home / "resumed.jsonl", _msg("parent", sid="resumed"))
    assert _tokens(_report(capsys)) == 2 * M


def test_06_damaged_subagent_logs_are_counted_not_dropped(home, capsys):
    bad_message = json.dumps({"type": "assistant", "sessionId": SID, "message": "text"})
    _write(_subagents(home) / "agent-a.jsonl", "{broken", "[1]", bad_message, _msg("a"))
    (_subagents(home) / "agent-b.jsonl").write_bytes(b"\xff\xfe\n")
    report = _report(capsys)
    assert _tokens(report) == 2 * M
    assert report["data_quality"]["malformed_events"] == 3
    assert report["data_quality"]["skipped_files"] == 1


def test_06_damaged_session_files_are_counted_not_dropped(home, capsys):
    _write(home / "partial.jsonl", "[1]", _msg("a", sid="partial"))
    (home / "binary.jsonl").write_bytes(b"\xff\xfe\n")
    for payload in (_report(capsys), _measure(capsys)):
        assert payload["data_quality"]["malformed_events"] == 1
        assert payload["data_quality"]["skipped_files"] == 1


def test_06_symlinked_directory_below_subagents_is_not_followed(home, capsys):
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    (_subagents(home) / "loop").symlink_to(_subagents(home), target_is_directory=True)
    cli.main(["doctor"])
    assert "(1 session files, 1 subagent files)" in capsys.readouterr().out


def test_06_old_subagent_file_outside_the_window_is_skipped(home):
    # The old file is unreadable as UTF-8: reading it would count as skipped.
    old = _write(_subagents(home) / "agent-old.jsonl", _msg("old"))
    old.write_bytes(b"\xff\xfe\n")
    os.utime(old, (1788220800, 1788220800))  # 2026-09-01
    _write(_subagents(home) / "agent-new.jsonl", _msg("new"), _msg("early", at="2026-09-01T00:00:00Z"))
    since = datetime(2026, 9, 30, tzinfo=timezone.utc)
    result = read_claude_facts(home.parent, include_subagents=True, since_utc=since)
    assert sum(f.tokens for f in result.facts) == 2 * M
    assert result.skipped_files == 0


@needs_permissions
def test_06_unlistable_project_directory_does_not_stop_the_report(home, capsys):
    locked = home.parent / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        report = _report(capsys)
        cli.main(["doctor"])
    finally:
        locked.chmod(0o700)
    assert _tokens(report) == M
    assert report["data_quality"]["skipped_files"] == 1


@needs_permissions
def test_06_unlistable_subagent_directory_is_reported(home, capsys):
    locked = _subagents(home) / "workflows"
    _write(locked / "agent-b.jsonl", _msg("b"))
    locked.chmod(0)
    try:
        report = _report(capsys)
    finally:
        locked.chmod(0o700)
    assert _tokens(report) == M
    assert report["data_quality"]["skipped_files"] == 1


def test_07_without_subagent_logs_both_ranges_give_the_same_result(home):
    # A session directory without subagents/ is ordinary, not an error.
    (home / SID / "tool-results").mkdir(parents=True)
    projects = home.parent
    default, included = read_claude_facts(projects), read_claude_facts(projects, include_subagents=True)
    assert default == included
    assert included.skipped_files == 0


def test_07_reader_api_default_leaves_subagents_out(home):
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    assert sum(f.tokens for f in read_claude_facts(home.parent).facts) == M


def test_08_doctor_shows_subagent_files_separately(home, capsys):
    _write(_subagents(home) / "agent-a.jsonl", _msg("a"))
    _write(_subagents(home) / "deep" / "agent-b.jsonl", _msg("b"))
    cli.main(["doctor"])
    assert "(1 session files, 2 subagent files)" in capsys.readouterr().out
