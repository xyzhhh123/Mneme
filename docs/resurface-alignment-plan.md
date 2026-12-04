# Mneme x Resurface 检索服务对齐计划

## 文档状态

- 状态：Phase 0–6 已实现，Phase 7 保留为可选产品决策
- Mneme 基线：`c7179c3`
- Resurface 参考版本：`2e56bdb Update to version 6`
- Resurface 本地源码：`H:\Desktop\LLM learning\AgentLearn\Resurface`
- 本文只规划检索服务能力，不改变 Mneme 的记忆生命周期和 Harness 中立边界

### 已完成基线

以下能力已经在当前 Mneme 中实现，不再作为待办重复规划：

- semantic、temporal、hierarchy、graph 的可选 route 异常边界和 lexical fail-open；
- cursor 不再扩大候选窗口，固定页大小在候选窗口内稳定；
- `RelationContribution.score` 兼容属性；
- `superseded_by` 已定义为 audit-only，不参与默认候选生成；
- route latency、relation generation/weight、relation provenance。

本计划从这些基线继续，重点转向 busy 语义、generation 一致性、leased index、
运维工具和确定性运行门禁。

## 1. 目标

Mneme 当前在记忆语义、候选路由和解释字段上已经比 Resurface 更完整，但在以下检索服务
工程能力上仍有明显差距：

1. dense 索引常驻和增量刷新；
2. 多级 generation 与 reader lease；
3. 容量耗尽和依赖故障的区分；
4. missing vector、backfill 和运行配置检查；
5. 检索路径真实启用、并发一致性和部署门禁；
6. 跨数据变更的 snapshot pagination。

本计划的目标不是把 Mneme 改造成 Resurface，而是吸收 Resurface 在检索服务失效边界上的
实现经验，使 Mneme 的 semantic retrieval 在生产负载下具备可预测的延迟、明确的降级语义
和可验证的运行状态。

## 2. 产品边界

Resurface 是一个 SQLite 证据检索服务：

```text
append evidence
  -> keyword + dense recall
  -> RRF
  -> optional rerank
  -> source + neighbors
```

Mneme 是一个长期记忆运行时：

```text
scope + lifecycle
  -> Markdown memory + append-only evidence
  -> lexical / semantic / temporal / hierarchy / graph routes
  -> RRF + optional rerank
  -> citations / usage / Bootstrap / Dreaming
```

因此以下 Resurface 行为不直接搬入 Mneme：

- 固定 HTTP `/add`、`/search`、`/health` 合约；
- 只有 record `valid` 标志、没有 note lifecycle；
- 不允许更新和删除；
- 由应用层负责 auth、request normalization 和 HTTP 503；
- 只有 keyword/dense 两路召回。

Mneme 应吸收的是其索引生命周期、失败边界和验证方法。

## 3. Resurface 源码学习索引

### 3.1 Dense index、generation、lease

| Resurface 文件 | 重点 |
| --- | --- |
| `core/dense_index.py` | `DenseIndex`、`SpaceIndex`、三类 generation、build/refresh、lease、retire、byte budget、heavy gate、`SearchBusy` |
| `core/vector_store.py` | `(model, content_hash)` 向量持久化、批量读取、事务内 generation bump |
| `core/vector_cache.py` | content-hash cache、single-flight、等待者错误传播、query/backfill deadline |
| `core/recall.py` | `DenseRecall` 如何获取 leased index、限制 backfill、维持 keyword fallback |
| `core/engine.py` | `Core.search()` 的 recall -> RRF -> rerank -> enrich 顺序，以及 `find_missing_vectors()` |

建议检索：

```text
class DenseIndex
class SpaceIndex
class SearchBusy
def _read_gens
def _build
def _refresh_missing
def _fit_budget
def _lease
def scores
```

### 3.2 RRF、rerank 与结果组装

| Resurface 文件 | 重点 |
| --- | --- |
| `core/rerank.py` | `merge_rrf()`、向量 rerank、最终 rank |
| `core/engine.py` | `recall_candidates()`、`search()`、session 分组 |
| `core/models.py` | `SearchHit.path_scores`、邻居字段和最终结果形状 |
| `core/store.py` | `keyword_search()`、`neighbors()`、enrich 时的可见性语义 |

### 3.3 运行状态和运维工具

| Resurface 文件 | 重点 |
| --- | --- |
| `app/main.py` | `/health` 数据库探针、运行中配置、build digest |
| `app/config.py` | recall path、dense budget、deadline、rerank 配置校验 |
| `scripts/count_missing_vectors.py` | 只读统计事实缺失向量，不把 pending 表当成最终事实 |
| `scripts/backfill_vectors.py` | 按 space/batch 回填，provider 失败按 record reconcile |
| `scripts/deploy_check.py` | 检查运行配置、dense 真实启用、search smoke |
| `scripts/tree_digest.py` | 构建内容指纹，防止部署版本不可确认 |

### 3.4 评测和回归测试

| Resurface 文件 | 重点 |
| --- | --- |
| `eval/ruler/dense.py` | dense service harness、调用计数和环境配置 |
| `eval/ruler/gate_check.py` | serial dense、keyword-only、concurrent dense 一致性 gate |
| `core/tests/test_dense_search_load.py` | generation、refresh、lease、eviction、heavy gate 和并发行为 |
| `core/tests/test_vector_cache.py` | single-flight 异常回收 |
| `tests/test_deploy_configuration.py` | `/health` 必须反映真实运行配置 |
| `tests/test_health_dense.py` | dense 开启时 health 不依赖 provider |
| `tests/test_fusion.py` | rerank 只消费融合后的 top-N |

## 4. 当前差距

| 能力 | Mneme 当前 | Resurface | 优先级 |
| --- | --- | --- | --- |
| kept dense index | `SemanticIndex` 缓存 documents/vectors，但搜索仍每次筛选并读取向量 | 进程内 `DenseIndex` 保存 space 快照和共享 vector pool | P1 |
| generation | `store.generation()` 驱动整份 document view；evidence rebuild 不参与该 generation，`semantic_generations` 也尚未形成三层刷新协议 | `epoch`、`space:*`、`vectors:*` 分别控制失效与增量刷新 | P1 |
| backpressure | embedding semaphore 超时最终成为 semantic route 降级 | heavy gate 耗尽显式返回 busy | P1 |
| fail-open | optional semantic/relation/temporal route 已有异常边界 | dense 依赖错误降级 | 已完成基线 |
| reader lifetime | vector LRU cache，但没有 index reader lease | leased index 不被淘汰，替换后等待 reader 结束再释放 | P2 |
| operational state | route diagnostics、pending count | health 顶层返回 running config、依赖探针和 build | P2 |
| missing vector tooling | `pending_count()`、`prebuild_documents()` | 只读 count、批量 backfill、dry-run 和 per-record reconcile | P2 |
| evaluation gate | 单元/集成测试和 LongMemEval-V2 | dense path 真调用、serial/concurrent 一致性、部署回读 | P2 |
| pagination snapshot | 固定候选窗口内分页稳定；页面之间发生写入时仍没有 snapshot 语义 | 无直接对应能力 | P2 |
| route breadth | 11 routes，lifecycle/graph/temporal | keyword/dense 两路 | Mneme 领先 |
| result provenance | route + relation + rerank 分数 | `path_scores` | Mneme 领先 |
| CJK lexical | 独立 trigram FTS | 默认 tokenizer 非词级中文 | Mneme 领先 |

## 5. 实施阶段

| 阶段 | 优先级 | 依赖 | 状态 |
| --- | --- | --- | --- |
| 0. 冻结基线和错误契约 | P0 | 无 | 已完成 |
| 1. failure/backpressure 语义 | P1 | 阶段 0 | 已完成 |
| 2. memory/evidence/vector generation | P1 | 阶段 0 | 已完成 |
| 3. leased space index 和 byte budget | P1 | 阶段 2 | 已完成 |
| 4. missing/backfill/runtime status | P2 | 阶段 2 | 已完成 |
| 5. 确定性运行门禁 | P2 | 阶段 1、3 | 已完成 |
| 6. snapshot pagination | P2 | 独立评审 | 已完成 |
| 7. 结果组装对齐 | 可选 | 阶段 1–3 | 未纳入本轮 |

当前验证基线：

- full suite：`251 passed, 1 skipped`；
- maintenance scripts：`mneme-missing-vectors`、`mneme-backfill-vectors`、
  `mneme-retrieval-status`；
- snapshot cursor 保持整数 API，stale cursor 使用
  `SearchResults.cursor_status="stale"`。
- 审计补强：真实 schema corruption 映射、domain document caches、epoch bump、
  leased-retired 计入 process budget、CLI failure envelopes、migration/dual-read、
  benchmark manifest、legacy cursor 边界和 snapshot bytes budget。
- snapshot bytes 是完整对象图估算，并通过 `snapshot_bytes_estimated` 显式暴露；
  benchmark manifest 缺字段会直接失败，duplicate rate 按单次结果计算。

### 阶段 0：冻结基线和错误契约

#### 目标

在修改索引结构前，先固定当前已完成能力、状态枚举和异常分类，避免实现过程中反复改变
公开语义。

#### 设计

- 以 `c7179c3` 为基线，PR 描述中列出“已完成项”和“本轮变更项”；
- `RouteDiagnostic` 增加向后兼容可选字段：`retryable`、`error_class`；
- 状态枚举增加 `busy`；
- 明确 `SearchResults` 的 route 降级与全局失败边界；
- 给 generation schema、runtime status 和 CLI JSON 输出定义 version 字段；
- 确定 semantic vector pool 的 scope 隔离方式。

#### 验收

- 现有 route diagnostics 在不设置新字段时保持兼容；
- busy、unavailable、timeout、integrity failure 都有唯一归类；
- 后续阶段不需要再次改名公开状态字段。

### 阶段 1：统一 semantic failure 和 backpressure 语义

#### 目标

先修正确性边界，再改索引结构。optional route 的依赖失败必须降级，容量耗尽必须显式
表示，不得把“资源不足”伪装成“没有候选”。

#### 错误分类

| 情况 | 行为 | 结果 |
| --- | --- | --- |
| provider unavailable | semantic route 降级 | `status=unavailable`，lexical 继续 |
| provider/query deadline | semantic route 降级 | `status=timeout`，lexical 继续 |
| heavy gate 或并发预算耗尽 | 可选 route 标记 busy | `status=busy, retryable=true`，lexical 继续 |
| 单个 relation index 查询失败 | 可选 route 降级 | `status=unavailable`，lexical 继续 |
| schema/corruption/invariant violation | 全局完整性错误 | 抛 `RetrievalIntegrityError` |
| unexpected programming error | 不伪装为空结果 | 上抛，由测试和宿主暴露 |

#### 设计

- 定义 `SemanticBusy` 和 `RetrievalIntegrityError`；
- busy 是本进程 memory service 中可重试的 route 状态，不默认让整个 `/search` 失败；
- `RouteDiagnostic` 增加 `retryable` 和 `error_class`，保持旧构造调用兼容；
- `temporal`、`hierarchy`、`graph`、semantic 和 rerank 使用同一错误分类映射；
- 保持 `rerank_fail_open` 当前语义，但将 timeout、contract error、busy 分开记录；
- integrity error 不得被 route guard 吞掉。

#### 对应 Mneme 文件

- `mneme/retrieval/service.py`
- `mneme/retrieval/policy.py`
- `mneme/retrieval/types.py`
- `mneme/index/semantic.py`
- `mneme/retrieval/rerank.py`

#### 验收

- 注入 graph/hierarchy/temporal 查询异常，lexical 结果仍返回。
- 注入 semantic provider 异常，route 为 `unavailable`。
- 耗尽 heavy gate，返回专用 busy 状态，不返回空 semantic route。
- 所有降级路径有 latency 和 reason。
- schema corruption fixture 必须抛出 `RetrievalIntegrityError`，不得返回空结果。

### 阶段 2：三层 generation 和增量 semantic refresh

#### 目标

把当前“store generation 变化后重建完整 document view”细化为可定位、可增量的失效协议。

#### Generation

| Key | 语义 |
| --- | --- |
| `semantic:epoch` | wipe、schema reset 或全局重建 |
| `scope_generation.generation` | memory units 文档集合变化 |
| `semantic:documents:evidence` | evidence documents/elements 文档集合变化 |
| `semantic:vectors:<provider_identity>` | 某 provider/representation 的向量集合变化 |

`semantic:documents:memory` 仅作为早期概念名称保留在讨论中；实际实现直接使用
`scope_generation.generation`，没有对应的独立 SQLite key。

#### 设计

- Mneme 每个 scope 使用独立 SQLite；key 中的 scope 边界由 workspace 数据库本身提供，
  不再重复拼 scope id。
- `EvidenceIndex.rebuild()` 和 `rebuild_session()` 必须在提交事务内递增
  `semantic:documents:evidence`。
- `SemanticIndex` 的 document cache key 使用
  `(memory_generation, evidence_generation, semantic:epoch, schema_version)`。
- memory 或 evidence generation 变化：只重建受影响的 document list。
- 仅 vector generation 变化：只查询缺失 content hash，不重新读取全部 note/evidence。
- build 完成后重新检查 generation；期间变化的结果可用于当前请求，但不保存为 kept snapshot。
- vector 写入和 vector generation bump 保持同一 SQLite 事务。
- provider identity 必须包含 representation，避免 query/document/element 混用。
- 现有 `vectors:*` key 需要 migration/dual-read；新 schema 写入后保留一个版本周期的
  兼容读取逻辑。

#### 对应 Resurface 学习文件

- `core/dense_index.py`：`_read_gens()`、`_current_gens()`、`_build()`、`_refresh_missing()`
- `core/vector_store.py`：`put_vectors()`
- `core/db.py`：generation 读取与事务

#### 对应 Mneme 文件

- `mneme/index/semantic.py`
- `mneme/index/builder.py`
- `mneme/index/evidence.py`
- `mneme/storage/store.py`
- `mneme/retrieval/service.py`
- `mneme/index/__init__.py`

#### 验收

- scope 不变、仅新增 vector 时，不重建全部 documents。
- 只重建 evidence index 时，semantic document cache 必须失效。
- memory generation 不变、evidence generation 改变时，不重建 memory unit view。
- 构建中 generation 改变，旧 build 不进入 kept index。
- provider identity 变化不复用旧向量。
- 并发查询不会读到半构建 generation。
- 旧 `vectors:*` generation 可以迁移或兼容读取。

### 阶段 3：SemanticSpaceIndex、lease 和 byte budget

#### 目标

避免每次 semantic search 都重新筛选全部文档和读取向量，建立可复用但仍可失效的空间索引。

#### 设计

建议在 `SemanticIndex` 内部引入：

- `SemanticSpaceIndex`：保存 source ids、content hashes、vectors、missing list 和 generations；
- `SemanticVectorPool`：默认按
  `(scope_id, provider_identity, representation, text_hash)` 隔离；如果实现证明可以安全
  跨 scope 共享，必须单独评审隐私、计费和淘汰语义；
- reader lease：查询开始时 lease，所有正常返回、异常、取消路径都在 `finally` 中归还；
- retire：generation 替换时旧 index 等最后一个 reader 结束再释放；
- byte budget：分别统计 raw vector bytes、ids/hashes、Python object overhead 和 missing
  text；至少提供 process-wide hard budget 与 per-scope soft budget；
- heavy gate：build、refresh 和全量 dot product 使用独立并发槽位；
- LRU：仅淘汰无人读取的 scope index。

首版仍然允许 O(N) dot product，不引入 ANN、HNSW 或外部向量数据库。

#### 对应 Resurface 学习文件

- `core/dense_index.py`：`SpaceIndex`、`_lease()`、`_retire()`、`_release()`、`_fit_budget()`
- `core/vector_cache.py`：single-flight 和 deadline
- `core/recall.py`：query 路径如何 lease 并在 finally 中归还
- `core/tests/test_dense_search_load.py`：lease、eviction、refresh、heavy gate 场景

#### 验收

- 相同 scope 的重复 query 不重新读取全部 vectors。
- 被 query lease 的 index 不会被 eviction。
- 替换 generation 时 active reader 继续读取旧 snapshot。
- budget 超限时只淘汰 idle index。
- heavy slot 耗尽返回 busy，不静默返回空 semantic candidates。
- 取消或异常退出后 lease 计数必须回到基线。
- 跨 scope 内容相同不会共享未经评审的进程级 vector entry。

### 阶段 4：missing vector、backfill 和运行状态

#### 目标

把当前 pending 诊断提升为可运维、可验证、与事实一致的向量维护能力。

#### 新增工具

建议新增：

```text
mneme/cli/count_missing_vectors.py
mneme/cli/backfill_vectors.py
mneme/diagnostics/retrieval_status.py
```

功能：

- 以只读 SQLite URI 扫描 valid/visible documents 与 vector 表的事实差集；
- pending 表只解释失败原因，不作为“是否缺失”的唯一事实；
- backfill 支持 `--scope`、`--batch`、`--dry-run`、provider 失败 per-record reconcile；
- runtime status 返回 provider identity、route 开关、预算、deadline、kept index stats 和
  missing count 的来源说明；
- Mneme 核心不直接实现 HTTP health；由 Harness 暴露。

#### CLI 和迁移契约

- `pyproject.toml` 增加 `[project.scripts]` 入口，例如 `mneme-missing-vectors`、
  `mneme-backfill-vectors`、`mneme-retrieval-status`；
- 每个命令支持 `--json`，输出 schema 包含 `schema_version`、`status`、`counts`、
  `errors` 和 `generation`；
- 明确稳定 exit code：成功、发现缺失、busy/retryable、integrity failure；
- backfill 每个 batch 独立事务；provider 失败记录 per-record reason，不回滚已成功批次；
- generation schema 带 version；实现 dual-read 后再切换默认写入；
- 提供禁用新版 kept index 的配置开关和降级到当前 semantic path 的路径。

#### 对应 Resurface 学习文件

- `scripts/count_missing_vectors.py`
- `scripts/backfill_vectors.py`
- `app/main.py`：`/health`
- `app/config.py`：running config
- `tests/test_deploy_configuration.py`
- `tests/test_health_dense.py`

#### 验收

- pending 为空但 vector 缺失时，count 仍能发现。
- provider 失败时 backfill 不把 SQLite 写入错误吞成 embedding failure。
- 运行状态不泄露 API key、base URL 或其他 secret。
- 统计脚本和 backfill 使用同一 missing 定义。
- CLI 的 JSON schema 和 exit code 有集成测试。
- generation schema migration 和旧 key 兼容路径有测试。
- 关闭新版 kept index 后仍能回到当前 semantic 行为。

### 阶段 5：检索运行门禁

#### 目标

验证 dense/rerank/relation 路径不是“配置开着但实际没运行”。

本阶段是运行门禁，不重新引入已明确排除的阶段 4 检索消融矩阵。

#### 确定性 CI gate

CI 使用固定 fixture、fake provider 和显式调用计数，不依赖网络或机器速度：

1. lexical-only 基线；
2. dense serial；
3. dense concurrent；
4. dense concurrent 与 serial 的 ids/顺序完全一致；
5. dense 与 lexical 至少有一个 target 不同，证明 dense 真参与；
6. rerank 必须只消费融合后的 top-N；
7. provider 不可用时 lexical 结果不下降；
8. heavy gate 耗尽时必须出现 busy，不得静默空 dense；
9. relation route 查询异常时 lexical 仍可用。

CI 断言只覆盖功能、状态和确定性：

- dense 调用次数必须大于零；
- serial/concurrent ids 和顺序一致；
- busy、timeout、unavailable、integrity error 分类准确；
- 分页固定 `limit` 无重复、无漏项；
- route latency 字段存在，但不设机器相关的绝对阈值。

#### Benchmark 指标

以下指标进入独立 benchmark，不作为普通 CI 通过条件：

- recall@k；
- p50/p95 latency；
- query embedding latency；
- backfill attempts；
- kept index build/refresh latency；
- index bytes、pool bytes、leased/retired spaces；
- busy 次数；
- degraded route 次数；
- token / result 数量；
- 重复率与分页重叠率。

Benchmark manifest 必须记录 dataset、k、provider identity、并发度、机器环境和版本；
不同环境的 latency 阈值不能直接复用。

#### 对应 Resurface 学习文件

- `eval/ruler/dense.py`
- `eval/ruler/gate_check.py`
- `core/tests/test_dense_search_load.py`
- `tests/test_fusion.py`
- `tests/test_deploy_check_script.py`

#### 对应 Mneme 文件

- `mneme/tests/test_semantic_retrieval.py`
- `mneme/tests/test_retrieval_enhancements.py`
- `bench/`
- `mneme/evaluation/`

### 阶段 6：跨数据变更的 snapshot pagination

#### 目标

当前 cursor 固定候选窗口已经解决“cursor 本身扩大候选集”的问题。本阶段只处理页面之间
发生写入时的 snapshot 漂移。

必须先回答：

- snapshot 只保存在进程内，还是持久化到 scope SQLite；
- snapshot token 如何编码进 cursor，同时保持现有 int cursor 兼容；
- snapshot 的 TTL、最大数量和内存预算；
- scope 写入后已有 snapshot 是否继续可见，还是返回 `stale_cursor`。

候选实现：

- 短期 in-memory snapshot registry，cursor 使用 token + offset；
- SQLite `search_snapshots`，保存 candidate identity 顺序和 generation；
- 若无 snapshot，则明确声明 offset pagination 只保证同一 generation 内稳定。

#### 验收

- snapshot 创建后可跨多页稳定读取；
- generation 改变时返回明确 `stale_cursor`，或继续读取冻结 snapshot；
- snapshot 有 TTL、容量和淘汰测试；
- 旧 int cursor 的无 snapshot 行为有明确文档和兼容测试。

### 阶段 7：结果组装对齐

优先级低于索引、故障边界和 pagination snapshot，可按产品需要选择：

- session 分组是否成为默认；
- neighbor 是否参与最终 top-k；
- 是否增加 `path_scores` 等价的 per-route score；
- 关系候选和主命中的 lineage 去重规则是否统一。

对应 Resurface：

- `core/engine.py`
- `core/models.py`
- `core/store.py` 的 `neighbors()`

## 6. 实施顺序

建议独立提交：

1. `docs(retrieval): freeze Resurface alignment contracts`
2. `fix(retrieval): add busy and integrity error taxonomy`
3. `feat(semantic): add memory/evidence/vector generations`
4. `feat(semantic): add leased space index and byte budget`
5. `feat(semantic): add missing-vector, backfill, and status tooling`
6. `test(retrieval): add deterministic semantic runtime gates`
7. `bench(retrieval): add semantic runtime metrics`
8. `feat(retrieval): add snapshot pagination`（单独评审）

阶段 1、2 不应合并。先保证错误语义，再改变索引生命周期。

## 7. 明确不做

- 不把 Mneme 改成固定 HTTP 服务；
- 不在 Mneme core 中加入 auth、Web UI 或宿主权限；
- 不复制 `valid` 布尔模型替代 Mneme lifecycle；
- 不把 semantic/ANN 当成唯一召回路线；
- 不引入 HNSW/FAISS 作为首版前置条件；
- 不恢复已排除的阶段 4 检索消融矩阵；
- 不为了对齐 Resurface 而降低 relation/temporal/hierarchy 的解释能力。

## 8. 完成定义

- optional route 失败不会中断 lexical 主链路；
- busy 与 unavailable/timeout 有明确且可测试的区别；
- integrity failure 不会被 route guard 吞掉；
- memory 与 evidence 更新都能使 semantic document cache 正确失效；
- semantic document view 和 vector cache 支持独立 generation 和增量 refresh；
- 高频 query 不再重复读取整份 scope vectors；
- lease 中的 index 不会被淘汰；
- process-wide byte budget 和 scope 隔离有可验证的上限；
- missing vector、backfill 和 runtime status 可独立运行；
- missing/backfill 的范围明确为持久化 semantic document vectors（memory units
  与 evidence-event windows），不包含 query-scoped `semantic_element` vectors；
- CLI JSON schema、exit code 和 generation migration 有测试；
- dense/rerank 运行门禁能证明路径真实启用；
- 普通 CI 只依赖确定性 gate，benchmark 指标独立运行；
- snapshot pagination 有明确的 TTL、generation 和 stale cursor 语义；
- 默认关闭的新能力不改变现有 Mneme 行为；
- 兼容现有公开检索 API，必要扩展使用可选字段或版本化迁移。

## 9. 风险

- in-memory index 与 Mneme scope 生命周期耦合过深，先保持 `SemanticIndex` 为 facade；
- 多 scope 并行可能放大内存预算，必须有 lease 和 idle eviction；
- generation 读写若不与 SQLite 事务一致，会产生旧索引复用；
- memory generation 单独存在而 evidence generation 缺失，会让 semantic view 在 evidence
  rebuild 后保持陈旧；
- relation/temporal 路由 fail-open 如果不统一，可能掩盖索引损坏；
- global vector pool 如果不带 scope 边界，会混合不同 scope 的内存计费和淘汰；
- busy 如果同时被设计成 route 状态和全局异常，会产生不一致的宿主行为；
- Resurface 是单进程写模型，其 lease/budget 经验不能直接证明多进程行为；
- O(N) dot product 仍是上限，除非另有 ANN 计划。
