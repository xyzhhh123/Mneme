<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**AI Agent のための証拠駆動型長期メモリ。**

Mneme は Agent が長期にわたって覚えておくべき情報を保存し、後から証拠を通じて再発見します。Agent ループそのものではなく、メモリランタイムです。

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme は Agent に永続メモリを提供しますが、Agent 自体を所有しません。ホスト Harness がターン、ツール、権限、コンテキスト注入、モデル選択を担当し、Mneme はその判断の背後にある長期状態を担当します。

## アーキテクチャ

```text
┌─────────────────────────────────────────────────────────────┐
│ Host Harness                                                │
│ Agent loop · tools · permissions · context injection        │
└──────────────────────────────┬──────────────────────────────┘
                               │ Harness Adapter
┌──────────────────────────────▼──────────────────────────────┐
│ Mneme public API                                            │
├─────────────────────────────────────────────────────────────┤
│ MnemeCore · RetrievalService · BootstrapBuilder · Usage     │
├──────────────────────┬──────────────────────┬───────────────┤
│ Domain / Lifecycle   │ Storage / Snapshot   │ Mneme AI       │
│ Evidence / Notes     │ SQLite / Markdown    │ Provider layer │
│ Retrieval / Index    │ Dreaming Scheduler   │ Streaming      │
└──────────────────────┴──────────────────────┴───────────────┘
```

依存方向は一方向です。

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> Gradus or any concrete harness
```

## なぜ Mneme か

### 結論より先に証拠

編集可能なメモは、不変の原証拠と結びついたままにできます。根拠を確認できる状態を保ちながら、メモリを更新できます。

### メモリは Harness から独立

Mneme は公開 API、Provider 転送、保存形式、検索パイプラインを自ら持ちます。Gradus は消費者の一つであり、メモリコアの所有者ではありません。

### 復元可能な設計

Markdown メモ、SQLite インデックス、ライフサイクル、revision、tombstone、generation 検査、Dreaming snapshot により、監査と復元が可能です。

## 提供する機能

- ユーザー要求、Agent ターン、ツール結果、ホスト観測の append-only evidence。
- revision、ライフサイクル、優先度、有効期限、tombstone を持つ Markdown メモ。
- 再構築可能な SQLite FTS と任意のセマンティック検索。
- 上限付き Bootstrap と正確な行指定読み取り。
- memory citation と検索・利用の計測。
- lease、retry、crash recovery を備えたトランザクション型 Dreaming。
- Anthropic、Gemini、OpenAI-compatible、OpenAI Responses 用の独立 Mneme AI 層。
- 決定論的 release gate と LongMemEval-V2 ツール。

## クイックスタート

Mneme には Python 3.13 以降が必要です。

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

別プロジェクトからインストール：

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

永続メモを作成してインデックス：

```python
from mneme import MemoryIndex, MemoryScope, MemoryStore, ScopeWorkspace

workspace = ScopeWorkspace(".mneme/project")
store = MemoryStore(workspace, MemoryScope.PROJECT, "project")

store.create_note(
    "notes/package-manager.md",
    "# Package Manager\n\nUse pnpm in this repository.",
    note_id="package-manager",
)

MemoryIndex(workspace).rebuild(store)
```

## Python API

主要な公開入口：

- `ScopeWorkspace` と `scope_directory()`
- `MemoryStore`
- `MemoryIndex` と `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`、`DreamingService`、`DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

ホストは下位サービスを組み合わせることも、`MnemeCore` facade を使うこともできます。

## メモリモデル

| 層 | 役割 | 権威 |
| --- | --- | --- |
| Evidence | セッション、ツール、外部入力の不変観測 | 一次情報 |
| Notes | revision とライフサイクルを持つ Markdown メモリ | 解釈済みメモリ |
| Indexes | FTS と任意のセマンティック表現 | 再構築可能な派生物 |
| Bootstrap | ホストへ注入する予算付きメモリマップ | 有界な投影 |
| Dreaming | Evidence から Notes へのトランザクション整理 | 監査済み変更 |

ライフサイクルは `active`、`stale`、`superseded`、`archived`、`deleted` です。hard delete は generation を進め、古い投影と検索結果を無効化します。

## 評価

決定論的 release gate を実行：

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

構造化レポートを直接確認：

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

active note 検索、stale/deleted 排除、scope 分離、evidence 検索、Bootstrap 優先度を検証します。

LongMemEval-V2 adapter、route 分析、並列実行、release manifest は [`bench/`](../../bench/README.md) にあります。外部 benchmark checkout に対して実行され、メモリコアには入りません。

初期スタンドアロン版のローカル結果：

```text
173 passed, 1 skipped
```

## Gradus 統合

Mneme は Harness 中立のまま Gradus から分離されました。依存方向は次の通りです。

```text
Gradus -> Mneme
```

Gradus は adapter を担当します。session evidence 捕捉、メモリツール、コンテキスト注入、Web UI、権限、承認です。Mneme は保存、検索、ライフサイクル、citation、Dreaming を担当します。

## 現在の制限

- 検索は lexical 優先で、セマンティック検索は embedding provider に依存します。
- scope ごとに SQLite を一つ使い、主に単一 writer 向けです。
- Dreaming の自動起動と複数 note scope consolidation は未完成です。
- `MEMORY.md` は維持されますが、すべてのホスト Bootstrap には未統合です。
- 安全性スキャンはルールベースで、完全な policy engine ではありません。
- 大規模 scope の性能はまだ系統的に benchmark されていません。

## ドキュメント

| ドキュメント | 内容 |
| --- | --- |
| [設計](../design.md) | アーキテクチャ、ライフサイクル、検索、Dreaming、制約 |
| [評価ガイド](../../bench/README.md) | LongMemEval-V2 adapter と分析ツール |
| [InsightMem ノート](../insightmem.md) | 関連メモリシステム研究 |
| [Resurface ノート](../resurface.md) | 検索サービス研究 |
| [研究索引](../research/README.md) | Benchmark 証拠と設計監査 |

## コントリビューション

メモリ領域のロジックは `mneme/`、Harness 固有処理は adapter、benchmark 制御は `bench/` に置きます。契約変更時はライフサイクル、永続化、検索、復旧テストを追加してください。

## License

MIT
