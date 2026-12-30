# Claude subagent ログの集計（spec v1）

- intent: `I-2026-12-31-claude-subagent-reader`、risk: medium
- **人間レビュー帯: 該当**（複数の集計経路が同じ reader を共有する）。経路の扱いと TEST-01〜07 は 2026-12-31 にユーザーが承認済み

## 1. 背景

Claude Code は subagent の transcript を `<projects>/<project>/<session>/subagents/` 以下に書く。
`iter_project_files` は `<projects>/<project>/*.jsonl` だけを列挙するため、この利用は `report` に出ない
（2026-12-08〜12-31 で約 37M tok、約 $49）。subagent 行の `sessionId` は親 session の id と同じなので、
単純に列挙へ加えると `measure --session-id <親>` の値も変わる。

## 2. 要件（EARS）

- **RULE-01**: `report` / `export` で Claude を集計する時、reader は `<project>/<session>/subagents/` 以下（入れ子を含む）の `*.jsonl` を読み、親ログと同じ dedup 規則と単価で計上する。
- **RULE-02**: 同じ `(message.id, requestId)` の組が親ログと subagent ログの両方、または複数の subagent ログにある時、reader は 1 回だけ計上し（親ログを優先）、除いた行数を `duplicate_rows_skipped` に加える。親ログ同士の扱い（ファイルごとの dedup）は変えない。
- **RULE-03**: `--include-subagents` を付けない `measure` は subagent ログを読まない。出力は subagent ログの有無（壊れたものを含む）で変わらず、`accounting_basis` は `agent-cost-raw-total/v2` のまま。
- **RULE-04**: `measure --include-subagents` は subagent を親の session id に計上し、`accounting_basis` を `agent-cost-raw-total/v2+claude-subagents` にする。
- **RULE-05**: subagent のファイルまたはディレクトリが読めない時（権限、不正な UTF-8）は `skipped_files`、JSON として壊れた行とオブジェクトでない行は `malformed_events` に数え、残りの集計を続ける。同じ耐性は親ログにも適用する（従来は不正な UTF-8 とオブジェクトでない行で異常終了した）。
- **RULE-06**: subagent ログが無い環境では、`report` / `export` / `measure` の数値は変更前と一致する。
- **RULE-07**: Python API `read_claude_facts` は `include_subagents` の既定を `False` とし、既存の呼び出しの結果を変えない。
- **RULE-08**: `doctor` は subagent のファイル数を session のファイル数と分けて示す。

## 3. 設計判断

- D1: `Fact` に出所の項目を足さない。`export` の行の形が変わらず、`measure` は読む範囲で区別できる。
- D2: `sessionId` を欠く subagent 行は、ディレクトリ名から推測せず `session_id=None` のまま出す（`report` には入り、`measure` には入らない）。実データでの該当は 0 件。
- D3: 既定の `measure` を変えない。lane は `accounting_basis` の異なる実績を比較しないため、既定を変えると蓄積した基準値が使えなくなる。
- D4: `subagents/` より下のシンボリックリンクのディレクトリはたどらない（循環を避ける）。

## 4. 依存と経路の対照表

- DEP-01: subagent ファイルの列挙 / DEP-02: ファイルをまたぐ重複排除 / DEP-03: 計上範囲と `accounting_basis` の対応

| 経路 | DEP-01 | DEP-02 | DEP-03 | テスト |
|---|---|---|---|---|
| PATH-01 `report` | 参照する | 参照する | 出力に basis 項目なし | TEST-01, 05, 07 |
| PATH-02 `report --billing-plan` | 参照する（PATH-01 と同じ facts） | 参照する | 同上 | TEST-02 |
| PATH-03 `export` | 参照する | 参照する | 同上 | TEST-01 |
| PATH-04 `measure`（既定） | 参照しない（意図） | 参照しない（意図） | v2 | TEST-03 |
| PATH-05 `measure --include-subagents` | 参照する | 参照する | v2+claude-subagents | TEST-04 |
| PATH-06 `doctor` | 件数のみ | 参照しない | なし | TEST-08 |
| PATH-07 lane の `report --agent codex` | 参照しない | 参照しない | なし | Claude を読まないので不要 |
| 読み取り失敗（全経路） | — | — | — | TEST-06 |

## 5. シナリオ

```gherkin
Scenario: TEST-01 subagent の利用が report と export に入る
  Given 親 session と、subagents/ 直下および入れ子の subagent ログがある
  When report と export を実行する
  Then 3 ファイルすべての tokens と金額が計上される

Scenario: TEST-02 billing plan の list_cost に入る
  Given 有効な billing plan がある
  When report --billing-plan を実行する
  Then list_cost が subagent を含む金額になる

Scenario: TEST-03 measure の既定は変わらない
  Given 同じ親ログで、subagent ログがある環境とない環境
  When --include-subagents 無しで measure を実行する
  Then 出力全体が一致し、accounting_basis は v2 のまま

Scenario: TEST-04 measure の opt-in
  When --include-subagents を付けて measure を実行する
  Then subagent の tokens が親の session id に入り、accounting_basis が v2 と異なる

Scenario: TEST-05 重複は 1 回だけ数える
  Given 同じ (message.id, requestId) が親と 2 つの subagent ログにある
  When report を実行する
  Then 1 回分だけ計上され、除いた行が duplicate_rows_skipped に入る

Scenario: TEST-06 壊れたログを黙って捨てない
  Given 壊れた行、不正な UTF-8 のファイル、読めないディレクトリがある
  When report を実行する
  Then 正常な分は計上され、malformed_events と skipped_files に件数が入る

Scenario: TEST-07 subagent ログが無い環境
  When report / export / measure を実行する
  Then 既存テストと固定窓の実データで、数値が変更前と一致する

Scenario: TEST-08 doctor の表示
  When doctor を実行する
  Then session と subagent のファイル数が別々に出る
```
