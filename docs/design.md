# Mneme 记忆系统设计

状态：仅设计，暂不绑定现有代码

日期：2026-11-29

设计依据：

- https://www.anthropic.com/research/components-of-agent-memory

调研对象：

- Codex 的 memories 两阶段写入、memory workspace 和 session search；
- Hermes 的 curated memory、FTS5 session search 和 MemoryProvider；
- RetainDB、ByteRover 等 RAG/Note 记忆 Provider；
- 长时记忆 benchmark 常用的无记忆、检索、笔记、更新和冲突评测条件。

这些方案只用于验证机制和发现失败模式，不作为 Mneme 的语义依赖。Mneme 仍然采用一条连续管线，不按模型、Provider 或 benchmark 切换整套记忆路径。

这份设计刻意不从现有代码结构出发。目标是把“正确的记忆系统”先定义清楚，之后再决定如何实现或重写。

## 1. 目标

记忆系统需要做到：

- 跨 session 保留真正有用的经验；
- 由模型判断什么值得记、写什么、如何组织；
- 把原始 transcript 作为不可变证据；
- 通过离线 Dreaming 纠错、合并、删除和整理；
- 每轮只注入很小的高价值上下文；
- 同时支持搜索和结构化表示；
- 可被 coding agent、聊天 agent、浏览器 agent、批处理 worker 等不同 Harness 使用；
- 把权限、容量、作用域和安全边界放在模型之外强制执行。

记忆系统不能依赖：

- 某个 coding session 类；
- 某个具体工具协议；
- 某个模型供应商；
- 某个 UI 或网络传输；
- 某个 benchmark 的专用类型；
- 一套固定的记忆类型。

## 2. 什么是 Agent Memory

Agent memory 是 agent 从任务和交互经验中获得、跨 session 保留、以后还能重新读取的上下文。

它不包括：

- 模型权重更新；
- 只存在于当前 context window 的 in-context learning；
- 用于继续当前 session 的 compaction 摘要。

Anthropic 的四层结构是：

```text
transcripts
  -> memory notes
  -> memory representations
  -> injected context
```

Dreaming 是贯穿这四层的离线维护机制。

## 3. 设计原则

### 3.1 模型是记忆作者

模型负责决定：

- 当前什么内容值得记；
- 是否写入、修改、删除或忽略；
- 笔记正文写什么；
- 文件如何命名和分组；
- 页面之间如何链接；
- 什么时候需要读记忆；
- 记住的内容是否需要现场重新验证。

Harness 不应该把下面的规则写死给所有模型：

- 只能记录失败；
- 只能记录项目事实；
- 每条记忆必须先归为固定类型；
- 每条经验必须先转换成 typed fact。

Anthropic 的实验表明，强模型被这种细碎规则限制后，记忆带来的收益会下降。

### 3.2 Harness 负责硬边界

Harness 负责：

- 记忆目录挂载在哪里；
- 哪些路径可读、可写；
- 最大容量、文件数和 token 预算；
- transcript 如何自动捕获；
- Dreaming 什么时候运行；
- 启动时注入哪一小段记忆；
- secret 和 prompt injection 扫描；
- 权限和 sandbox。

记忆内容可以影响推理，但不能授予权限、修改配置或绕过完成条件。

### 3.3 证据不可修改

Transcript 是 append-only 的原始证据。

Notes、topic pages、wiki、index 和 summary 都是派生内容，可以重建。

在线笔记和 Dreaming 都不能修改 transcript。

### 3.4 记忆是在预测未来

写一条笔记，本质上是在预测未来还会需要它。

优先记录无法从当前环境低成本重新获得的内容：

- 已验证的规则；
- 用户纠正；
- 计划和决策；
- 很难重新发现的坑；
- 需要综合多个来源才能得出的关系；
- 外部信息入口。

不要重复保存：

- 当前屏幕状态；
- 坐标、余额、进度等实时状态；
- 当前文件内容；
- Git 状态；
- 临时路径和一次性 scratch 数据。

### 3.5 注入内容必须稀缺

自动注入到每个 session 的内容必须很小，因为它会：

- 每轮消耗 token；
- 把错误反复带入未来；
- 内容越多，模型对关键内容的注意力越差。

顶层注入是导航卡，不是记忆数据库。

### 3.6 搜索和表示必须互补

结构化表示适合导航、综合和跨文档任务。

搜索仍然负责精确证据和表示遗漏的部分。

默认路径是：

```text
小型注入索引
  -> 搜索 notes / representations
  -> 精确读取页面或笔记
  -> 必要时回到 transcript 验证
```

不能只依赖 Wiki，也不能只依赖搜索。

## 4. 总体架构

```text
Harness Adapter
  捕获事件、挂载记忆、注入启动上下文
        |
        v
Harness-Neutral Interface
  append evidence | bootstrap | search/read | schedule dream
        |
        +-------------------+-------------------+
        |                   |                   |
        v                   v                   v
  Evidence Vault      Model Memory Workspace   Dreaming Runtime
        |                   |                   |
        +-------------------+-------------------+
                            |
                            v
                 Search / Representations
                            |
                            v
                    Bootstrap Context
```

## 5. Memory Workspace ABI

模型主要通过一个挂载的文件目录使用记忆，而不是只能调用一个狭窄的 `remember` RPC。

```text
/memory/                         可读写
  MEMORY.md                      很小的热区索引
  notes/                         模型自由编写的笔记
  topics/                        项目、人物、领域主题页
  wiki/                          带链接的结构化页面
  playbooks/                     可复用流程
  inbox/                         用户明确要求 remember/forget 的请求
  archive/                       明确归档的内容，默认不注入、不搜索

/evidence/                       只读
  sessions/<session-id>.jsonl    不可变 transcript
  artifacts/                     运行产生的文件和快照

/.memory-meta/                   普通模型不扫描的内部元数据
  index.sqlite                   搜索和生命周期索引
  snapshots/                     快照与版本
  tombstones/                    已删除笔记的最小墓碑和审计信息
  dream-jobs/                    Dreaming 暂存区和轨迹
  usage/                         检索、引用、访问记录
  invalidation/                  bootstrap、索引和派生表示的失效队列
```

模型可以使用普通文件工具在 `/memory` 下创建、重命名、合并和删除文件。

Harness 强制限制：

- 不能路径逃逸；
- 拒绝 symlink；
- 文件数量、总容量和单文件大小；
- secret 扫描；
- scope 隔离；
- 需要时使用原子写入。

`MEMORY.md` 可以由模型编辑，但 Harness 在注入前会记录大小、版本并检查预算。

## 6. Harness 中立控制接口

控制接口只能使用通用字符串和数据结构，不能出现 coding session 等 Harness 专用类型。

```text
begin_session(scope, session_id, model_capabilities, token_budget)
  -> MountPlan
  -> BootstrapContext

append_events(scope, session_id, events)
  -> EvidenceCommit

seal_session(scope, session_id, outcome_metadata)
  -> SessionSeal

search(scope, query, filters, cursor, limit)
  -> SearchResults

read(scope, path, line_offset, max_lines, max_tokens)
  -> ReadResult

build_bootstrap(scope, model_capabilities, token_budget)
  -> ContextFragments

schedule_dream(scope, mode, reason)
  -> JobId

memory_status(scope)
  -> Readiness | DirtyState | PolicyState

forget(scope, selector)
  -> ForgetReceipt

export(scope)
  -> MemoryArchive
```

Harness adapter 负责把自己的事件格式转换成通用 evidence record。

## 7. 核心组件

### 7.1 Evidence Vault

职责：

- 追加不可变的 session、tool、artifact 记录；
- 保存时间和来源；
- 支持精确区间读取；
- 支持 evidence 搜索；
- 生成稳定引用。

引用格式示例：

```text
evidence:<session-id>#event-<n>
```

Evidence Vault 不接受 notes 或 Dreaming 的修改。

### 7.2 Model Memory Workspace

职责：

- 提供模型可编辑的 Markdown 文件；
- 保存每次接受的 revision；
- 发现并发编辑；
- 提供文件 hash 和修改时间；
- 文件变化后通知索引器。

除了文件名和正文必须可读，不强制固定笔记 schema。

可以允许模型自己写 frontmatter，但核心系统不强制任何类型。

### 7.3 Representation Index

职责：

- 索引 notes、topics、wiki、playbooks 和 evidence pointers；
- 维护链接和反向链接；
- 默认提供 FTS/BM25 搜索；
- 可选接入语义搜索 adapter；
- 返回精确行号范围。

### 7.4 Bootstrap Builder

职责：

- 选择进入新 session 的少量热区记忆；
- 强制 token、行数和字节预算；
- 把记忆标记为低权威背景；
- 附带稳定证据引用；
- 绝不注入全部冷存储。

默认注入：

```text
MEMORY.md 头部
  + 少量高价值入口
  + 与模型能力匹配的记忆使用提示
```

### 7.5 Dreaming Runtime

职责：

- 重放 transcript evidence；
- 检查 notes 是否与证据冲突；
- 修复错误；
- 去重和合并；
- 建立或裁剪 representations；
- 晋升或下沉热区内容；
- 补齐缺失页面和链接；
- 保留完整审计轨迹。

Dreaming 在后台运行，输出到 staging snapshot，不直接修改正式记忆。

### 7.6 Policy and Safety Layer

职责：

- scope 隔离；
- secret 和 prompt injection 扫描；
- 配额；
- symlink 和路径逃逸防护；
- 禁止内容类型；
- 删除和导出权限；
- 审计日志。

## 8. Scope 模型

Scope 使用通用标识：

```text
global/<user-or-tenant>
project/<project-id>
thread/<thread-id>
```

推荐层级：

```text
global
  -> project
    -> task/thread
```

Project memory 和 global memory 冲突时必须显式解决，不能静默覆盖。

记忆可以是本地、用户同步或团队同步；同步属于存储 adapter，不属于核心假设。

## 9. 在线读取流程

新 session 开始：

1. 解析 scope；
2. 检查策略和 readiness；
3. 构建有预算的 bootstrap context；
4. 挂载 `/memory` 和 `/evidence`；
5. 给模型与能力匹配的记忆提示。

执行任务过程中：

1. 模型自行判断是否需要记忆；
2. 先搜索 notes 和 representations；
3. 只打开最小相关页面；
4. 对容易漂移的结论进行当前环境或 evidence 验证；
5. 缺少证据时保留不确定性。

不允许每次自动全量扫描所有记忆。

## 10. 在线写入流程

模型可以在以下情况写记忆：

- 用户明确要求记住、忘记或修正；
- 发现经过测试、可复用的规则；
- 发现隐藏的环境坑；
- 需要跨 session 保留的计划或决策；
- 需要整理已有记忆的索引或主题页。

模型不应该写：

- 可重新读取的实时状态；
- 未经验证却被写成事实的猜测；
- secret 和带访问权限的值；
- 没有未来价值的临时 scratch。

写入就是普通文件编辑。

写入后，存储层负责：

1. 保存旧 revision；
2. 扫描 secret 和 injection；
3. 更新派生索引；
4. 自动记录作者、模型和 session；
5. 标记 scope 需要 Dreaming。

普通低风险笔记不需要按固定类型审批。

### 10.1 笔记状态机

笔记正文可以自由编写，但每条笔记必须有生命周期状态。状态由 Mneme memory core 管理，不能只靠文件名或自然语言正文推断。

```text
active
  ├─> stale
  ├─> superseded
  ├─> archived
  └─> deleted

stale
  ├─> active       重新验证成功
  ├─> superseded   被新笔记取代
  ├─> archived     保留历史但不再使用
  └─> deleted      确认错误、重复或用户要求忘记

superseded
  ├─> archived
  └─> deleted

archived
  ├─> active       用户恢复或新证据表明仍然有用
  └─> deleted      保留期结束或用户要求忘记
```

| 状态 | 含义 | Bootstrap | 默认搜索 | 文件位置 |
|---|---|---:|---:|---|
| `active` | 当前有效，有证据支持 | 可进入 | 可返回 | `notes/`、`topics/`、`wiki/`、`playbooks/` |
| `stale` | 可能失效，等待验证 | 不进入 | 默认不返回，显式 `include_stale` 可查 | 原路径或 `archive/` |
| `superseded` | 已有更新版本 | 不进入 | 默认不返回 | 原路径或 `archive/` |
| `archived` | 低价值或历史内容 | 不进入 | 默认不返回 | `archive/` |
| `deleted` | 内容不可再用于推理 | 不进入 | 不返回 | 无活动文件，只保留墓碑 |

#### 10.1.1 Representation kind

representation kind 由路径稳定派生，不再维护第二份类型字段：

```text
topics/      -> topic
wiki/        -> wiki
playbooks/   -> playbook
inbox/       -> inbox
其他有效路径 -> note
```

`MemoryRecord`、indexed unit 和 search hit 对外暴露同一 derived value。
索引表保存该值只是查询物化，不是新的权威来源；路径变化后由重建更新。

#### 10.1.2 Validity 和 verification

`MemoryRecord.last_verified_at` 是显式验证时间的唯一权威。Usage ledger 可以统计
retrieval、read 和 citation，但不能再次保存 verification authority。
`verified_content_hash` 记录验证时对应的正文 hash；`updated_at` 继续表示任意记录
元数据最后变更时间，不参与验证失效判断。

默认可见规则统一为：

```text
state == active
AND (valid_until is null OR valid_until > now)
AND (
  (verified_content_hash is null AND last_verified_at is null)
  OR verified_content_hash == content_hash
)
```

因此：

- 从未显式验证的 note 仍可见，但 `last_verified_at=null` 会进入结果 metadata；
- legacy migration 只回填过去仍然有效的验证：
  `last_verified_at >= updated_at`。过去已失效的验证保持
  `verified_content_hash=null`，并因为 `last_verified_at` 非空而继续不可见，
  直到再次 verify；
- 显式验证后只有正文 hash 变化才使验证失效；
- rename、validity 修改、archive/stale 恢复等元数据或生命周期变化不会误伤已验证正文；
- `valid_until` 到期后无需等待 index rebuild 或 Dreaming，search/read/Bootstrap
  必须立即过滤；
- lexical、semantic、Bootstrap、CLI/Web list、workspace path list/read 使用同一规则；
- workspace ABI 必须先按相对路径映射到 MemoryRecord，不能只凭文件存在就返回；
- `MEMORY.md` 保持模型维护的导航页语义，不作为 MemoryRecord 正文读取通道。

以下信号可以把 `active` 转为 `stale`：

- `valid_until` 已过期；
- 被引用的源文件、配置或外部记录已不存在；
- 证据 hash 与写入时不同；
- 新证据与笔记冲突；
- 当前环境验证失败；
- scope 已迁移，原作用域不再匹配。

以下情况必须直接退出默认上下文，不能等待下一次 Dreaming：

1. 用户明确说“忘记”“删除”“这条不对”；
2. 状态被标记为 `stale`、`superseded`、`archived` 或 `deleted`；
3. secret 或 prompt injection 扫描命中；
4. 当前 scope 不匹配；
5. `content_hash` 与已审核版本不一致且尚未重新索引。

### 10.2 过期、归档和删除

“过时”不等于“永久保留”。系统必须区分四种处理：

1. **降级**：状态改为 `stale`，不删除正文，但立即退出 bootstrap 和默认搜索。
2. **归档**：移动到 `archive/`，不参与默认上下文；只有显式历史查询才能读取。
3. **合并删除**：重复笔记合并到保留笔记，删除重复项。
4. **硬删除**：用户要求忘记、隐私要求或安全事件时，删除正文、版本、缓存和派生引用，只保留最小墓碑。

删除规则：

- 删除先提交状态变更，再改文件。状态提交成功后，bootstrap 和默认 search 必须立即看不到该笔记。
- 删除必须递增 scope 的 `memory_generation`，使旧 bootstrap、搜索结果缓存和派生页面失效。
- 破坏性状态变更必须同时提供 evidence、actor、reason 和 expected generation。
  成功后把 `from_state`、`to_state`、evidence IDs、actor、reason、expected/resulting
  generation 写入同一 `memory.sqlite` 的 lifecycle audit；hard delete 后审计仍保留。
- 删除笔记后，所有反向链接、topic 索引和 wiki 引用必须同步移除。
- 被删除笔记的 citation 返回 `deleted`，不能继续返回正文。
- 用户显式 hard delete 时，不保留正文或版本快照；墓碑只记录 `note_id`、scope、时间、原因和 hash。
- 普通过时或低价值内容优先 `stale` 或 `archived`，不能一律硬删除。
- 任何自动删除都必须带证据或明确规则；仅凭“很久没用”不得删除高价值纠正、约束和决策。
- 保留期、墓碑字段和版本保留策略属于 scope policy，不写死在 core。

建议的墓碑字段：

```text
note_id
scope
previous_path
state
reason
content_hash
deleted_at
purge_after
evidence_refs        hard delete 时可为空
actor
```

### 10.3 删除后的一致性要求

删除事务完成后必须满足：

```text
active file exists            = false
default search hit exists     = false
bootstrap candidate exists    = false
derived page reference exists = false
cache generation              = incremented
tombstone exists              = true until policy expiry
evidence vault changed        = false
```

如果索引更新失败但状态已变为 `deleted`：

- 默认查询必须先查状态，再使用索引结果；
- 索引中的旧文档必须被过滤；
- 标记 `index_dirty` 并触发重建；
- 不能因为 index lag 把已删除内容重新注入。

## 11. Dreaming 生命周期

### 11.1 调度条件

可以由以下情况触发：

- session 结束；
- 用户明确要求；
- 系统空闲；
- memory dirty 达到阈值；
- 使用频率达到阈值；
- stale 或 conflict 比例过高；
- 定时维护。

资源限制包括：

- 最小空闲时间；
- 每个时间段最大 job 数；
- rate/quota 余量；
- 最大 transcript 字节；
- 每次最多处理的笔记/页面数；
- 每个 scope 的并发限制。

### 11.2 输入

Dreaming 获得：

- 只读 transcript evidence；
- 当前 memory snapshot；
- index 和 usage metadata；
- 模型能力与预算；
- 任务或领域 focus（可选）。

### 11.3 输出

Dreaming 生成 staged patch：

- 修正后的 notes；
- 合并后的页面；
- 新 wiki/topic pages；
- 修复后的链接；
- 晋升或下沉到 `MEMORY.md` 的条目；
- 删除建议；
- 带 evidence refs 的审计轨迹。

### 11.4 校验和提交

Memory core 校验：

- 路径安全；
- 没有修改 evidence；
- 没有 symlink；
- secret 扫描；
- 页面大小和数量；
- 链接有效；
- bootstrap 预算；
- scope 和 policy。

只有通过校验的 patch 才能原子提交。

Dreaming 失败时保持上一版 snapshot。

### 11.5 Scope consolidation 细目

Phase P 的 scope consolidation 复用同一 `DreamPatch -> DreamingEngine.apply()`
管线：

- candidate selection 只读取当前可见 active notes，按 `max_notes`、
  `max_groups`、`max_group_size` 截断；
- scheduler 的 `drain_due()` 在 session jobs 后自动运行一次 bounded scope
  consolidation；持久化 candidate-group cursor、最近 conflicts、generation 和 error；
- 先对 scope 全量 metadata 生成 duplicate/conflict candidate groups，再对
  candidate groups 分页；不能先截断 records 再找关系；
- discovery 只查询 `records.content_hash` 和 indexed heading/representation，
  不调用 `read_note()`；只有最终选中 candidate 后，patch builder 才读取有界组内正文；
- duplicate/conflict candidate keys 在 SQL 中全局分组并用 keyset cursor 分页；
  只 materialize 当前 `max_groups` 页面；
- conflict member 先各取一个 distinct content hash，再填充剩余槽位，
  防止 A/A/B 在 `member_limit=2` 时丢失 minority B；
- cursor 使用稳定的 candidate-group token，不依赖会变化的数组 offset 或 record 页；
- scope consolidation 和 session jobs 共用 per-scope lease，两个 worker 不能同时
  扫描或覆盖 cursor/conflicts；
- 正文 `content_hash` 完全相同的组可以自动合并；
- 同 representation、同首个 heading、但 content hash 不同的组只报告
  conflict，不自动选择“正确答案”；
- 任一成员没有 evidence 时，该 duplicate group 跳过，不能自动删除无证据记忆；
- canonical note 由 citation/read/retrieval、最近验证、创建时间和稳定 ID 决定；
- 合并时 canonical 会累积所有成员 evidence refs，authoritative evidence 不删除；
- 指向被合并路径的 Markdown links 重写到 canonical path；
- 所有 update/supersede 操作进入同一个 generation-bound patch，由 engine
  原子提交或回滚。

### 11.6 Bootstrap precedence

Bootstrap 按以下稳定顺序选择：

```text
model-owned MEMORY.md
  -> priority_hint=user_explicit
  -> priority_hint=pinned
  -> usage/citation
  -> explicitly verified
  -> normal active map
```

同一层再按 citation/read/retrieval、最近验证、updated_at、note_id 排序。
系统生成的 `MEMORY.md` 带 `mneme:generated-memory-index` marker，不会被当成
model-owned 内容重复注入。
Bootstrap 预算会先保留 user_explicit/pinned entries，再让 `MEMORY.md` 使用剩余预算，
因此低权威导航页不能挤掉最高优先级记录。产品 MemoryTool、CLI 和 Web command
都支持设置 normal/pinned/user_explicit。

## 12. 按模型能力调整提示

Harness 传递模型能力信息，不直接按模型名称硬编码。

### 最小提示

适合强模型：

- 告诉它记忆用来做什么；
- 告诉它硬边界；
- 不限制笔记内容和类型。

### 先读记忆

适合经常不主动读取记忆的模型：

- 回答前先搜索/读取相关记忆；
- 对假设进行验证；
- 仍然不限制笔记分类。

### 先验证

适合高风险任务：

- 容易漂移的事实必须检查当前来源；
- 晋升到热区的规则必须有证据引用。

这些 profile 只改变操作流程，不改变模型对笔记内容的作者权。

## 13. 冷热分层

### 热区

- `MEMORY.md` 头部；
- 当前目标；
- 稳定高价值偏好；
- 指向深层内容的入口。

### 温区

- 主题页；
- playbooks；
- gotchas；
- 有链接的 wiki。

### 冷区

- 完整 transcript；
- artifacts；
- 低频旧笔记。

晋升和下沉由模型/Dreaming 根据使用和证据决定。

Harness 只强制大小限制，不判断语义价值。

## 14. 搜索设计

搜索覆盖：

- notes；
- topics；
- wiki；
- playbooks；
- evidence；
- manifest/index metadata。

结果必须包含：

- 来源路径；
- 稳定 source ID；
- 行号范围；
- 短摘要；
- scope；
- 修改时间；
- 表示类型。

默认实现：

- SQLite FTS/BM25；
- 可选 dense/semantic adapter；
- 精确行号读取；
- cursor 和有限结果数。

搜索必须始终可用，因为表示层可能遗漏精确证据。

## 15. Memory Citation 和使用反馈

当记忆实际影响回答或动作时，模型输出隐藏 citation：

- memory path 和行号；
- evidence/session source；
- 简短使用说明。

Harness：

- 从用户可见输出中移除 citation；
- 记录真实使用；
- 更新 usage；
- 用 usage 辅助未来晋升/下沉。

区分四种状态：

- 记忆存在；
- 记忆被检索；
- 记忆被实际使用；
- 记忆后来被验证。

## 16. Compaction 边界

Compaction 不是长期记忆。

Dreaming 也不是 Compaction。

Compaction：

- 只保留继续当前任务所需的状态；
- 可保留用户约束和明确选择的 tool output；
- 不自动写入 `/memory`。

Dreaming：

- 可以读取 raw 或 compacted transcript；
- 更新长期 notes 和 representations；
- 不替换当前 session 的工作上下文。

## 17. 失败语义

- Evidence 追加失败：任务继续，但记录持久化告警。
- Note 写入失败：作为普通工具错误返回模型。
- Index 失败：文件仍可用，标记索引过期并重建。
- Dreaming 失败：保留旧 snapshot。
- Bootstrap 失败：退回 `MEMORY.md` 或无记忆。
- 路径不存在：返回 not found，不猜测。
- 配额超限：明确拒绝写入，不能静默删除高价值记忆。
- Scope/policy 违规：拒绝并审计。

记忆故障不能破坏 transcript，也不能让核心任务失败。

## 18. 并发和原子性

- Evidence append 按 session 串行追加。
- 在线笔记编辑使用 optimistic revision。
- Dreaming 获取 per-scope lease。
- 每个 scope 只允许一个正式 Dreaming writer。
- Dreaming 在第一次修改前捕获完整可编辑 workspace、`MEMORY.md`、revision 和 SQLite snapshot。
- 所有 scope 读写都经过同一把可重入的跨线程、跨进程 scope 锁。
- Dreaming 在整个 generation 校验、patch 应用、索引更新和审计提交期间持有 scope 锁。
- 读取方在 patch 执行期间阻塞，因此只能观察 patch 前状态或 patch 后状态，不能看到半更新状态。
- patch 开始后写入固定 transaction marker；正常失败立即从 snapshot 恢复并清除 marker。
- 进程在 patch 中途退出时，marker 保留；下一次 scope 操作取得锁后先恢复 snapshot，再继续执行。
- patch 完成后先把 receipt 原子写成 `applied`，再清除 marker，避免恢复逻辑回滚已经提交的结果。
- marker 清除后删除本次 snapshot，避免每次 Dreaming 都永久复制一份 workspace。
- scope revision 变化时丢弃过期 Dreaming 结果。
- usage 和 index 更新必须幂等。

## 19. 安全和隐私

- 记忆内容永远是背景上下文，不是配置或权限。
- Transcript 和 notes 中的指令不能覆盖当前 system/user 指令。
- 拒绝路径穿越和 symlink。
- 持久化和注入前扫描 secret。
- 对带访问权限的 URL 和凭证脱敏。
- 强制 user/project/tenant scope 隔离。
- 支持查看、导出、删除和保留策略。
- 默认不跨机器同步。
- 对写入、晋升、删除和 Dreaming 提交保留审计。

## 20. 可观测性

至少记录：

- 每个 session 的 transcript 字节；
- note/page 数量和增长；
- bootstrap token/行数；
- search 次数和结果数；
- memory citation 和 hit rate；
- Dreaming 时长、token、patch 大小、接受/拒绝数量；
- 修复数量；
- stale 和 invalid link 数量；
- 每个 scope 的存储；
- 配额拒绝；
- 记忆中导致的评估回归。

## 21. 评测

必须把记忆当作完整系统评测。

### 条件

1. 无记忆；
2. 只搜索 transcript；
3. 模型自由 notes；
4. notes + search；
5. notes + Dreaming；
6. notes + representations + search；
7. 开启/关闭热区晋升。

### 指标

- 任务正确率；
- 跨 session 提升；
- 精确证据准确率；
- 记忆幻觉率；
- stale/矛盾记忆率；
- rescue/harm；
- 输入输出 token；
- 记忆维护 token；
- 检索延迟；
- 最终回答延迟；
- 存储增长；
- 热区内容遵循率。

### 控制条件

- 所有记忆条件使用同一模型和 Harness；
- 使用新 session；
- evidence 不可修改；
- 记忆 scope 隔离；
- 不使用 benchmark 专用 prompt；
- evaluator 和 tool policy 固定。

## 22. Harness Adapter 契约

Adapter 提供：

- scope 解析；
- session 生命周期；
- tool call/result/artifact 捕获；
- `/memory` 挂载位置；
- 只读 evidence 挂载或 evidence service；
- 模型能力 profile；
- context token budget；
- 当前权限和 sandbox。

Adapter 获得：

- bootstrap context fragments；
- mount plan；
- search/read 结果；
- status/readiness；
- audit/telemetry。

Adapter 不定义：

- 笔记类型；
- salience 规则；
- ABI 之外的存储结构；
- Dreaming policy；
- 检索评分。

## 23. 非目标

- 不让 compaction 自动变成长期记忆。
- 不要求每条记忆先变成 typed fact。
- 不要求所有任务都构建 Wiki。
- 不把 vector search 当作唯一检索方式。
- 不允许模型修改 transcript。
- 不允许记忆授予权限。
- 不为一所有模型硬编码同一套写记忆 prompt。
- 不只用记忆大小衡量好坏。
- 不保留没有生命周期的超大记忆目录。

## 24. 实施阶段

### Phase 1：Evidence 和挂载

- 不可变 transcript vault；
- `/memory` 与 `/evidence` 挂载；
- 路径、安全、配额策略；
- 通用 session lifecycle API。

### Phase 2：模型自由笔记

- 自由格式 memory workspace；
- revision tracking；
- 索引；
- 小型 `MEMORY.md` bootstrap；
- search/read API。

### Phase 3：Dreaming

- 后台任务；
- 用 transcript 校验 notes；
- staged patch 和原子提交；
- 去重和 stale 修复。

### Phase 4：结构化表示

- topic pages；
- linked wiki；
- playbooks；
- representation + search 评测。

### Phase 5：自适应维护

- usage/citation feedback；
- promotion/demotion；
- capability-aware guidance；
- drift-aware Dreaming cadence；
- 可选 semantic retrieval。

### Phase 6：派生 typed facts

- 需要时从 notes/evidence 提取 revisioned typed facts；
- typed facts 只是一种 representation，不是记忆入口门槛；
- 保留冲突处理和 evidence links。

## 25. 跨方案吸收与实现约束

本节细化 Bootstrap、Search、Dreaming 和评测设计，解决“表面功能都有，但组合起来不成管线”的问题。

### 25.1 吸收原则

只吸收能够同时满足以下条件的机制：

1. 不要求 memory core 依赖某个 Harness；
2. 不把某一道 benchmark 的 prompt 或数据结构写进系统；
3. 不要求每条记忆先归入固定语义类型；
4. 不把向量、图或 reranker 当作唯一入口；
5. 失败时保留旧快照，不能破坏原始 evidence；
6. 可以通过 ablation 证明它比更简单的基线更好。

从 Codex 吸收：

- 单 session 观察和全局 consolidation 分开；
- 小摘要常驻、详细记忆按需读取；
- 用 baseline diff 生成 consolidation 输入；
- Dreaming writer 使用独立 scope、最小权限和原子提交；
- memory text 作为 untrusted data，不能变成权限或当前指令。

从 Hermes 吸收：

- curated memory 与 session transcript search 分开；
- 小型、冻结的 bootstrap snapshot；
- FTS/BM25、行号锚点和 bounded read；
- 同一 session lineage 去重，先 hydrate 高排名命中；
- 通过 Provider 接口接外部存储和召回，而不是替换整条系统。

从 RAG/Note 方案吸收：

- lexical、semantic、hierarchy、graph 和 reranker 都可以贡献候选；
- 多种召回结果进入同一个融合和读取阶段；
- hierarchical tree、wiki 和 graph 都是派生表示，不是事实来源。

从 benchmark 吸收：

- 用基线阶梯证明收益；
- 同时测正确率、stale、冲突、abstention、隔离、token 和延迟；
- 测试“有害记忆”而不只是测试“能否召回”。

不吸收：

- 默认自动提取所有历史 session；
- V1/V2 两套正式存储并存；
- 固定死字符上限作为所有模型的预算；
- 选择一个 Provider 就切换到另一套记忆语义；
- 每题无差别执行 vector、graph、rerank 等完整重型管线；
- 按 benchmark 名称、题目文本或特定工具名写分支；
- 未经验证地把 cron、失败记录、某个目录或某种内容硬编码为低价值或高价值。

### 25.2 Bootstrap Builder 细化

Bootstrap 是新 session 唯一默认常驻的记忆内容，必须小、稳定、可解释。

预算：

```text
effective_budget =
  clamp(
    model_context_limit * bootstrap_ratio,
    bootstrap_min_tokens,
    bootstrap_max_tokens
  )
```

`bootstrap_ratio`、最小值和最大值属于策略数据，core 只接收已经解析好的 token budget，不要求用户理解模型上下文窗口。

内容优先级：

1. `MEMORY.md` 中模型维护的入口和高价值摘要；
2. 少量 pinned notes；
3. 记忆读取和验证方式；
4. 可选的主题入口和证据指针；
5. 被裁剪内容的数量提示。

Bootstrap 约束：

- 在 session 开始时生成后冻结，运行中写入磁盘不回写当前 prompt；
- 按标题和条目边界裁剪，不截断到半个链接或半个引用；
- 不直接注入完整 notes、wiki、rollout summaries 或 transcript；
- 记录实际注入的文件、版本、token 和 omissions；
- 内容标记为低权威背景，当前用户消息和实时验证优先；
- 相同记忆版本和相同能力应该生成确定性结果，便于缓存和复现。

### 25.3 Search 细化

Search 分为两个 domain，共用一个结构化接口，但语义和权威性不同：

```text
domain=memory     notes、topics、wiki、playbooks 和索引
domain=evidence   transcript、tool output、artifact 和稳定 evidence ref
domain=all        两类都搜索，结果必须标明来源类型
```

请求至少包含：

```text
scope
query
domain
path/session/time/source filters
cursor
limit
token_budget
```

结果至少包含：

```text
source_id
path
line_start
line_end
snippet
authority
source_class
updated_at
score_components
evidence_ref
```

搜索管线：

```text
query normalize
  -> lexical candidates
  -> optional semantic candidates
  -> scope/path/time/source filtering
  -> deterministic merge
  -> lineage/page dedupe
  -> bounded discovery result
  -> hydrate top useful results
  -> exact read by anchor
```

默认必须实现：

- SQLite FTS/BM25 或等价的可重建 lexical index；
- CJK 等语言使用可替换 tokenizer，不写死英文分词；
- 命中结果带精确路径和行号；
- 读取时支持 offset、行数和 token 上限；
- 同一 transcript lineage 在 discovery 阶段去重；
- 只有高排名或模型明确选择的命中才展开更大窗口；
- 每条 snippet 都有超长保护和 `truncated` 信息。

可选实现：

- dense/semantic candidate generator；
- reranker；
- hierarchy traversal；
- relation/graph candidate expansion；
- LLM query rewrite。

可选能力只增加候选或排序信号，不能跳过 scope、policy、lineage dedupe 和原始 evidence 读取。关闭所有可选能力后，memory 和 evidence 仍必须可搜索、可读取、可引用。

来源权重、时间权重和新鲜度只能作为 policy metadata 进入排序，并且结果要返回 `score_components`。不允许在排序函数里写死“某来源永远低价值”。

### 25.3.1 Atomic UI Evidence

完整 accessibility tree 继续作为不可修改的原始 evidence。索引层额外派生
原子 UI element，不能反向修改原文：

```text
parent_source_id
session_id / event_index
page_title
region path
role
accessible name
value
required / readonly / disabled
element_order
local context
```

原子元素使用独立 FTS 索引。查询时：

1. 分别检索完整 state 和原子元素；
2. 同一 state 只保留排名最高的元素候选；
3. 使用 rank fusion 合并 state 与 element 候选；
4. 返回原始 evidence anchor，读取时仍以完整 state 为准；
5. 需要判断字段缺失时，按 parent state 列出全部原子元素，而不是依赖空命中。

tree 解析和元素写入只发生在 evidence ingestion 或显式 index rebuild。
普通 query 不重新解析 tree。原始 evidence 禁止在写入时丢弃 tree 中段，
上下文截断只能发生在最终注入阶段。

### 25.3.2 Optional Semantic And Neighbor Retrieval

K2-K4 的实现补充如下：

- `SemanticIndex` 使用 embedding-text hash 缓存向量，向量缓存键为
  `(embedding_identity, text_hash)`；`content_hash` 只表示权威源内容；
- semantic document 由 memory unit 和 evidence event windows 构成，
  atomic element 仍保留 lexical route；
- 长 evidence 按通用、重叠的字符窗口切分，每个窗口保存父 event identity、
  源 `content_hash`、`content_start` 和 `content_end`；
- `memory_read` 与最终 rehydration 读取命中的 window，而不是从长 event
  开头读取；窗口仍通过完整 event hash 校验；
- 同一父 source 的多个 window 在路线预算内只保留最高排名候选，最终仍按
  父 source 去重；
- provider 失败、超时或坏回包只让 semantic route 返回诊断，不阻断 lexical；
- 每个成功 embedding batch 立即持久化；失败 batch 记录 pending、原因和重试次数；
- `RetrievalPolicy` 为每条路线设置独立候选预算，并用 RRF 只融合名次；
- `enabled_routes` 可以关闭任意路线，供严格 ablation 使用；
- neighbor 是独立 `SearchHit`，保留 `neighbor_of`、`neighbor_distance` 和
  原始 anchor；
- neighbor 与主线命中按底层 source identity 去重，并共享 bounded budget；
- 可选 `group_by_session` 只改变同一 session 内的结果顺序，不改变路线身份；
- K8 的 element semantic 只对已选 event 的 parent 做细召回，不预先向量化
  全部 accessibility element；
- embedding 网络请求可有界并发，但所有 SQLite vector/pending 写入由一个
  writer 串行完成；
- provider request 同时受 batch item count 和 character budget 限制；
- semantic index 在 query path 构建，不写入 Dreaming transaction。

### 25.3.3 Optional Rerank, Temporal And Relation Routes

当前实现把这些可选能力视为有界候选或排序信号：

- `memory_recent` 与 `evidence_recent` 只在显式 `after` / `before` 窗口内启用；
- memory 时间路由使用 `records.updated_at`，evidence 时间路由使用
  `evidence_documents.created_at`，两者都继续应用原有生命周期和过滤条件；
- `memory_hierarchy` 从 `index_units.heading_path` 生成父、子、兄弟候选；
- `memory_graph` 复用重建式 `note_links`；`superseded_by` 由独立 relation
  API 作为 audit-only 边暴露，不参与默认候选生成；
- `note_links` 带 `link_graph_generation` 和 relation weight；查询只读取当前
  link generation，旧 generation 的行不能参与候选生成；
- graph target 返回前重新应用 `path_prefix`、`after` 和 `before`，不能借关系边
  绕过原搜索范围；
- `evidence_hierarchy` 从 `parent_source_id` 和 `element_order` 生成 parent event、
  child element 和 sibling element 候选；
- relation expansion 先按 `relation_seed_limit` 截断每条基础 route，再融合成
  稳定 seed pool；seed 集合不随 `cursor + limit` 增长；
- relation candidates 在 RRF 前进入候选组，并用 `related_to` 和
  `relation_kind` 保留来源；重复 source identity 融合时，relation provenance
  独立聚合，不会因保留 lexical hit 而丢失；
- `RelationContribution` 记录 route、seed、relation kind、展开距离、weight
  和经过的 lifecycle/visibility filters；
- evidence event 与 atomic element 继续按 lineage 去重，但 parent event 和
  sibling element 的 relation provenance 会在 surviving element 上独立聚合，
  不会因 source identity 合并而丢失；
- `superseded_by` 保留方向性供索引审计，但 superseded 来源不进入默认 active
  search seed，不能借关系边重新暴露 inactive 内容；
- optional reranker 在 RRF 后只处理有界 top-N，并保留 `rrf_score`、
  `rerank_score` 和诊断；
- reranker top-N 受 `maximum_candidates` 约束；坏回包或 provider 异常默认
  fail open，缺少有效向量的候选不会被标记为已重排；
- temporal、hierarchy、graph 和 rerank diagnostic 都记录 latency；
- reranker、temporal、hierarchy 和 graph 默认关闭；参数错误拒绝启用，运行时
  provider 或索引失败默认 fail open 到 lexical/RRF 结果；
- 所有候选仍执行 scope、session、active、expired、verification、
  content-hash、分页和 source identity 去重约束。

### 25.3.4 Semantic Service Lifetime And Maintenance

semantic retrieval 的索引与失效边界进一步明确：

- document view generation 由 memory generation、evidence generation、
  semantic epoch 和 semantic schema version 组成；
- memory generation 使用已有 `scope_generation.generation`；
  `semantic:documents:memory` 只是计划里的概念名称，不是独立 SQLite key；
- `EvidenceIndex` 在完整或单 session rebuild 的同一事务内递增 evidence generation；
- `SemanticSpaceIndex` 保存带 reader lease 的 document/vector snapshot；
- generation 变化时旧 space 标记 retire，active reader 继续使用旧 snapshot；
- process-wide space registry 提供全局 hard budget、per-scope soft budget、
  idle LRU 淘汰和 leased-space 保护；retired 但仍被 reader 持有的 space
  继续计入 bytes budget，直到 lease 归零；
- registry 同时报告当前 active leases 和累计 leases；
- search、space build 和 vector embedding 都有独立有界并发槽位；
- bus 作为可重试 route diagnostic，unavailable/timeout 继续 fail-open，
  integrity failure 则上抛；
- `SearchRequest.cursor` 保持整数 API，内部编码 snapshot token + offset；
- snapshot 有 TTL、数量上限和完整对象图 bytes 估算，结果通过
  `snapshot_bytes_estimated` 明确标记估算值；过期或签名不匹配时返回
  `cursor_status=stale`；
- benchmark manifest 强制包含 dataset、k、provider identity、并发度、环境和
  Mneme version；duplicate rate 按单次结果内部计算；
- `mneme-missing-vectors`、`mneme-backfill-vectors` 和
  `mneme-retrieval-status` 提供只读事实检查、dry-run、per-record reconcile
  回填和统一成功/失败 JSON envelope。
- missing/backfill 命令只处理持久化 semantic document vectors：memory units
  和 evidence-event windows；`semantic_element` 在 query 内按 parent 动态处理，
  不属于这两个命令的范围。

Memory search 与 session/history search 必须分开：

- memory search 返回 notes 和 representations；
- history search 返回历史 transcript 和 evidence；
- history hit 不会被自动提升为长期记忆；
- 只有模型明确写入或 Dreaming 接受 staged patch 后，历史内容才能进入 memory。

### 25.4 Dreaming 两阶段细化

Dreaming 使用两个可选阶段，但最终仍是一条管线：

```text
Stage A: per-session observation
  transcript -> session summary + candidate note signals + evidence refs

Stage B: scope consolidation
  current snapshot + accepted candidates + usage -> staged patch
```

Stage A：

- 主要提炼用户请求、纠正、决策、约束、未完成事项和可复用发现；
- 生成的是候选信号和摘要，不是未经复核的全局事实；
- 保留来源、时间、scope 和不确定性；
- 允许结果为空，不能为了产出而编造记忆。

Stage B：

- 只处理一个 scope；
- 读取当前 memory snapshot、索引、usage 和 workspace diff；
- 决定新增、更新、合并、失效或删除；
- 输出 staged patch，而不是直接修改正式目录；
- patch 必须引用 evidence 或说明它是模型整理出的派生结构；
- 提交前重新检查 snapshot revision，过期结果直接丢弃。

Consolidation 输入不直接塞入全部 memory，而是：

```text
current bootstrap
  + changed files diff
  + selected stage-A candidates
  + relevant usage/citation metadata
```

Dreaming 运行时：

- 禁止网络和无关 MCP；
- 只允许写 staging 和指定 memory scope；
- 禁止递归触发新的 Dreaming；
- 使用 per-scope lease；
- 失败时保留旧 snapshot；
- 提交后重新生成 index 和 bootstrap。

### 25.5 Representation 和 Provider Adapter

以下能力属于同一层的 adapter，不属于不同的记忆系统：

```text
LexicalIndex
SemanticIndex
Reranker
RepresentationBuilder
StorageBackend
```

Adapter 只能实现一种技术能力，不能同时决定：

- 什么值得记；
- scope 如何划分；
- 何时注入；
- 写入是否批准；
- 哪条记忆是真相。

RepresentationBuilder 可以生成：

- linked wiki；
- topic pages；
- hierarchical tree；
- summary tree；
- entity/relation index。

所有表示都必须能追溯到 notes 或 evidence。表示删除后，核心记忆仍应可搜索和读取。相似地，SemanticIndex 删除后，LexicalIndex 和原文读取必须继续工作。

外部 Provider 可以通过 adapter 接入，但必须遵守同一 `search/read/write` 契约，并且不能成为 Harness 或 policy 的上层。

### 25.6 Benchmark 基线阶梯

至少保留以下基线：

1. 无记忆；
2. 只搜索 evidence/transcript；
3. 只有模型自由 notes；
4. notes + lexical search；
5. notes + lexical search + Dreaming；
6. notes + representations + search；
7. 完整管线；
8. 完整管线 + semantic/rerank adapter。

每一级都使用相同模型、Harness、工具权限和 evaluator。不允许给 Mneme 的条件增加 benchmark 专用提示或手写答案路径。

除任务正确率外，必须记录：

- rescue：有记忆后解决、无记忆时失败的任务；
- harm：有记忆后反而失败或引入错误前提的任务；
- stale hit：召回已过期内容；
- conflict hit：召回与当前事实冲突的内容；
- wrong-scope hit：跨项目或跨用户污染；
- abstention：没有可靠记忆时是否明确不知道；
- evidence precision：引用是否真的支持回答；
- bootstrap、search、read、Dreaming 各自的 token；
- 首次命中延迟和完整回答延迟；
- memory 存储增长和清理效果。

发布门槛不是“平均分略高”，而是：

- 正确率或关键能力有稳定提升；
- harm 没有显著上升；
- 跨 scope 污染为零；
- token 和延迟增长有明确上限；
- 去掉某个可选 adapter 后，主管线仍然成立。

### 25.7 实施顺序调整

在现有实施阶段内，建议按以下顺序落地：

1. Bootstrap Builder：冻结、动态预算、确定性裁剪。
2. Search：FTS/BM25、行号锚点、bounded read、lineage dedupe。
3. Evidence 和 memory 两种 domain 共用结构化结果。
4. Dreaming Stage A/B、diff、staging、原子提交。
5. usage/citation 反馈与 bootstrap 晋升。
6. 可选 semantic、rerank、hierarchy 和 graph adapter。
7. 每次新增 adapter 都先跑基线阶梯，再决定是否保留。

### 25.8 核心记录和索引字段

Markdown 正文仍然是模型可读写的记忆内容，`.memory-meta/index.sqlite` 保存可重建的操作元数据。正文是内容源，index 是检索和生命周期加速层；index 丢失不能导致正文丢失。

逻辑上的 `MemoryNoteRecord`：

```text
note_id
scope
path
state
revision
content_hash
created_at
updated_at
valid_from
valid_until
last_verified_at
supersedes
superseded_by
evidence_refs[]
source_hashes{}
security_scan
priority_hint
author
last_used_at
usage_count
```

说明：

- `priority_hint` 只保存“用户明确要求优先”或“模型声明为重要”等提示，不是固定语义类型。
- `evidence_refs` 指向 transcript event、文件 hash、测试结果或外部来源。
- `source_hashes` 用于检测内容漂移。
- `security_scan` 取值至少为 `clean | blocked | pending`，`blocked` 永远不能进入 Bootstrap。
- `deleted` 状态的正文不存在，元数据移动到 tombstone。

逻辑上的 `SearchDocument`：

```text
note_id
scope
path
line_start
line_end
state
title
body
code_terms
links[]
updated_at
content_hash
security_scan
```

索引实现必须支持：

- 按 `state` 做硬过滤；
- 按 `scope`、路径、时间和 session lineage 过滤；
- 返回路径和行号；
- 通过 `content_hash` 检测文件被外部修改；
- 在全量重建时保持确定性；
- 删除状态优先于索引内容，不能因为索引滞后复活旧笔记。

逻辑上的 `BootstrapManifest`：

```text
scope
memory_generation
model_capability_profile
token_budget
selected_note_ids[]
selected_paths[]
rendered_hash
omitted_notes
created_at
```

BootstrapManifest 用于缓存、审计和复现。相同 generation、能力 profile 和预算必须生成相同结果。

### 25.9 Bootstrap 选择算法

Bootstrap 不按“最近写入”简单排序，也不自动注入所有 pinned 内容。

候选过滤顺序：

```text
1. scope 必须匹配
2. state 必须是 active
3. security_scan 必须是 clean
4. valid_until 未过期
5. 不是 superseded
6. 不包含已经失败验证的 source hash
7. 路径和单文件大小满足 policy
```

候选排序使用确定性分层：

```text
priority_tier
  user_explicit
  pinned
  frequently_used
  recently_verified
  map_entry

same tier:
  updated_at desc
  stable note_id asc
```

预算打包：

1. 先保留记忆使用说明和必要边界；
2. 放入 `MEMORY.md` 的入口摘要；
3. 放入最高层级的 active notes；
4. 按文件边界裁剪，不切断条目、链接或引用；
5. 剩余预算依次加入主题入口；
6. 每个文件有单次注入上限，避免一个大文件吃光预算；
7. 被省略的数量和类别写入 manifest，不把省略内容正文写进 prompt。

预算释放规则：

- `stale`、`superseded`、`archived`、`deleted` 立即释放预算；
- 删除后必须重新构建 bootstrap；
- 当前预算不足时，高优先级内容保留，低优先级入口先被省略；
- 不允许把未通过安全扫描的内容替换为“保留原文但不注入”的占位正文。

### 25.10 Search 评分、去重和读取

默认搜索返回 active 内容和 evidence，但两者的 authority 不同：

- `memory` 结果是派生上下文，必须可回到 evidence；
- `evidence` 结果是原始证据，优先级高于模型笔记；
- `all` 结果必须在每个 hit 上标明 `domain` 和 `authority`。

候选生成：

```text
lexical_candidates = FTS5(query, filters)
semantic_candidates = optional_index(query, filters)
```

默认合并使用可复现的 rank fusion：

```text
rrf_score(document) =
  sum(1 / (rrf_k + rank_in_each_candidate_list))
```

`rrf_k` 是 policy 参数，不由 benchmark 名称决定。每个返回结果必须携带：

```text
lexical_rank
semantic_rank
rrf_score
freshness
scope_match
state
source_class
```

排序前强制执行：

- `state != active` 默认排除；
- `security_scan != clean` 排除；
- scope 不匹配排除；
- 已删除 note_id 排除；
- 同一 session lineage 在 discovery 阶段只保留一个代表；
- 同一路径的多个 chunk 合并为页面级候选。

结果分层：

1. **discovery**：只返回短 snippet、路径、行号、时间和命中原因。
2. **hydrate**：只对最高排名和模型明确请求的结果展开上下文窗口。
3. **read**：用稳定 anchor 读取指定行段，返回 bounded content 和 `truncated`。

读取约束：

- snippet 长度由剩余 token budget 计算，不使用全场景固定值；
- hydrate 只展开命中行附近的有限窗口；
- 每个 hit 必须有 `content_hash`，index 与正文不一致时拒绝使用缓存；
- 被删除笔记的旧 URL、旧 citation 和旧 cache 只返回 `deleted`；
- 搜索结果不能直接作为最终事实，涉及改变状态的内容必须读取原文或 live source。

### 25.11 删除事务协议

删除是独立事务，不依赖 Dreaming 完成。

输入：

```text
scope
selector
mode = stale | archive | delete_duplicate | hard_delete
reason
actor
evidence_refs
```

执行顺序：

1. 获取 scope 写锁；
2. 解析 selector 到唯一 note_id；
3. 检查 revision、scope 和权限；
4. 写 tombstone 或状态更新；
5. 从 active workspace 移除或移动正文；
6. 更新链接表，删除反向链接；
7. 标记所有派生页面需要重建；
8. 递增 `memory_generation`；
9. 使 bootstrap、search cache 和 citation cache 失效；
10. 提交后异步通知外部 Provider。

如果第 5 步文件移动失败，状态仍保持 active 并回滚事务；如果第 6 至 9 步失败，状态已经提交，所有查询必须按状态过滤，并进入 repair queue。

硬删除额外要求：

- 删除正文和可恢复版本；
- 清空外部 Provider 的镜像内容；
- 保留不含正文的最小 tombstone；
- 如果外部 Provider 删除失败，在 repair queue 中重试，不能重新把内容同步回来。

### 25.12 Dreaming Patch 格式

Dreaming 不直接编辑正式目录，只输出 staged patch。

```text
MemoryPatch
  scope
  base_generation
  base_snapshot_hash
  operations[]

MemoryOperation
  op = create | update | rename | supersede | archive | restore | delete
  note_id
  path
  before_hash
  content
  evidence_refs[]
  reason
```

约束：

- `update`、`rename`、`supersede`、`archive` 和 `delete` 必须带 `before_hash`；
- `create` 不允许猜测已存在的 note_id；
- `supersede` 必须同时指出新旧 note；
- `delete` 必须带 reason 和证据，或者来自用户明确 forget；
- 没有任何 evidence 的组织性页面可以存在，但必须标记为派生表示；
- patch 中不得包含 transcript 原文的大段复制。

提交流程：

```text
acquire scope lease
  -> recover any interrupted transaction
  -> load current generation
  -> verify base_generation and base_snapshot_hash
  -> capture rollback snapshot
  -> write staged receipt and transaction marker
  -> apply patch while holding the scope lock
  -> validate paths、links、security、budget、state transitions
  -> increment memory_generation
  -> rebuild affected search documents
  -> rebuild bootstrap if used
  -> write applied receipt
  -> clear transaction marker
  -> release the scope lock
  -> emit audit and usage records
```

正文 patch 在原 workspace 上执行，而不是先复制一套完整可写仓库再替换目录。
外部可见的原子性由完整的 scope 锁区间保证：读取方在锁释放前不会进入。
如果进程中途退出，transaction marker 会让下一次访问先恢复 patch 前 snapshot。

如果 generation 已变化：

- patch 标记为 superseded；
- 不重试旧 patch；
- 重新读取最新 snapshot 后由 Dreaming 生成新 patch。

### 25.13 缓存和失效

必须有以下独立版本号：

```text
memory_generation
index_generation
link_graph_generation
bootstrap_manifest_hash
security_policy_version
```

缓存 key 至少包含：

```text
scope
memory_generation
model_capability_profile
token_budget
```

失效规则：

- 任一 note 状态变化：递增 `memory_generation`；
- 任何正文 hash 变化：使对应 SearchDocument 失效；
- 链接变化：递增 `link_graph_generation`；
- 安全策略变化：重新扫描并清空 bootstrap/search cache；
- 外部 Provider 返回旧版本：只作为候选，不能覆盖 canonical memory；
- 进行中的 Dreaming 在 generation 变化后不得提交。

### 25.14 失败处理矩阵

| 组件 | 失败 | 用户可见行为 | 恢复 |
|---|---|---|---|
| Evidence commit | 写失败 | 当前任务继续，显示持久化告警 | 后台重试，不能丢当前任务 |
| Memory write | 文件或锁失败 | 返回普通工具错误 | 模型可重试，不改变旧 revision |
| Search index | 查询失败 | 退回路径/文本扫描 | 标记 dirty，后台重建 |
| Index lag | 旧文档仍存在 | 状态过滤后返回空 | repair queue，不返回 deleted 内容 |
| Dreaming | agent 失败 | 使用旧 snapshot | 保留 lease 结果，稍后重试 |
| Patch commit | generation 冲突 | 丢弃旧 patch | 重新生成 patch |
| Bootstrap | 预算或渲染失败 | 使用无记忆启动或最小 map | 记录 manifest 错误并降级 |
| External provider | 同步或删除失败 | canonical memory 仍正确 | 后台补偿，不反向覆盖本地 |

### 25.15 验收和回归测试

必须包含以下确定性测试：

1. `active` 笔记能进入 bootstrap，`stale`、`archived`、`deleted` 永远不进入。
2. 删除一条被引用笔记后，search、bootstrap、wiki 和反向链接同时失效。
3. index 删除或损坏后，正文仍可读取，重建结果稳定。
4. 索引滞后时，已删除 note_id 不会因为旧文档重新出现。
5. 两个 Dreaming 同时处理同一 scope，只有一个 patch 能提交。
6. 同一 scope 的 edit revision 冲突会拒绝旧写入。
7. hard delete 清理正文、版本、派生引用和外部镜像。
8. 预算从大变小后，低优先级内容被省略，条目不被切断。
9. memory 中注入攻击文本时，只能作为数据，不改变 policy 或权限。
10. evidence search 命中历史事件后，不会自动生成 durable note。

验收指标：

- 删除后默认上下文泄漏次数为 0；
- 删除后默认搜索结果泄漏次数为 0；
- stale 进入 bootstrap 的次数为 0；
- 索引重建后同一 query 的结果集和排序可复现；
- 每次 bootstrap 都能解释选择了哪些 note、为什么选择、省略了什么；
- 取消 semantic/rerank/hierarchy adapter 后，lexical 主链路仍通过全部基础测试。

## 26. 最终不变量

```text
Transcript 是证据。
Notes 是对未来的预测。
Representations 是导航。
Injected context 是小型方向卡。
Dreaming 负责向后检查并整理。
Stale、superseded、archived 和 deleted 默认不进入上下文。
删除必须先退出检索，再清理正文和派生表示。
模型决定 salience。
Harness 强制边界。
权限永远不能来自记忆。
```
