# GPT-5.6 Terra / Luna の値下げと期間別 credits（spec v1）

- intent: `I-2026-12-31-gpt-5-6-price-cut`、risk: medium
- **人間レビュー帯: 該当**（catalog の形式を変え、複数の集計経路が同じ単価を使う）。方式、credits の値下げ日を 7/30 とみなすこと、TEST-01〜05 は 2026-12-31 にユーザーが承認済み

## 1. 背景

公式 API changelog の Jul 30 は「Starting July 30, GPT-5.6 Luna costs 80% less, while GPT-5.6 Terra costs 20% less.」と記す。
catalog は両モデルを 2026-07-01 からの 1 期間で持ち、値下げ前の単価のままだった。
`credits_per_mtok` はモデルに 1 組だけで期間を持てないため、USD だけ期間を足すと credits が合わなくなる。

## 2. 要件（EARS）

- **RULE-01**: 発生日が 2026-07-30T00:00:00Z 以降の時、`gpt-5.6-terra` は 2.00 / 0.20 / 12.00 USD（50 / 5 / 300 credits）、`gpt-5.6-luna` は 0.20 / 0.02 / 1.20 USD（5 / 0.5 / 30 credits）で計算する（入力 / cache read / 出力、per 1M tokens）。
- **RULE-02**: それより前は、USD と credits とも変更前の値で計算する。
- **RULE-03**: 上の 2 モデル以外の entry は変えない。
- **RULE-04**: 期間に `credits_per_mtok` がある時、その期間ではモデルの `credits_per_mtok` の代わりに使う。無い時はモデルの値を使う。
- **RULE-05**: 期間の `credits_per_mtok` は `schema_version` `"4"` だけで許す。`"1"`〜`"3"` の catalog にある時、または 5 項目がちょうどそろったオブジェクトでない時、値が小数の文字列でも `null` でもない時は、読込みを拒否する。`"4"` の期間に未知の項目がある時も拒否する（項目名の誤りで旧 credits に戻るのを防ぐ）。
- **RULE-06**: `"4"` は `"3"` までの機能（`prompt_tiers`、`promotions`、`fast_multiplier` の文字列限定）をすべて引き継ぐ。
- **RULE-07**: 同梱 catalog は `"4"` にする。0.6.1 以前は未対応の形式として拒否する。

## 3. 設計判断

- D1: 期間の行は書き換えず、既存の期間に `effective_until` を入れて新しい期間を足す。
- D2: 公式ページに credits の値下げ日は無い。新 credits × 0.04 が新 USD と一致するため、USD と同じ日とみなし、推定であることを catalog の notes と CHANGELOG に書く。
- D3: 値下げの時刻は公開されていないので、repo の規則どおり 00:00:00Z とする。
- D4: credits を USD から導出する方式は、credits と USD が比例しないモデルが出た時に誤るため採らない。
- D5: 0.6.1 と同じ日の変更なので `catalog_version` は `2026-12-31.1` にし、公開済みの catalog と区別する。
- 対象外: GPT-5.6 Sol の期間限定価格、GPT-5.6 系の Fast 倍率。

## 4. 依存と経路の対照表

- DEP-01: 期間別 credits の適用（`price_fact`） / DEP-02: schema `"4"` の受理 / DEP-03: 新しい期間

| 経路 | DEP-01 | DEP-02 | DEP-03 | テスト |
|---|---|---|---|---|
| PATH-01 `report` | 参照する | 参照する | 参照する | TEST-05 |
| PATH-02 `report --billing-plan` | 参照する（計画の対象は Claude だけ） | 参照する | 参照する | TEST-05 |
| PATH-03 `measure` | 参照する | 参照する | 参照する | TEST-05 |
| PATH-04 `export` | 参照しない（金額を出さない） | 参照しない | 参照しない | TEST-05（件数のみ） |
| PATH-05 `--rates` の自前 catalog（`"1"`〜`"3"`） | モデルの値を使う | 従来どおり | なし | TEST-04、既存テスト |
| PATH-06 `promotions` 付きの catalog | 参照する | `"3"` と `"4"` | 参照する | test_promotions.py |
| PATH-07 0.6.1 以前の agent-cost | — | 拒否する | — | 手動確認 |

## 5. シナリオ

```gherkin
Scenario: TEST-01 値下げ日以降は新しい単価
  When 2026-07-30T00:00:00Z とそれ以降の利用を計算する
  Then USD と credits が新しい単価になる

Scenario: TEST-02 値下げ前は従来の単価
  When 2026-07-29T23:59:59.999999Z の利用を計算する
  Then USD と credits が変更前と一致する

Scenario: TEST-03 他のモデルは変わらない
  Then 期間別 credits を持つのは 2 モデルだけで、他の entry は変更前と一致する

Scenario: TEST-04 旧形式と不正な形を拒否する
  Given 期間別 credits を持つ "1" 〜 "3" の catalog、または項目の過不足がある "4" の catalog
  When 読み込む
  Then RatesValidationError になる

Scenario: TEST-05 経路ごとの結果がそろう
  Given 値下げ前と後に 1M tokens ずつ使った session がある
  When report、report --billing-plan、measure、export を実行する
  Then report と measure の合計は 4.50 USD / 112.5 credits で、export は 2M tokens になる
```
