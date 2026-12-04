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

## 🧱 アーキテクチャ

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

Mneme -X-> 任意の具体的な Harness
```

## 🔄 メモリのライフサイクル

1. ホストは global、project、thread のいずれかで安定した scope id を選びます。
2. セッション開始時に active、未期限切れ、検証済みの note から有界 Bootstrap を構築します。
3. ホストはユーザー要求、Agent ターン、ツール結果を append-only evidence として記録します。
4. 検索は memory と evidence を横断し、現在表示可能な source だけを返します。
5. 正確な読み取りには行範囲、event index、content hash を使います。
6. citation と検索/読み取りイベントは usage ledger に記録されます。
7. セッション終了時に `seal_session()` を呼び、evidence を再構築して Dreaming を enqueue します。
8. Dreaming は generation 検証済み patch を note、index、Bootstrap に適用します。

```mermaid
sequenceDiagram
    participant H as Host Harness
    participant M as Mneme
    participant W as Workspace
    participant D as Dreaming
    H->>M: start_session(scope_id)
    M->>W: load visible notes
    M-->>H: bounded Bootstrap
    H->>W: append evidence
    H->>M: search(query)
    M->>W: routes + visibility filters
    M-->>H: hits + citations
    H->>M: read(citation)
    M-->>H: exact source + content hash
    H->>M: seal_session()
    M->>W: rebuild evidence index
    M->>D: queue Dreaming job
    D->>W: snapshot + validate patch
    D->>W: commit notes and indexes
    D-->>M: generation update
```

## 📁 データレイアウト

```text
<scope>/
├── notes/ topics/ wiki/ playbooks/ inbox/   # editable Markdown
├── MEMORY.md                                # compact navigation map
├── evidence/sessions/                       # append-only source evidence
├── archive/                                 # archived material
└── .meta/
    ├── memory.sqlite                        # metadata, lifecycle, FTS, usage
    ├── scope.lock                           # one writer per scope
    ├── revisions/<note-id>/000001.md        # note-body revisions
    └── dream-jobs/                          # Dreaming leases and jobs
```

Markdown と evidence は監査可能な永続データで、SQLite index は再構築可能な派生物です。絶対パス、`..`、backslash、symlink escape は拒否されます。

## 🔎 検索パイプライン

| Route | 検索対象 | 主な用途 |
| --- | --- | --- |
| `memory_fts` | Markdown memory units | path、heading、本文の lexical 検索 |
| `evidence_event_fts` | raw evidence event | 完全な session と tool output の復元 |
| `evidence_element_fts` | accessibility/structured element | page、control、atomic fact |
| `semantic_memory` | memory vector | 同義語と意味検索 |
| `semantic_evidence` | evidence event vector | semantic event recall |
| `semantic_element` | element vector | 細粒度 UI と構造化 recall |
| `memory_recent` | 明示的な時間窓内の memory unit | memory 更新時刻による recall |
| `evidence_recent` | 明示的な時間窓内の evidence event | event 時刻による recall |
| `memory_hierarchy` | Markdown heading の親子と兄弟 | section 階層の拡張 |
| `memory_graph` | link、backlink、明示的な supersession | 関係候補の拡張 |
| `evidence_hierarchy` | parent event と atomic element | evidence の親子・兄弟拡張 |

route budget が候補数を制限し、lexical、semantic、temporal、hierarchy、graph の順位を RRF で融合します。任意の reranker は RRF 後の bounded top-N だけを処理します。inactive、expired、変更後に未検証の record は除外され、任意機能の failure は diagnostic のみを返して lexical route を止めません。各 `SearchHit` は説明用の route contribution、rerank score、relation provenance を保持します。

```mermaid
flowchart LR
    Q["Query"] --> R["Candidate routes<br/>FTS · semantic · temporal · hierarchy · graph"]
    R --> F["RRF fusion"]
    F --> X{"Reranker enabled?"}
    X -->|yes| RR["Bounded top-N rerank"]
    X -->|no| S["Deterministic selection"]
    RR --> S
    S --> D["Visibility + source dedupe"]
    D --> N["Optional neighbor expansion"]
    N --> P["Page + diagnostics"]
```

## 🌙 Dreaming トランザクション

Dreaming は二段階です。

1. Stage A が session evidence を読み、memory patch を提案します。
2. Stage B が base generation、note revision、evidence ref、lifecycle を検証します。
3. engine は scope lock と snapshot の下で create、update、supersede、delete を単一 transaction で適用します。
4. commit 後に影響 index を再構築し、generation 変更で古い Bootstrap と cache を無効化します。
5. per-scope lease が二重 worker を防ぎ、timeout/crash は stale patch の再適用ではなく repair に移します。

モデルは候補だけを提案し、状態遷移、競合検査、最終 commit は決定的なコードが担当します。

```mermaid
sequenceDiagram
    participant A as Stage A
    participant B as Stage B
    participant S as Snapshot + Store
    participant I as Indexes
    A->>S: read session evidence
    A->>B: candidate patch
    B->>S: verify generation, refs, lifecycle
    B->>S: capture rollback snapshot
    B->>S: apply patch in one transaction under scope lock
    S->>I: rebuild affected indexes
    I-->>B: new generation
    B-->>A: applied receipt or repair
```

## 🔌 Harness 契約

- 各 memory boundary に安定して再現可能な `scope_id` を渡します。
- user request、turn、tool result、agent completion、error evidence を記録します。
- Bootstrap を低権威の背景として注入し、現在の指示を上書きさせません。
- search、list、read、remember、forget tool を公開し、write/delete の承認は host が担当します。
- `<mneme-memory-citation>` を解析して usage を記録し、ユーザー表示から block を除去します。
- session 完了時に `seal_session()` を呼び、background worker が Dreaming を drain します。
- route diagnostics、omitted notes、semantic degradation、generation conflict を log に残します。

## 🔒 セキュリティ境界

- workspace path は一つの scope 内に制限し、symlink、`.meta`、evidence 書き込みを拒否します。
- 永続化テキストは API key、private key、JWT、メール、一般的な prompt injection を scan します。
- 削除は lifecycle state を先に commit し、古い citation や cache から本文を返せないようにします。
- sandbox、permission、tool approval は Harness の責務で、Mneme は置き換えません。
- `MnemeCore.export()`、lifecycle audit、revision、Dreaming snapshot が監査と復旧を支えます。

## 🎯 なぜ Mneme か

### 結論より先に証拠

編集可能なメモは、不変の原証拠と結びついたままにできます。根拠を確認できる状態を保ちながら、メモリを更新できます。

### メモリは Harness から独立

Mneme は公開 API、Provider 転送、保存形式、検索パイプラインを自ら持ちます。Harness は消費者であり、メモリコアの所有者ではありません。

### 復元可能な設計

Markdown メモ、SQLite インデックス、ライフサイクル、revision、tombstone、generation 検査、Dreaming snapshot により、監査と復元が可能です。

## ✨ 提供する機能

- ユーザー要求、Agent ターン、ツール結果、ホスト観測の append-only evidence。
- revision、ライフサイクル、優先度、有効期限、tombstone を持つ Markdown メモ。
- 再構築可能な SQLite FTS と任意のセマンティック検索。
- 上限付き Bootstrap と正確な行指定読み取り。
- memory citation と検索・利用の計測。
- lease、retry、crash recovery を備えたトランザクション型 Dreaming。
- Anthropic、Gemini、OpenAI-compatible、OpenAI Responses 用の独立 Mneme AI 層。
- 決定論的 release gate と LongMemEval-V2 ツール。

## 🚀 クイックスタート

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

## 🐍 Python API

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

## 🧩 メモリモデル

| 層 | 役割 | 権威 |
| --- | --- | --- |
| Evidence | セッション、ツール、外部入力の不変観測 | 一次情報 |
| Notes | revision とライフサイクルを持つ Markdown メモリ | 解釈済みメモリ |
| Indexes | FTS と任意のセマンティック表現 | 再構築可能な派生物 |
| Bootstrap | ホストへ注入する予算付きメモリマップ | 有界な投影 |
| Dreaming | Evidence から Notes へのトランザクション整理 | 監査済み変更 |

ライフサイクルは `active`、`stale`、`superseded`、`archived`、`deleted` です。hard delete は generation を進め、古い投影と検索結果を無効化します。

## 🧪 評価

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

## ⚠️ 現在の制限

- 検索は lexical 優先で、セマンティック検索は embedding provider に依存します。
- scope ごとに SQLite を一つ使い、主に単一 writer 向けです。
- Dreaming の自動起動と複数 note scope consolidation は未完成です。
- `MEMORY.md` は維持されますが、すべてのホスト Bootstrap には未統合です。
- 安全性スキャンはルールベースで、完全な policy engine ではありません。
- 大規模 scope の性能はまだ系統的に benchmark されていません。

## 📚 ドキュメント

| ドキュメント | 内容 |
| --- | --- |
| [設計](../design.md) | アーキテクチャ、ライフサイクル、検索、Dreaming、制約 |
| [評価ガイド](../../bench/README.md) | LongMemEval-V2 adapter と分析ツール |
| [InsightMem ノート](../insightmem.md) | 関連メモリシステム研究 |
| [Resurface ノート](../resurface.md) | 検索サービス研究 |
| [研究索引](../research/README.md) | Benchmark 証拠と設計監査 |

## 🤝 コントリビューション

メモリ領域のロジックは `mneme/`、Harness 固有処理は adapter、benchmark 制御は `bench/` に置きます。契約変更時はライフサイクル、永続化、検索、復旧テストを追加してください。

## ⚖️ License

MIT
