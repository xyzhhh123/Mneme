<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
  <img src="docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**面向 AI Agent 的证据驱动长期记忆系统。**

Mneme 把 Agent 应该长期记住的内容保存下来，并在以后通过证据重新找回。它是记忆运行时，不是 Agent 循环本身。

[English](docs/readme/en.md) · [中文](README.md) · [日本語](docs/readme/ja.md) · [한국어](docs/readme/ko.md) · [Español](docs/readme/es.md) · [Français](docs/readme/fr.md) · [Deutsch](docs/readme/de.md)

</div>

Mneme 为 Agent 提供持久记忆，但不接管 Agent。宿主 Harness 负责轮次、工具、权限、上下文注入和模型选择；Mneme 负责这些决策背后的长期状态。

## 🧱 架构

```text
┌─────────────────────────────────────────────────────────────┐
│ Host Harness                                                │
│ Agent 循环 · 工具 · 权限 · 上下文注入                       │
└──────────────────────────────┬──────────────────────────────┘
                               │ Harness Adapter
┌──────────────────────────────▼──────────────────────────────┐
│ Mneme 公共 API                                              │
├─────────────────────────────────────────────────────────────┤
│ MnemeCore · RetrievalService · BootstrapBuilder · Usage     │
├──────────────────────┬──────────────────────┬───────────────┤
│ Domain / Lifecycle   │ Storage / Snapshot   │ Mneme AI       │
│ Evidence / Notes     │ SQLite / Markdown    │ Provider 层    │
│ Retrieval / Index    │ Dreaming Scheduler   │ Streaming      │
└──────────────────────┴──────────────────────┴───────────────┘
```

依赖方向只有一个：

```text
Host Harness -> Mneme Adapter -> Mneme 公共 API

Mneme -X-> 任何具体 Harness
```

## 🔄 一次记忆的生命周期

1. 宿主按 global、project 或 thread 选择稳定的 scope id。
2. 会话开始时，Mneme 从 active、未过期且已验证的笔记构建有界 Bootstrap。
3. 宿主把用户请求、Agent 轮次和工具结果写成 append-only evidence。
4. 查询时，Mneme 在 memory 与 evidence 之间做路由检索，只返回当前可见的来源。
5. 模型需要精确内容时，通过行号、event index 和 content hash 读取原文。
6. citation 与检索/读取记录进入 usage ledger。
7. session 结束后，宿主调用 `seal_session()` 重建 evidence index 并排队 Dreaming。
8. Dreaming 在 generation 保护下生成 patch，更新笔记、索引和 Bootstrap。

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

## 📁 数据布局

```text
<scope>/
├── notes/ topics/ wiki/ playbooks/ inbox/   # 可编辑 Markdown
├── MEMORY.md                                # 小型导航地图
├── evidence/sessions/                       # append-only 源证据
├── archive/                                 # 归档内容
└── .meta/
    ├── memory.sqlite                        # 元数据、生命周期、FTS、usage
    ├── scope.lock                           # 单 scope 写锁
    ├── revisions/<note-id>/000001.md        # 正文修订
    └── dream-jobs/                          # Dreaming lease 与 job 状态
```

Markdown 与 evidence 是可审查的持久数据；SQLite 索引是可重建派生物。路径解析会拒绝绝对路径、`..`、反斜杠和 symlink 越界。

## 🔎 检索管线

| Route | 搜索对象 | 主要用途 |
| --- | --- | --- |
| `memory_fts` | Markdown memory units | 路径、标题、正文词法检索 |
| `evidence_event_fts` | 原始 evidence event | 找回完整会话与工具输出 |
| `evidence_element_fts` | 可访问性/结构化 element | 页面、控件和原子事实 |
| `semantic_memory` | memory 向量 | 同义与语义召回 |
| `semantic_evidence` | evidence event 向量 | 语义事件召回 |
| `semantic_element` | element 向量 | 细粒度界面与结构化召回 |
| `memory_recent` | 显式时间窗内的 memory units | 按记忆更新时间召回 |
| `evidence_recent` | 显式时间窗内的 evidence events | 按事件时间召回 |
| `memory_hierarchy` | Markdown heading 父子与兄弟 | 章节层级扩展 |
| `memory_graph` | links、backlinks 与显式替代关系 | 关系候选扩展 |
| `evidence_hierarchy` | parent event 与原子 elements | evidence 父子与同级扩展 |

候选集由 route budget 控制，lexical、semantic、时间、层级和图关系排名使用 RRF 融合；可选 reranker 只在 RRF 后处理有界 top-N。默认过滤 inactive、expired 和正文 hash 已变化的未验证记录；可选能力失败只产生诊断，不阻断 lexical 主链路。最终的 `SearchHit` 保留 route contribution、重排分数和关系来源，便于解释为什么返回它。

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

## 🌙 Dreaming 事务

Dreaming 分为 Stage A 和 Stage B：

1. Stage A 读取一个 session 的 evidence，生成候选记忆 patch。
2. Stage B 校验 base generation、note revision、evidence ref 和生命周期。
3. 引擎在 scope lock 下生成 snapshot，并以单事务应用新增、更新、替代和删除。
4. 提交后重建受影响索引；generation 变化使旧 Bootstrap 和缓存失效。
5. 调度器使用 per-scope lease；超时或崩溃会把 running job 转为 repair，而不是重复应用旧 patch。

模型只负责提出候选，状态转换、冲突检查和最终提交由确定性代码完成。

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

## 🔌 Harness 接入契约

- 为每个记忆边界提供稳定、可复现的 `scope_id`。
- 捕获至少 user request、turn、tool result、agent completion 和 error evidence。
- 将 Bootstrap 标记为低权威背景，不能覆盖当前系统与用户指令。
- 给模型暴露 search、list、read、remember 和 forget 工具；写入与删除由宿主审批。
- 查询后解析 `<mneme-memory-citation>`，记录 citation，再从用户可见输出中移除。
- 会话完成时调用 `seal_session()`；后台 worker 负责 Dreaming drain。
- 把 route diagnostics、omitted notes、语义降级和 generation conflict 写入宿主日志。

## 🔒 安全边界

- 所有 workspace 路径都限制在一个 scope 内，并拒绝 symlink、`.meta` 和 evidence 写入。
- 持久化正文会扫描 API key、私钥、JWT、邮箱和常见 prompt injection。
- 删除先提交生命周期状态，再移除正文；旧 citation 与缓存不能继续返回内容。
- 权限、沙箱和工具审批属于 Harness；Mneme 不替代它们。
- `MnemeCore.export()`、lifecycle audit、revision 和 Dreaming snapshot 提供审计与恢复入口。

## 🎯 为什么是 Mneme

### 先证据，后结论

每条可修改的记忆都可以关联不可变的原始证据。记忆正文可以演进，但支撑它的来源保留下来，便于核查。

### 记忆不依附某个 Harness

Mneme 有自己的公共 API、Provider 传输、存储格式和检索管线。Harness 只是消费方，不是记忆核心的所有者。

### 默认可恢复

Markdown 笔记、SQLite 索引、生命周期、修订历史、tombstone、generation 检查和 Dreaming snapshot，让系统可检查、可重建，而不是一个不透明的 embedding 仓库。

## ✨ 提供什么

- append-only evidence：用户请求、Agent 轮次、工具结果和宿主提供的观察。
- Markdown 记忆笔记：修订、生命周期、优先级、有效期和 tombstone 元数据。
- 可重建 SQLite FTS 索引，以及可选的语义检索。
- 有界 Bootstrap 上下文和精确行号读取。
- 记忆 citation 与检索/使用计量。
- 带调度租约、重试和崩溃恢复的事务式 Dreaming。
- 独立的 Mneme AI 层，支持 Anthropic、Gemini、OpenAI-compatible 和 OpenAI Responses。
- 确定性 release-gate 评估和 LongMemEval-V2 工具。

## 🚀 快速开始

Mneme 需要 Python 3.13 或更高版本。

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

在其他项目中安装：

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

创建并索引一条持久记忆：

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

主要公共入口：

- `ScopeWorkspace` 与 `scope_directory()`
- `MemoryStore`
- `MemoryIndex` 与 `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`、`DreamingService` 与 `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

宿主可以组合底层服务，也可以直接使用 `MnemeCore` 门面。

## 🧩 记忆模型

| 层级 | 作用 | 权威性 |
| --- | --- | --- |
| Evidence | 保存会话、工具和外部导入的不可变观察 | 第一来源 |
| Notes | 带修订和生命周期状态的 Markdown 记忆 | 解释后的记忆 |
| Indexes | FTS 与可选语义检索表示 | 可重建派生数据 |
| Bootstrap | 注入宿主上下文的有界记忆地图 | 有界投影 |
| Dreaming | 从 Evidence 事务式整理 Notes | 审计后的变更 |

生命周期包括 `active`、`stale`、`superseded`、`archived` 和 `deleted`。硬删除会递增 generation，使旧投影和搜索结果失效。

## 🧪 评估

运行确定性 release gate：

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

也可以直接查看结构化报告：

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

评估覆盖 active note 检索、stale/deleted 排除、scope 隔离、evidence 搜索和 Bootstrap 使用优先级。

LongMemEval-V2 适配器、路线分析、并行执行和 release manifest 位于 [`bench/`](bench/README.md)。它们针对外部 benchmark checkout 运行，不进入记忆核心。

初始独立版本的本地测试结果：

```text
173 passed, 1 skipped
```

## ⚠️ 当前限制

- 检索以 lexical 为主；语义召回依赖 embedding provider。
- 每个 scope 使用一个 SQLite，主要按单写者优化。
- Dreaming 的自动触发和多 note scope consolidation 尚未完成。
- `MEMORY.md` 是可维护表示，但还没有进入所有宿主的 Bootstrap。
- 安全扫描是规则系统，不是完整策略引擎。
- 超大 scope 的索引与查询性能仍需要系统 benchmark。

## 📚 文档

| 文档 | 内容 |
| --- | --- |
| [设计](docs/design.md) | 架构、生命周期、检索、Dreaming 与约束 |
| [评测指南](bench/README.md) | LongMemEval-V2 适配器和分析工具 |
| [InsightMem 笔记](docs/insightmem.md) | 相关记忆系统研究 |
| [Resurface 笔记](docs/resurface.md) | 检索服务研究 |
| [研究索引](docs/research/README.md) | Benchmark 证据与设计审计 |

## 🤝 贡献

记忆领域逻辑放在 `mneme/`，Harness 行为放在适配层，benchmark 控制流放在 `bench/`。修改这些契约时，应同步补充生命周期、持久化、检索和故障恢复测试。

## ⚖️ License

MIT
