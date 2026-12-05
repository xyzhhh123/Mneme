# Mneme 多类型 Dreaming 实施计划

## 文档状态

- 状态：实施前提案
- Mneme 基线：`d7e76a4`
- 范围：Mneme Dreaming 多表示生成，以及 Gradus 自动 Dreaming 接线
- 本文只定义计划；本文合入不代表代码实现已经开始

## 1. 结论

当前默认 Dreaming 实际上只能生成 `notes/`。这不是配置问题，也不是宿主缺少一个
custom generator：

- `CandidateDraft` 强制候选路径在 `notes/` 下；
- `CandidateGenerator` 只返回单个候选；
- `DreamingService` 只构造并提交单个 patch；
- 默认 Provider 提示词只请求一条 note；
- `DreamPatch` 不接受空 operation 集；
- Gradus 没有调用 `seal_session()`，也没有 Dreaming worker。

本计划要把默认实现提升为真正的多表示 Dreaming，同时保留
`CandidateGenerator` 作为扩展点。

## 2. 目标

1. 默认 Dreaming 能生成 `notes/` 和 `playbooks/`。
2. scope 级整理能生成和更新 `topics/`、`wiki/`。
3. 一个 session 可以一次产生多个候选，并原子提交为一个 patch。
4. 没有值得保存的内容时，返回成功的空候选批次。
5. 模型不再直接提供任意文件路径；代码根据 kind 和 slug 派生安全路径。
6. Dreaming 默认生成器能看到有界的相关页面摘要，减少重复页面。
7. Gradus 自动执行 `seal_session -> queue -> worker -> Dreaming`，用户只需配置模型。
8. 所有新增行为保持 Harness 中立和向后兼容。

## 3. 非目标

- 不让 `inbox/` 成为 Dreaming 的最终产物。
- 不让模型自由选择任意 workspace 路径。
- 不在本阶段引入 ANN/HNSW 或外部向量数据库。
- 不改变 evidence immutable、scope、lifecycle、verification 和 citation 契约。
- 不把主题页、wiki 或 playbook 的生成逻辑放到 Gradus adapter。

## 4. 表示语义与生成时机

| 类型 | 生成责任 | 生成时机 | 必要条件 |
| --- | --- | --- | --- |
| `notes/` | 默认 session Dreaming | 单个 session 完成 | 有长期事实、决策或约束 |
| `playbooks/` | 默认 session Dreaming | 单个 session 完成 | 有实际流程、命令、测试或完成证据 |
| `topics/` | scope synthesis | 多个 session 后/定时整理 | 多条相关 note，或已有 topic 需更新 |
| `wiki/` | scope synthesis | 多个 session 后/定时整理 | 至少两条记忆存在稳定关系 |
| `inbox/` | capture path | session 进行中 | 尚未确认或尚未整理的输入 |

`inbox/` 不属于后台整理完成后的结果。Dreaming 的 `allowed_kinds` 永远不包含
`MemoryRepresentation.INBOX`。

## 5. 目标架构

```text
Session evidence
  -> session candidate planner
  -> bounded related-page summaries
  -> default CandidateGenerator
  -> CandidateBatch
  -> batch validation
  -> one DreamPatch
  -> atomic apply

Multiple active notes / topic links
  -> scope synthesis job
  -> topic/wiki candidate planner
  -> bounded related-page summaries
  -> CandidateBatch
  -> batch validation
  -> one DreamPatch
```

默认生成覆盖最终页面类型，`CandidateGenerator` 仍允许宿主替换整条候选生成策略。

## 6. 公共数据模型

### 6.1 CandidateAction

```python
class CandidateAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
```

首版不开放 rename、delete、archive、supersede。生命周期操作继续由显式管理 API 或
后续独立候选动作处理。

### 6.2 CandidateDraft

```python
@dataclass(frozen=True, slots=True)
class CandidateDraft:
    action: CandidateAction
    kind: MemoryRepresentation
    title: str
    content: str
    note_id: str | None = None
    slug: str | None = None
    evidence_event_indexes: tuple[int, ...] = ()
    related_note_ids: tuple[str, ...] = ()
    confidence: float = 0.0
    reason: str = ""
```

约束：

- `CREATE` 必须提供 `slug`，不能提供 `note_id`。
- `UPDATE` 必须提供 `note_id`，不能改变 kind。
- `kind` 只能来自调用时的 `allowed_kinds`。
- `content` 必须是非空 Markdown。
- `confidence` 必须在 `[0, 1]`。
- `evidence_event_indexes` 只能引用当前 session 的 event。
- `related_note_ids` 只能引用模型在受限上下文中看到的现有页面。

### 6.3 CandidateBatch

```python
@dataclass(frozen=True, slots=True)
class CandidateBatch:
    candidates: tuple[CandidateDraft, ...]
```

空 tuple 是合法结果，表示没有值得长期保存的内容。

### 6.4 ExistingPageSummary

```python
@dataclass(frozen=True, slots=True)
class ExistingPageSummary:
    note_id: str
    path: str
    kind: MemoryRepresentation
    title: str
    revision: int
    excerpt: str
    heading_path: tuple[str, ...] = ()
```

只给模型摘要、路径、类型、revision 和相关 heading，不预注入所有正文。

### 6.5 DreamingInput

```python
@dataclass(frozen=True, slots=True)
class DreamingInput:
    observation: SessionObservation | None
    related_pages: tuple[ExistingPageSummary, ...]
    allowed_kinds: frozenset[MemoryRepresentation]
    max_candidates: int
    mode: Literal["session", "scope"]
```

`scope` 模式没有单个 session observation，改由 scope 摘要和检索上下文构成。

### 6.6 CandidateGenerator

```python
CandidateGenerator = Callable[
    [DreamingInput],
    Awaitable[CandidateBatch],
]
```

### 6.7 兼容层

为现有 hosts 保留一个版本周期的兼容路径：

- 旧 `CandidateDraft(path, content, evidence_refs, note_id)` 改名为
  `LegacyCandidateDraft`，标记 deprecated；
- 新增 `LegacyCandidateGeneratorAdapter`，把旧单候选结果转换为
  `CandidateBatch`，固定 `kind=NOTE`；
- 新增 `LegacyCandidatePatchAdapter`，把新 `patch_for_candidates()` 包装回旧的
  `patch_for_candidate()`；
- 兼容层不得阻止新默认生成器使用多表示。

## 7. 路径派生与安全规则

模型只返回 kind + slug，路径由代码派生：

```text
note      -> notes/<slug>.md
topic     -> topics/<slug>.md
wiki      -> wiki/<slug>.md
playbook  -> playbooks/<slug>.md
```

`inbox/` 不包含在 `derive_dream_path()` 的输入枚举中。

slug 规则：

- 仅允许小写 ASCII 字母、数字和单连字符；
- 长度 1–64；
- 必须以字母或数字开头和结尾；
- 禁止 `..`、斜杠、反斜杠、控制字符和 Windows 保留名；
- Unicode 标题先标准化，再由确定性 transliteration/fallback 生成 slug；
- 冲突由 batch validator 拒绝，不自动静默改路径。

## 8. Stage A：候选规划与生成

### 8.1 Session Dreaming

`allowed_kinds = {NOTE, PLAYBOOK}`。

规划顺序：

1. 从 session evidence 提取长期事实、决策、流程和完成证据；
2. 用 query summary 检索相关 note/topic/playbook；
3. 生成 bounded `ExistingPageSummary`；
4. 调用默认 CandidateGenerator 生成 0..N 个候选；
5. 校验候选 batch；
6. 转交 Stage B。

### 8.2 Scope Synthesis

`allowed_kinds = {TOPIC, WIKI}`。

scope job 输入：

- 当前 active note 数量、路径和摘要；
- links/backlinks 聚类；
- 已有 topic/wiki 摘要和 revision；
- cursor/generation；
- 最大候选数和最大输入 token。

scope synthesis 不应自动修改普通 note，除非未来单独增加跨类型动作。

### 8.3 空结果

- generator 可以返回 `CandidateBatch(())`；
- `DreamingService` 返回成功的 no-op receipt；
- 不创建空 `DreamPatch`；
- job 标记 completed，不进入 repair。

### 8.4 相关页面上下文

相关页面选择优先级：

1. 标题/heading 直接匹配；
2. 路径与 slug 前缀匹配；
3. graph links/backlinks；
4. semantic/lexical retrieval；
5. 最近更新页面按固定优先级补齐。

必须受以下预算约束：

- `max_related_pages`；
- `max_related_excerpt_chars`；
- `max_input_chars`；
- `max_candidates`；
- deterministic tie-break。

## 9. 默认 Provider 生成器

### 9.1 JSON 契约

```json
{
  "candidates": [
    {
      "action": "create",
      "kind": "note",
      "title": "包管理器：统一使用 pnpm",
      "slug": "pnpm-package-manager",
      "content": "# 包管理器：统一使用 pnpm\n...",
      "evidence_event_indexes": [1, 4],
      "related_note_ids": [],
      "confidence": 0.93,
      "reason": "Repository policy and successful install evidence"
    }
  ]
}
```

模型不得返回：

- path；
- note_id；
- 未在 `allowed_kinds` 中的 kind；
- 未在相关页面上下文中的 related note id；
- session 外的 evidence index；
- 空 title 或空 content。

### 9.2 提示词分支

- `mode=session`：优先 note；只有当 session 展示了完整可复用流程和验证证据时才生成
  playbook。
- `mode=scope`：只允许 topic/wiki；必须引用相关 note id 或已有 topic/wiki。

### 9.3 Repair

第一轮输出校验失败时：

- 只把结构化 validation errors 和原 session 摘要发给 repair；
- repair 最多一次；
- 第二次失败则抛出 `CandidateValidationError`，由 scheduler 记录并进入 repair/failed；
- 不静默丢弃单个坏候选。

## 10. Stage B：批量 patch

新增：

```python
def patch_for_candidates(
    store: MemoryStore,
    index: MemoryIndex,
    candidates: CandidateBatch,
    *,
    base_generation: int,
) -> DreamPatch | None:
    ...
```

返回 `None` 表示空 batch/no-op。

### 10.1 校验

- batch 内 path 和 note_id 去重；
- UPDATE 必须读取现有 record 并记录 revision；
- UPDATE 不能改变 kind；
- CREATE path 不能与 active/stale/archived 页面冲突；
- evidence refs 必须来自允许来源并通过 hash 校验；
- related note id 必须存在或由同批 CREATE 创建；
- Markdown links 必须在 batch 完成后闭合；
- 所有候选使用同一 `base_generation`。

### 10.2 原子提交

同一 batch 内 note、playbook、topic、wiki 操作进入一个 patch，由现有
`DreamingEngine.apply()` 在 scope lock 下原子提交。

### 10.3 失败语义

- 一个候选校验失败不回滚部分模型输出，而是在 patch 生成前拒绝整批；
- repair 成功后重新生成完整 batch；
- scheduler 保存 `last_error`、attempts 和下一次重试时间；
- revision/generation conflict 走现有 repair 流程，不覆盖新内容。

## 11. Scheduler 与 scope synthesis

现有 scheduler 以 session 为唯一 job key。增加 scope synthesis 时需要：

- `dream_jobs.kind = session | scope`；
- session job 保留 `session_id`；
- scope job 使用 `scope_id` 和输入 generation；
- 继续使用 per-scope lease；
- `max_jobs` 同时限制 session 和 scope 执行数；
- 每个 job 记录生成模式、候选数、accepted/failed 和 receipt job id；
- schema migration 需要 dual-read；旧 `session_id UNIQUE` 约束需要新表或迁移。

推荐首版拆成：

```text
dream_jobs             session Dreaming（保持兼容）
dream_scope_jobs       topic/wiki scope synthesis
```

这样可以先完成 session 多候选，再单独推进 scope 合成，不需要立即重建现有表。

## 12. Inbox 边界

`inbox/` 在 capture 阶段处理，不在 Dreaming 中处理。

建议新增 capture 服务：

```text
capture_unconfirmed(kind="inbox", content, scope)
```

宿主在以下情况写入 inbox：

- 用户明确要求先记住但尚未验证；
- 会话中断、尚未整理；
- 外部导入内容需要人工确认；
- 模型提出候选但自动写入策略不允许直接落长期页面。

Dreaming 之后可以读取 inbox 作为上下文，但不得把 inbox 当作最终生成目标。

## 13. Gradus 自动执行链路

### 13.1 MemoryRuntime

扩展 Gradus `MemoryRuntime`：

```text
dreaming_scheduler
dreaming_service
dreaming_worker
dreaming_status
```

### 13.2 默认 Provider

Gradus 使用当前模型配置创建独立的 Dreaming provider/Agent：

- 默认复用当前 service/model/base-url/key；
- 允许通过 `GRADUS_DREAMING_MODEL` 等覆盖；
- 独立连接池；
- 独立并发、token、timeout 和 retry budget；
- 不共享前台 Agent 正在运行的流式请求。

### 13.3 Session close

`Session.aclose()` 的顺序：

1. flush 已捕获 evidence；
2. 重建当前 session evidence index；
3. 调用 `seal_session(session_id)` 入队；
4. 唤醒 Dreaming worker；
5. 关闭前台 Agent、MCP、sandbox；
6. 不等待耗时的模型 Dreaming 完成。

### 13.4 Worker

每个 Gradus host 进程只启动一个有界 worker：

- 启动时恢复 pending/repair 状态；
- 定时调用 `scheduler.drain_due()`；
- `max_jobs=1` 或独立配置；
- 请求 timeout、lease renewal 和 max attempts 与前台隔离；
- host shutdown 时停止新 claim、取消当前 task、释放 lease；
- 不得为每个 session 启动独立 worker。

### 13.5 状态

至少暴露：

- pending/running/repair/failed job 数；
- 当前 job 的 session/scope 和 attempts；
- last_error；
- last_success_at；
- provider/model identity；
- 最近一次 drain queued/run 数量和耗时；
- 是否启用和是否因预算暂停。

CLI/Web 状态可以复用 future `mneme-retrieval-status` 风格，但 Dreaming 状态属于
Gradus adapter。

## 14. 实施顺序

### Phase 1：兼容模型

- 新增 typed candidate model 和 CandidateBatch；
- 新增旧 generator/patch adapter；
- 保持现有 notes-only 测试全绿。

### Phase 2：多候选 Session Dreaming

- CandidateGenerator 改为返回 batch；
- 支持 note + playbook；
- 支持空 batch；
- 完成 batch patch、dedupe、revision、link closure。

### Phase 3：相关页面上下文

- 定义 ExistingPageSummary；
- 接入 bounded related-page retrieval；
- 默认 Provider prompt 改为 batch JSON；
- 增加 repair。

### Phase 4：Scope synthesis

- 新增 topic/wiki 候选规划；
- 新增 scope job；
- 完成 scope lease、状态和原子提交；
- 将现有 duplicate consolidation 与新 synthesis 分开。

### Phase 5：Inbox capture

- 增加 capture-stage inbox 服务；
- Dreaming allowed kinds 排除 inbox；
- 增加跨 session 的 inbox 清理策略。

### Phase 6：Gradus adapter

- 扩展 MemoryRuntime；
- `Session.aclose()` seal；
- 默认 provider generator；
- host worker、status、shutdown 和 repair recovery。

### Phase 7：端到端验收

- 一个 session 同时生成 note + playbook；
- scope 整理更新 topic/wiki；
- 空 session 返回 no-op；
- provider 中断进入 repair 而不是丢任务；
- Gradus 重启后恢复 pending/repair；
- 前后台 provider 并发隔离。

## 15. 测试矩阵

### Mneme 单元

- kind/slug/path derivation；
- invalid kind、slug、action 和 evidence；
- CandidateBatch 为空；
- 重复 path/note_id；
- update revision/kind 不变；
- link closure，包括同批创建目标；
- playbook 生成；
- topic/wiki 生成；
- 一个坏候选导致整批 repair，不静默丢弃。

### Mneme 集成

- session 同时生成 note/playbook；
- scope 同时更新 topic/wiki；
- batch patch 原子性；
- generation/revision conflict；
- scheduler repair/failed 状态；
- 旧 generator adapter；
- 旧 patch API adapter；
- schema/job migration。

### Gradus 集成

- `Session.aclose()` 调 seal；
- worker start/stop 幂等；
- pending/repair 启动恢复；
- busy/超时不影响前台会话；
- provider 独立预算；
- 状态字段和 last_error；
- Web/CLI 不阻塞等待 Dreaming。

### End-to-end

- fake provider 先返回 note+playbook batch；
- Gradus 完成 session 后自动入队；
- worker 执行并落盘；
- index/Bootstrap/retrieval 能立即看到新页面；
- citation/usage 不丢失；
- 重启后没有重复执行或重复页面。

## 16. 验收标准

- 默认 Provider 不需要宿主自定义 generator 就能生成 note/playbook；
- topic/wiki 由 scope synthesis 默认支持；
- 模型不能提交任意路径；
- batch 内多页面进入一个原子 patch；
- 空结果成功完成；
- 单候选失败不会被静默忽略；
- Gradus 自动触发 Dreaming，且不阻塞 `Session.aclose()`；
- Gradus 重启可恢复 pending/repair；
- 默认关闭或未配置 Dreaming 时，现有 memory 行为不变；
- 公开旧 generator/patch 用法有一个兼容周期。

## 17. 风险

- scope synthesis 若输入过大，会重现“把所有内容塞给模型”的问题，必须使用摘要和
  bounded related pages；
- 多页面 batch 容易产生路径/链接冲突，validation 必须先于任何写入；
- note 和 playbook 的职责可能重叠，提示词必须要求完成证据作为 playbook 门槛；
- topic/wiki 只能由 scope synthesis 生成；单 session 直接生成会放大短期噪声；
- Gradus worker 与前台 Agent 共用 provider 可能导致限流，必须独立预算；
- 旧 `CandidateDraft` 和新模型同时存在会增加类型分支，兼容层应有明确删除版本；
- scheduler session/scope 同表迁移风险较高，优先新增独立 `dream_scope_jobs`。
