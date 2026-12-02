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

## 架构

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

Mneme -X-> Gradus 或任何具体 Harness
```

## 为什么是 Mneme

### 先证据，后结论

每条可修改的记忆都可以关联不可变的原始证据。记忆正文可以演进，但支撑它的来源保留下来，便于核查。

### 记忆不依附某个 Harness

Mneme 有自己的公共 API、Provider 传输、存储格式和检索管线。Gradus 只是消费方之一，不是记忆核心的所有者。

### 默认可恢复

Markdown 笔记、SQLite 索引、生命周期、修订历史、tombstone、generation 检查和 Dreaming snapshot，让系统可检查、可重建，而不是一个不透明的 embedding 仓库。

## 提供什么

- append-only evidence：用户请求、Agent 轮次、工具结果和宿主提供的观察。
- Markdown 记忆笔记：修订、生命周期、优先级、有效期和 tombstone 元数据。
- 可重建 SQLite FTS 索引，以及可选的语义检索。
- 有界 Bootstrap 上下文和精确行号读取。
- 记忆 citation 与检索/使用计量。
- 带调度租约、重试和崩溃恢复的事务式 Dreaming。
- 独立的 Mneme AI 层，支持 Anthropic、Gemini、OpenAI-compatible 和 OpenAI Responses。
- 确定性 release-gate 评估和 LongMemEval-V2 工具。

## 快速开始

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

## Python API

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

## 记忆模型

| 层级 | 作用 | 权威性 |
| --- | --- | --- |
| Evidence | 保存会话、工具和外部导入的不可变观察 | 第一来源 |
| Notes | 带修订和生命周期状态的 Markdown 记忆 | 解释后的记忆 |
| Indexes | FTS 与可选语义检索表示 | 可重建派生数据 |
| Bootstrap | 注入宿主上下文的有界记忆地图 | 有界投影 |
| Dreaming | 从 Evidence 事务式整理 Notes | 审计后的变更 |

生命周期包括 `active`、`stale`、`superseded`、`archived` 和 `deleted`。硬删除会递增 generation，使旧投影和搜索结果失效。

## 评估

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

## Gradus 集成

Mneme 从 Gradus 中拆出，并保持 Harness 中立。依赖方向是：

```text
Gradus -> Mneme
```

Gradus 负责适配层：session evidence 捕获、记忆工具、上下文注入、Web UI、权限和审批。Mneme 负责存储、检索、生命周期、citation 和 Dreaming。

## 当前限制

- 检索以 lexical 为主；语义召回依赖 embedding provider。
- 每个 scope 使用一个 SQLite，主要按单写者优化。
- Dreaming 的自动触发和多 note scope consolidation 尚未完成。
- `MEMORY.md` 是可维护表示，但还没有进入所有宿主的 Bootstrap。
- 安全扫描是规则系统，不是完整策略引擎。
- 超大 scope 的索引与查询性能仍需要系统 benchmark。

## 文档

| 文档 | 内容 |
| --- | --- |
| [设计](docs/design.md) | 架构、生命周期、检索、Dreaming 与约束 |
| [评测指南](bench/README.md) | LongMemEval-V2 适配器和分析工具 |
| [InsightMem 笔记](docs/insightmem.md) | 相关记忆系统研究 |
| [Resurface 笔记](docs/resurface.md) | 检索服务研究 |
| [研究索引](docs/research/README.md) | Benchmark 证据与设计审计 |

## 贡献

记忆领域逻辑放在 `mneme/`，Harness 行为放在适配层，benchmark 控制流放在 `bench/`。修改这些契约时，应同步补充生命周期、持久化、检索和故障恢复测试。

## License

MIT
