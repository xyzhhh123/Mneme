# Mneme 检索增强路线图

## 文档状态

- 状态：阶段 1-3 已实现
- 范围：Mneme 核心检索管线
- 目标：提高融合后的排序质量，并补齐时间、层级和图关系召回
- 阶段 4 检索消融矩阵按需求排除

本路线图只覆盖以下三个阶段：

1. RRF 后置重排
2. 时间候选路由
3. 层级与图关系候选路由

不包含阶段 4 的检索消融矩阵，也不以引入更多 route 作为独立目标。每个新增能力默认关闭，
通过配置显式启用，并保持现有 lexical 主链路可用。

## 实施前基线

当前检索共有六条候选路由：

| Route | 搜索对象 |
| --- | --- |
| `memory_fts` | Markdown memory units |
| `evidence_event_fts` | 原始 evidence event |
| `evidence_element_fts` | 结构化 evidence element |
| `semantic_memory` | memory 语义向量 |
| `semantic_evidence` | evidence event 语义向量 |
| `semantic_element` | element 语义向量 |

当前主流程可概括为：

```text
query
  -> lexical / semantic candidate routes
  -> RRF rank fusion
  -> deterministic selection
  -> optional neighbor expansion
  -> pagination
```

现有设计已经包含 route budget、RRF、内容 hash 校验、生命周期过滤、语义 provider
降级和 route diagnostics。后续改动应继续复用这些边界，而不是在排序函数里硬编码来源偏好。

主要代码位置：

- `mneme/retrieval/policy.py`：route、预算、超时和检索开关
- `mneme/retrieval/service.py`：候选生成、RRF、过滤、邻居和分页
- `mneme/retrieval/types.py`：请求、命中结果和诊断结构
- `mneme/retrieval/rerank.py`：RRF 后置重排协议与语义实现
- `mneme/index/semantic.py`：语义向量缓存、索引与 provider 调用
- `mneme/index/builder.py`：heading units、links 与 backlinks
- `mneme/index/evidence.py`：evidence event 与原子 element

## 实现状态

| 能力 | 状态 | 默认 |
| --- | --- | --- |
| RRF 后置重排 | 已实现 | 关闭 |
| 时间候选路由 | 已实现 | 关闭 |
| 层级与图关系路由 | 已实现 | 关闭 |
| 阶段 4 检索消融矩阵 | 不做 | - |

所有新增能力都通过 `RetrievalPolicy` 显式启用。关闭时，原有六路由、生命周期过滤、
分页和读取契约保持不变。

实现后的硬化约束：

- graph target 重新应用时间窗口和 `path_prefix`；
- relation seed 使用固定 `relation_seed_limit`，不随分页游标增长；
- 每条基础 route 先截断到固定 seed 预算，再形成跨页稳定的 RRF seed pool；
- `note_links` 带 generation 和 weight，过期关系不参与查询；
- RRF 独立聚合 `RelationContribution`，记录展开距离、weight 和 lifecycle
  filters，重复命中不会丢失关系来源；
- evidence event 与 atomic element 保持 lineage 去重，但 parent/sibling
  relation provenance 会同时保留；
- `superseded_by` 保持 old -> successor 方向供审计，但 inactive old 不进入
  默认搜索 seed；
- reranker 的 top-N 受 `maximum_candidates` 约束，坏回包和 provider 异常默认
  fail open，缺失向量不标记为已重排；
- temporal、hierarchy、graph 和 rerank 都提供 latency 诊断。

## 目标管线

三个阶段全部启用后的目标流程：

```text
query
  -> lexical / semantic / temporal / hierarchy / graph candidate routes
  -> RRF rank fusion
  -> optional post-RRF reranker
  -> deterministic selection
  -> optional neighbor expansion
  -> pagination
```

约束：

- 所有 route 只负责产生有界候选，不直接决定最终答案。
- 所有候选必须经过同一套生命周期、有效性、内容和 scope 过滤。
- RRF 后的重排只调整顺序，不绕过过滤。
- 可选的 provider 或索引失败必须 fail open，保留 RRF 顺序。
- 任一阶段关闭后，现有六路由行为和默认配置应保持兼容。
- 每个新增信号都必须可解释，结果中保留 route contribution 和诊断信息。

## 阶段 1：RRF 后置重排

### 目标

在 RRF 完成多路融合后，对排名靠前的少量候选执行一次有界重排。RRF 擅长避免不同路线的
原始分数不可比，但无法判断融合后的候选与 query 的细粒度相关性；后置重排用于补足这一层。

### 建议接口

新增 `mneme/retrieval/rerank.py`，定义独立于 Provider 实现的候选重排协议：

```python
class CandidateReranker(Protocol):
    def rerank(
        self,
        query: str,
        candidates: tuple[SearchHit, ...],
        *,
        deadline: float,
    ) -> RerankOutcome: ...
```

首版实现应复用现有语义索引和 embedding provider，而不是引入新的外部服务：

- query 只编码一次。
- 候选向量优先从现有 content-hash vector cache 读取。
- 只处理 RRF 后的 top-N，不对全部候选执行重排。
- 不在搜索请求路径中无界生成缺失向量。
- 候选正文缺失或向量不可用时，该候选保留原 RRF 名次。

### 管线插入点

在 memory 和 evidence 两条搜索路径中，将插入点统一放在 RRF 与确定性选择之间：

```text
_fuse_ranked_hits()
  -> optional rerank
  -> _select_hits()
  -> _append_neighbors()
  -> _page()
```

重排只作用于 `rerank_top_n` 个候选。未进入 top-N 的候选保持原有相对顺序，并排在
已重排结果之后。不得在 `_append_neighbors()` 之后重排，否则分页和邻居扩展的稳定性会下降。

### Policy

在 `RetrievalPolicy` 中新增：

| 字段 | 建议默认值 | 含义 |
| --- | --- | --- |
| `rerank_enabled` | `False` | 是否启用后置重排 |
| `rerank_top_n` | `50` | 最多参与重排的 RRF 候选数 |
| `rerank_timeout_seconds` | `1.0` | query embedding 与重排总预算 |
| `rerank_weight` | `0.25` | 语义相似度在最终排序分中的权重 |
| `rerank_fail_open` | `True` | provider 失败时是否保留 RRF 顺序 |

默认关闭，确保未配置时行为与当前版本一致。`rerank_top_n` 必须受现有
`maximum_candidates` 约束，不能形成新的无界候选集。

### 排序与解释

最终排序分必须由确定性规则计算，例如：

```text
final_score =
    normalized_rrf_score * (1 - rerank_weight)
  + semantic_similarity * rerank_weight
```

首版必须保留：

- 原始 RRF 分数
- 语义重排分数
- 最终混合分数
- 是否参与重排
- 重排降级原因

实现时可将诊断附加到 `SearchResults` 或现有 `RouteDiagnostic`，但不得丢失每条命中已有的
`RouteContribution`。如果 `SearchHit` 的公开字段需要扩展，应使用向后兼容的可选字段。

### 失败语义

- 请求超过 `rerank_timeout_seconds`：记录 `timeout` 诊断，保留 RRF 顺序。
- provider 不可用或返回坏向量：记录 `unavailable` 诊断，保留 RRF 顺序。
- 部分候选没有向量：只对可用候选计分，其余候选保留 RRF 名次。
- `rerank_enabled=False`：完全不触发 embedding 和 vector 查询。

### 测试与验收

必须覆盖：

- 重排前后的确定性排序和稳定 tie-break。
- 只对 top-N 重排，top-N 外顺序不变。
- timeout、provider error、缺失向量时 fail open。
- 重排不绕过 active、expired、verification 和 content-hash 过滤。
- memory 与 evidence 两条路径使用相同插入顺序。
- 默认关闭时现有检索测试结果不变。

验收标准：

- 现有检索测试全部通过。
- 新开关关闭时无额外 provider 调用。
- 新开关开启时存在可观察的重排诊断。
- 分页和 neighbor 的 source identity 去重不退化。

## 阶段 2：时间候选路由

### 目标

当前时间条件主要作为过滤边界，不参与候选生成。时间路由用于在明确的时间窗口内增加一组
按事件时间或有效时间排序的候选，让“近期发生了什么”和“某段时间内的变化”更容易被召回。

### 新增 Route

建议增加两条 opt-in route：

| Route | 搜索对象 | 排序信号 |
| --- | --- | --- |
| `memory_recent` | 当前可见的 memory units | 规范化的 updated / validity 时间 |
| `evidence_recent` | 当前可见的 evidence events | event timestamp |

时间 route 必须同时满足：

- 存在明确的、有界的查询时间窗口。
- 保持 query 的主题约束，不能退化为“返回 scope 内所有最新内容”。
- 继续应用 scope、session、active、expired、verification 和 content-hash 过滤。
- 使用独立的小预算，默认不得抢占 lexical route 的主体预算。

首版可以复用现有 `SearchRequest.after` 与 `SearchRequest.before`：

- `after` / `before` 继续作为强制过滤条件。
- temporal route 在过滤后的候选集内按规范时间字段倒序排列。
- 主题匹配仍由现有 FTS 或索引谓词完成。
- 不对没有显式时间窗口的普通查询隐式启用纯 recency 排名。

### Policy

建议新增：

| 字段 | 建议默认值 | 含义 |
| --- | --- | --- |
| `temporal_enabled` | `False` | 是否启用时间候选路由 |
| `temporal_route_limit` | `8` | 每条时间 route 的候选预算 |
| `temporal_max_window_days` | `366` | 时间 route 接受的最大窗口 |

`temporal_max_window_days` 应与现有 `MAX_TIME_FILTER_WINDOW` 保持一致，避免出现可过滤但
不可检索的双重语义。

### 融合方式

时间候选必须进入正常 RRF：

```text
lexical + semantic + temporal
  -> RRF
```

禁止在 RRF 之后把时间作为不可解释的加分项，也禁止直接覆盖主线排序。每条时间候选需要增加
独立的 `RouteContribution`，从而解释它由时间信号贡献了多少排名。

### 边界

- `created_at`、事件时间和记忆更新时间不是同一个语义，不能互相替代。
- 没有可信事件时间时，不伪造时间。
- 时间窗口过大时拒绝启用 temporal route，但仍允许普通过滤查询。
- memory 的 `last_verified_at`、`updated_at` 和 `valid_until` 不得混为一个排序字段。
- pagination 必须基于融合后的稳定顺序，不能每页重新按当前时间排序。

### 测试与验收

必须覆盖：

- 窗口内外的候选边界。
- active、expired、verification 和 content-hash 过滤。
- memory 与 evidence 使用各自规范时间字段。
- route 预算耗尽时不挤占 lexical 候选。
- 无显式时间窗口时不启用纯 recency 路径。
- 超大时间窗口被拒绝，普通查询仍可执行。
- 时间 route 关闭时现有结果和 diagnostics 不变。

验收标准：

- 时间候选以 `memory_recent` 或 `evidence_recent` 出现在 route contributions 中。
- 不产生跨 scope 或已失效结果。
- 分页顺序稳定，第二轮查询不会因当前时间变化而重排已有结果。

## 阶段 3：层级与图关系路由

### 目标

现有 neighbor expansion 只在主线命中之后补充邻近内容。层级和关系信息如果只用于后处理，
就无法帮助候选真正进入 RRF。本阶段把 Markdown 层级、显式链接和 element
父子关系提升为独立候选生成信号。

### 新增 Route

建议增加：

| Route | 关系来源 | 主要候选 |
| --- | --- | --- |
| `memory_hierarchy` | Markdown heading parent / child / sibling | 与种子 memory 相邻的章节 |
| `memory_graph` | links、backlinks、topic/wiki/playbook relations | 与种子 memory 有显式关系的记忆 |
| `evidence_hierarchy` | `parent_source_id`、`element_order` | 命中 element 的父级、子级或同级 element |

如果首轮实现发现 `evidence_hierarchy` 与现有 element follow-up 重复，应先保留
`memory_hierarchy` 和 `memory_graph`，不能为了 route 数量强行拆分。

### 派生索引

层级和图关系是可重建派生表示，不是事实来源：

- 新增 relation table 或等价的索引结构。
- 关系记录至少包含 source identity、relation kind、target identity、weight 和 generation。
- Markdown 或 evidence 重建时重新生成关系。
- relation generation 变化后，旧关系不得继续参与检索。
- 删除、失效或 hash 变化的内容必须在候选返回前再次经过现有可见性校验。

首版只做 bounded expansion：

- 从已有 seed hits 出发。
- 默认最大深度为 1。
- 每条 route 使用独立小预算。
- 父子、兄弟和显式链接分别有明确的 relation kind。
- 不做全图遍历，不把图关系当作事实权威。

### 融合方式

关系候选在 RRF 之前生成：

```text
seed lexical / semantic hits
  -> bounded hierarchy and graph expansion
  -> candidate route groups
  -> RRF
  -> optional reranker
```

关系候选不能只在 `_append_neighbors()` 中追加；否则它无法影响前 `k` 条结果，也无法通过
`RouteContribution` 解释关系来源。

### Policy

建议新增：

| 字段 | 建议默认值 | 含义 |
| --- | --- | --- |
| `hierarchy_enabled` | `False` | 是否启用层级候选路由 |
| `graph_enabled` | `False` | 是否启用图关系候选路由 |
| `hierarchy_depth` | `1` | 首版最大层级展开深度 |
| `hierarchy_route_limit` | `8` | 每条层级 route 的候选预算 |
| `graph_route_limit` | `8` | 每条图 route 的候选预算 |
| `relation_seed_limit` | `32` | 跨分页稳定的关系 seed 上限 |

如果路由需要按关系类型进一步限制，应使用显式 allowlist，而不是在 SQL 或排序函数中写死
业务判断。

### 可解释性

每个关系候选至少能说明：

- 由哪条 seed hit 触发
- 使用了哪种 relation kind
- 展开距离
- 所属 route
- 原始关系权重
- 经过哪些生命周期过滤

不得把关系候选伪装成普通 FTS 命中；route contribution 必须保留关系来源。

### 测试与验收

必须覆盖：

- Markdown heading 的父子、兄弟和边界行为。
- links、backlinks 的方向性；`superseded_by` 仅作为 audit relation 验证，
  不参与默认候选生成。
- relation generation 更新后旧关系失效。
- `hierarchy_depth=1` 不产生无界递归。
- element 父子与同级关系不跨 session 或 parent。
- 关系候选和主线候选按 source identity 去重。
- expired、deleted、superseded 和 content-hash 变化的候选不可返回。
- 路由关闭时现有结果不变。

验收标准：

- 关系候选能在 RRF 前独立生成。
- route diagnostics 能区分层级和图关系贡献。
- 不出现跨 scope、跨 session 或越界关系。
- 默认关闭时不新增关系查询，也不改变现有延迟路径。

## 跨阶段实施约束

### 兼容性

- 所有新增 policy 字段必须有默认值。
- 默认配置必须等价于当前六路由行为。
- `SearchRequest` 和 `SearchHit` 的公开字段变更必须向后兼容。
- 新增 route 只能进入 `_ROUTE_NAMES`，不能绕过现有 route budget 校验。

### 安全与正确性

- scope 隔离优先于召回率。
- 生命周期、过期、验证和 content hash 校验优先于重排分数。
- 任何 provider、索引或关系查询失败都不能破坏 lexical 主链路。
- 时间字段和关系字段都必须有明确来源，不能根据字符串猜测。
- 结果中的 citation、read 和 usage 路径保持现有契约。

### 可观测性

每个阶段至少提供：

- route status
- 候选数量
- route latency
- 是否发生降级
- top result 的 route contribution
- 重排是否执行及重排耗时

诊断信息应进入 `SearchResults` 或宿主已有的日志通道，不要求宿主额外解析内部异常。

### 实现与提交顺序

建议分三次独立提交，避免混合不同风险：

1. `feat(retrieval): add optional post-RRF reranker`
2. `feat(retrieval): add bounded temporal candidate routes`
3. `feat(retrieval): add hierarchy and graph candidate routes`

每次提交都必须包含：

- 实现
- 配置校验
- 生命周期和可见性测试
- provider/索引失败测试
- 分页和去重测试
- 文档更新

### 明确不做

- 不实现阶段 4 的检索消融矩阵。
- 不把 vector 或 reranker 作为唯一检索入口。
- 不在普通查询上无条件运行 vector、graph 或 rerank 重型管线。
- 不让 hierarchy 或 graph 成为不可重建的事实源。
- 不在 Mneme 核心中加入特定 Harness 的权限、工具或上下文注入逻辑。
- 不为了增加 route 数量而引入无法解释的重复召回。

## 完成定义

三个阶段分别满足自身测试与验收条件，并且：

- 现有完整测试通过。
- 默认配置保持兼容。
- 所有新增能力可独立关闭。
- 失败路径保留 lexical 主链路。
- 搜索结果能够解释来源、时间和关系贡献。
- README 的七语言结构检查通过。
