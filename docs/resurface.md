# Resurface 实现级技术报告

## 先看人话版

如果你暂时不想看函数名，可以先记住下面这几句话。

Resurface 就像给长对话做的一个“原文证据查找器”。

平台把聊天消息交给它保存。用户提问时，它不自己回答，而是从保存过的消息里找出最可能相关的原话，排好顺序交回去。平台再拿这些原话去回答用户。

它做了三件主要的事：

1. 用 SQLite 保存每条消息，保留说话人、时间、会话和原文；
2. 同时用“关键词找人话”和“向量找意思相近的话”两条路召回；
3. 把两条路的名次合并，再取前几个结果，最后把相邻消息也作为候选一起返回。

这里几个词可以这样理解：

- “关键词检索”：像在文章里搜 `FileNotFoundError`、文件名、函数名；
- “向量检索”：把文字变成数字，找意思接近的表达；
- “RRF”：不比较两条路各自打出的原始分数，只看各自排第几名，再按名次加分；
- “dense”：本文里指向量检索；
- “邻居”：命中的一句话前后相邻的对话；
- “generation”：数据库里的变更计数，用来判断内存里的索引是不是过期了。

它最重要的工程点不是“用了向量”，而是：

- 写数据库是同步、事务化的；
- 重复写入同一个批次不会重复保存；
- 每个用户的数据在数据库查询层就被隔离；
- 向量服务挂了，关键词路线仍然可以返回结果；
- 进程内的向量索引有过期判断、使用租约和内存上限；
- 部署后会回读实际运行配置，而不是只相信环境变量。

它的边界也要先讲清楚：

- 它不生成答案；
- 它没有公开的修改和删除接口；
- 它不是会自动整理笔记的完整记忆系统；
- 它主要服务于“长对话中找回原文证据”这件事。

下面是从源码逐步还原的实现细节。

## 0. 文档定位与审阅范围

这不是按功能点排列的“特色介绍”，而是对 Resurface 当前源码的实现重建。

审阅对象：

- 路径：`H:\Desktop\LLM learning\AgentLearn\Resurface`
- 提交：`2e56bdbc9908b3798b08fde87f03a17ef9e4bc7a`
- 参赛标签：`submission-1`
- 标签提交：`89fcdbb85f7cb28df5a8a956f70c617a0797e1bb`

重点阅读的源码：

- `core/models.py`
- `core/config.py`
- `core/db.py`
- `core/store.py`
- `core/engine.py`
- `core/recall.py`
- `core/rerank.py`
- `core/dense_index.py`
- `core/vector_cache.py`
- `core/vector_store.py`
- `core/vector_helper.py`
- `core/embedder.py`
- `core/write_settings.py`
- `app/main.py`
- `app/models.py`
- `app/config.py`
- `app/auth.py`
- `app/embedder.py`
- `scripts/tree_digest.py`
- `scripts/deploy_check.py`
- `scripts/verify_deploy.py`
- `scripts/wipe.py`
- `scripts/backfill_vectors.py`
- `Dockerfile`
- `eval/ruler/` 的 corpus、target、dense、split、gate_check 等关键路径
- `core/tests/` 和根目录 `tests/` 中与上述路径直接相关的契约测试

本次没有修改 Resurface 仓库。验证状态单独放在文末，不把没有运行的内容伪装成运行结果。

## 1. 系统实际是什么

从代码看，Resurface 是一个 **SQLite 持久化的证据检索服务**，不是完整的 agent memory runtime。

它负责：

```text
写入结构化 turn
  -> 保留原文
  -> 建 FTS5 索引
  -> 可选地保存 embedding
  -> 关键词和 dense 两路召回
  -> RRF 融合
  -> 可选向量 rerank
  -> 取 top_k
  -> 返回原文和邻居
```

它不负责：

- 调用回答模型；
- 维护长期 note 的生命周期；
- 处理用户事实冲突；
- 进行多轮 agentic query planning；
- 生成摘要或 wiki；
- 提供 `/update`、`/delete` 或用户可编辑记忆接口。

HTTP 层只有：

- `POST /add`
- `POST /search`
- `GET /health`

## 2. 分层与启动链

### 2.1 `core/` 和 `app/` 的边界

`core/` 的公共入口是 `core/__init__.py`：

```python
CoreConfig
Core
Record
SearchHit
build()
```

`core` 不认识平台字段，不读取环境变量，也不 import `app`。这不仅写在注释里，还有测试
`tests/test_core_is_clean.py` 检查：

- 不 import `app.*`；
- 不出现 `os.environ` 或 `getenv()`；
- 不出现比赛专用配置和模型名。

`app/` 负责：

- 读取环境变量；
- 校验 AML HTTP 输入；
- 把 `user_id`、`session_id`、`request_id` 映射到 core 的 `space_id`、`batch_id`；
- 构建 embedding provider；
- 渲染返回文本；
- 把 core 异常映射成 HTTP 状态。

### 2.2 模块导入时发生的事

`app/main.py` 末尾有：

```python
app = make_app(load())
```

因此生产入口导入 `app.main` 时就会读取环境并构造应用。`make_app()` 里还会创建 FastAPI、
认证依赖、异常处理器和路由。

真正打开数据库和构造 core 发生在 lifespan：

```text
uvicorn app.main:app
  -> app.main 模块导入
  -> load() 读取 Settings
  -> make_app(settings)
  -> 首次请求/TestClient 进入 lifespan
  -> Database(...)
  -> Core.build(CoreConfig(...))
```

### 2.3 `Core.build()` 的构造顺序

`core/engine.py::Core.build()` 依次执行：

1. 取得注入的 `Database`，或按 `db_path` 新建；
2. `db.create_schema()`；
3. 创建 `Store`；
4. 调 `write_settings.check_or_record()`；
5. 若配置了 embedder 或 vector cache，创建 `VectorCache`；
6. 遍历 `config.paths`：
   - `keyword` -> `KeywordRecall`
   - `dense` -> 创建 `DenseIndex` 和 `DenseRecall`
7. 返回 `Core`。

如果配置了 `dense` 但没有 embedder/vector cache，构造直接失败。

## 3. SQLite schema

### 3.1 表注册表

`core/db.py::TABLES` 是核心数据库的表清单：

| 表 | 主键/作用 |
|---|---|
| `core_records` | `(space_id, record_id)`，结构化 turn 原文 |
| `core_fts` | FTS5 索引，列含 `space_id`、`record_id`、`session_id`、`speaker`、`body` |
| `core_vectors` | `(model, content_hash)`，保存维度、向量 BLOB |
| `core_batches` | `(space_id, batch_id)`，批次幂等 |
| `core_sessions` | `(space_id, session_id)`，原子发 `turn_index` |
| `core_spaces` | `space_id -> snapshot_id/updated_at` |
| `core_write_settings` | tokenizer、write format、stem 的记录 |
| `core_pending_vectors` | 记录哪些 record 没有向量及失败原因 |
| `core_generations` | 自增变更计数 |

`core_records` 的字段：

```text
space_id
record_id
session_id
turn_index
speaker
direction
line
ts
created_at
text
sec_flag
valid
state
meta
batch_id
```

几个重要的实现事实：

- `text` 是原文，不拼日期，不加角色前缀；这些只在 `app.main._render()` 里做。
- `created_at` 是入库时间；`ts` 是事件时间，可以为空。
- `valid` 是内部软删除/有效性标记。产品 API 没有公开修改它的入口。
- `state` 和 `meta` 是扩展列；核心不解释业务语义。
- `core_fts` 只存切词后的 body，不存完整原文。
- `core_vectors` 按内容 hash 缓存，不按 record_id 缓存；同一文本跨 space 可共用向量。

### 3.2 数据库索引

`_INDEX_DDL` 为：

- `(space_id, session_id, turn_index)`：邻居查询和会话内顺序；
- `(space_id, ts)`：时间排序；
- `(space_id, valid, session_id, turn_index)`：过滤有效行和找邻居。

### 3.3 SQLite 模式

`Database.create_schema()` 设置：

```text
PRAGMA journal_mode=WAL
PRAGMA synchronous=NORMAL
```

`connect()` 设置：

```text
PRAGMA busy_timeout=<node 配置，默认 5000ms>
```

这不是跨进程文件锁实现。`Database` 的写锁是 Python `threading.Lock`，用来保证**单个服务进程内**
的写者串行；WAL 让读取可以与这个写者并行。

Dockerfile 最后使用：

```text
uvicorn ... --workers 1
```

因此当前实现的并发假设是“单进程、多线程、一个写者”。不能把它描述成多进程共享写锁。

## 4. `/add` 的真实数据流

### 4.1 Pydantic 层

`app/models.py::AddRequest` 要求：

- `request_id: str`
- `messages: List[Any]`
- `user_id: str`
- `session_id: str`

Pydantic 会让缺失的必填字段返回 422；但 `messages` 内部元素故意使用 `Any`，因为
2026-10-29 之后的实现选择在应用层逐条容错，而不是用严格的 message schema 拒绝整批。

### 4.2 `app/main.py::normalize_message()`

每条 message 的处理顺序：

1. 不是 dict -> 跳过；
2. 取 `content`；
3. `_content_text()`：
   - 非空字符串直接使用；
   - 数字转十进制文本；
   - 字符串列表或带 `text` 字段的 dict 列表，用空格拼接；
   - bool、None、空串、纯空白 -> 没有文本；
4. `role` 不是字符串 -> `"user"`；
5. `timestamp` 经过 `_timestamp_ms()` 和 `_event_time()`。

### 4.3 时间处理

`_timestamp_ms()` 接受：

- int；
- 数字字符串；
- 小数（截断为 int）；
- 负值（表示 1970 前），只要后续能表示。

它会拒绝或当作没有时间的内容包括：

- bool；
- NaN、Inf；
- 超过 2100-01-01 的值；
- 不可解析字符串。

`_event_time()` 先调 `datetime.fromtimestamp(..., UTC)`，失败后用 epoch + timedelta，
再失败则该 message 没有事件时间。这条路径的目的不是重建历史时区，而是保证坏时间不变成 500。

### 4.4 批次键和 record ID

如果 `request_id` 非空：

```text
batch_key = request_id
```

如果 `request_id` 为空：

```text
batch_key = "anon-" + sha256(
  user_id,
  session_id,
  [(original_index, role, event_time, text), ...]
)[:24]
```

然后：

```text
session_key = session_id if session_id else batch_key
record_id = batch_key + "#" + original_message_index
```

跳过无文本 message 时，**不会重排下标**。例如输入的 `#1` 被跳过，后面的消息仍然是 `#2`。
这使同一批次重发时记录 ID 稳定。

### 4.5 `Core.write()` 与 Store 事务

`Store.write()`：

1. 将 records 转为 list；
2. `_in_event_order()` 排序：
   - 有 `ts` 的记录按 `ts` 字符串排序；
   - 没有 `ts` 的记录排在后面，保留原顺序；
3. 如果有 `batch_id`，先 `INSERT OR IGNORE` 到 `core_batches`；
4. 插入失败说明同批次已存在，返回 `{"written": 0, "replay": True}`；
5. 逐条 `_insert()`；
6. 只有 `written > 0` 才 bump `space:<space_id>` generation；
7. 提交。

`_insert()` 的关键行为：

- 没有 `turn_index` 时，从 `core_sessions` 以同一事务发号；
- 显式 `turn_index` 会把 session 游标至少推进到 `turn + 1`；
- `core_records` 使用 `INSERT OR IGNORE`，同一个 `(space_id, record_id)` 只有第一条生效；
- 写入成功后，计算 FTS body；
- FTS body 是 token 串，不是原文；
- 如果记录没有事件时间，默认 tokenizer 不会注入日期词。

### 4.6 快照替换

`replace_snapshot()` 和普通增量写入是两条路径：

1. 先在内存里检查重复 `record_id`；
2. 删除该 space 的 `core_fts`、`core_records`、`core_sessions`、`core_pending_vectors`；
3. 重新插入全部记录；
4. 写 `core_spaces`；
5. bump space generation；
6. 同一事务提交。

它没有清空：

- `core_batches`；
- `core_vectors`；
- `core_generations`（只递增，不清零）。

因此快照替换后的旧 batch id 记录仍然存在；重新用同 batch id 写入可能被判定为 replay。
向量按内容 hash 复用，旧文本的向量可以在新快照中继续使用。这是当前实现行为，不应当
假设快照会重置所有持久状态。

## 5. 写入时向量：`Core.write()` 的第二阶段

这是理解 Resurface 写入延迟和失败语义的关键。

`Store.write()` 先完成原文和 FTS 的数据库事务。之后 `Core.write()` 才：

1. 找出 dense eligible 的记录；
2. 按 content hash 去重；
3. 调 `VectorCache.get_or_compute()`；
4. provider 成功则清 pending 行；
5. provider 失败则进入 pending reconciliation。

它不是数据库事务的一部分。结果是：

```text
SQLite 写入成功
  -> embedding provider 失败
  -> HTTP /add 仍可成功
  -> 关键词可立即搜索
  -> dense 暂时缺向量
  -> pending 表记录原因和尝试次数
```

失败边界：

| 失败 | 行为 |
|---|---|
| embedding provider 超时/坏回包 | fail-open，记录 pending |
| vector cache 闸满 | fail-open，记录 pending |
| pending 表写入失败 | 异常向上传播，不能伪装成功 |
| SQLite record/FTS 写入失败 | 向上传播 |
| SQLite vector 持久化失败 | 向上传播 |

`Core.write_in_tx()` 只调用 `Store.write(..., conn=...)`，**不计算写入时向量**。它是给
调用方自己控制事务的内部入口，目前没有看到 shell 在 `/add` 中使用它。

## 6. 关键词召回

### 6.1 tokenizer

默认 tokenizer 在 `core/store.py::default_tokens()`：

- 使用 `re.compile(r"\w+", re.UNICODE)`；
- 全部转小写；
- 去掉长度 <= 1 的 token；
- 去掉英文 function-word stopword；
- 去重；
- 最多保留 128 个 query term。

这不是语言感知的中文分词。没有 tokenizer 插头时，一段连续中文通常是一个 Unicode token；
子串查询可能依赖 FTS tokenizer 行为和具体文本，不能保证像中文词级检索一样工作。

自定义 tokenizer 的接口是：

```text
tokenizer(text) -> list[str]
```

索引和查询必须使用同一 tokenizer。`core_write_settings` 会记录 tokenizer key，
key 不同则拒绝启动旧数据库。

### 6.2 query 生成

`fts_query()` 将 query 变成 FTS5 的 OR 查询：

```text
"term1" OR "term2" OR ...
```

如果没有有效 token，返回 `""`。它不是 AND 查询；所有 term 之间是 OR，由 BM25 的 IDF
权重和词频共同决定排序。

query 的 term 上限是 128，避免一个长 issue 或 PR 描述生成过宽的查询。

### 6.3 日期词进入索引

当使用默认 tokenizer 且有 `ts` 时，`_ts_index_words()` 会额外加入：

```text
2023-05-08
8 may 2023
may 2023
```

这不是修改原文，只是让日期和英文月份能命中。月份词特意不从 stopword 中删除。

如果使用自定义 tokenizer，当前 `_index_body()` 不会走 `_ts_index_words()` 分支，
这是一个实际的区别。

### 6.4 BM25 映射

SQLite FTS5 的 `bm25()` 越负越好。`keyword_search()` 将：

```text
score = -bm25 / (1.0 - bm25)
```

映射到“越大越好”的分数，然后按分数降序返回。

关键词检索最终条件同时要求：

```text
core_fts MATCH ?
core_fts.space_id = ?
core_records.space_id = core_fts.space_id
core_records.valid = 1
```

这保证 space 隔离和有效性过滤发生在回表阶段。

## 7. 向量持久化、缓存和 single-flight

### 7.1 内容 hash 和模型键

`core/vector_helper.py` 只做两件事：

- `content_hash(text)`：UTF-8 文本的 SHA-256；
- `model_key(model_name)`：目前直接返回模型名。

模型名必须带维度，例如 `text-embedding-v4:1024`，避免不同维度向量混在同一
`core_vectors` 查询中。

### 7.2 VectorStore

`core/vector_store.py`：

- `get_vectors(model, hashes, conn=None)` 批量读取；
- `put_vectors(model, dim, rows)`；
- 写操作走 `Database.writing()` 的同一写锁；
- 新向量写入和 `vectors:<model>` generation bump 在同一事务；
- `INSERT OR IGNORE` 实现内容去重。

`core_vectors` 的主键是 `(model, content_hash)`，没有 record_id。这样做的好处是相同文本
只存一份；代价是删除某个记录不会自动删除其内容向量，向量是近似不可变缓存。

### 7.3 VectorCache

`VectorCache.get_or_compute()` 的流程：

1. 对输入文本计算 hash；
2. 按 hash 去重；
3. 查 `VectorStore`；
4. 未命中时在 `_inflight` 中认领；
5. 同一 hash 只允许一个 owner 调 provider；
6. 其他调用者等待 owner 的 `threading.Event`；
7. owner 计算后按 batch 调 embedder；
8. 写回 `VectorStore`；
9. 清理 flight 并唤醒等待者。

它有两个额外的正确性处理：

- owner 认领后会重新读一次 cache，处理它读 cache 和认领之间另一个 owner 已完成的竞态；
- provider 异常保存在 owner 的 `_Flight` 上，等待者读取同一个错误对象，不会把错误丢掉。

deadline 模式用于搜索：

- 等闸、等 flight、batch 之间、provider 调用前的剩余时间都受同一个 deadline 限制；
- query 向量可以 `wait_for_gate=True`；
- backfill 默认不等闸，闸满就跳过 dense 补算。

## 8. Embedding provider

### 8.1 core 的通用 HTTP embedder

`core/embedder.py::HttpEmbedder` 是通用 OpenAI-compatible `/embeddings` 客户端：

- `model_name = "<model>:<dim>"`；
- 请求 `dimensions` 和 `encoding_format=float`；
- 对返回的条数、index 范围、重复 index、维度、非数值、全零/NaN/Inf 做检查；
- 向量在返回前 L2 normalize；
- `timeout_s` 可以覆盖单次调用超时；
- provider 不可用时抛 `EmbedUnavailable`，而不是抛一个会让 HTTP 500 的普通异常。

### 8.2 app 的 provider

`app/embedder.py` 有两个实现：

- `LocalEmbedder`：bge-small ONNX，CLS pooling，CPU，结果 L2 normalize；
- `DashScopeEmbedder`：DashScope `text-embedding-v4` 的 OpenAI-compatible HTTP 调用。

app 层会在输入过长时按字符近似截断：

```text
约 4 个 ASCII 字符 = 1 token
约 1 个非 ASCII 字符 = 1 token
```

这是保守的估算，不是服务端 tokenizer。

DashScope 的 API key 只由 `app/config.py` 读取；`/health` 不返回 key、base URL 或
provider 地址。

## 9. 内存 dense 索引

`core/dense_index.py` 解决的问题是：一次 dense 搜索不应每次重新读取整个 space、
重新做 hash、重新从 SQLite 取全部向量。

### 9.1 内存状态

核心对象是 `DenseIndex`：

- `_spaces: OrderedDict[space_id -> SpaceIndex]`
- `_pool: content_hash -> [vector, reference_count]`
- `_pool_bytes`
- `_index_bytes`
- `_leased`
- `_retired`
- `_flights`
- `_gate`（heavy work semaphore）

`SpaceIndex` 保存：

```text
space_id
generations = (epoch, space, vectors)
ids
hashes
vecs
missing = [(record_id, content_hash, text)]
readers
retired
```

### 9.2 三个 generation

每次索引读取先读：

```text
epoch
space:<space_id>
vectors:<model>
```

语义：

- `epoch` 改变（例如 wipe）：丢弃所有内存索引和 pool；
- `space:<id>` 改变：该 space 的记录发生变化，重建该 space；
- `vectors:<model>` 改变：已有索引可能只缺新向量，可以只刷新缺失向量，不必读取全部记录。

generation 和数据变更在同一个 SQLite 事务中递增。

### 9.3 build 快照

`_build(space_id)` 用一个 `BEGIN` 读事务：

1. 读三个 generation；
2. 读该 space 的有效记录；
3. 计算文本 hash；
4. 从共享 pool 复用已知向量；
5. 从 `core_vectors` 读取缺失 hash；
6. 提交读快照。

读完后，如果构建期间 generation 改变，该索引可以用于当前搜索，但不会被保存为 kept index。

### 9.4 refresh

如果 space 没变，只有 vectors generation 变了，`_refresh_missing()` 只查询
`base.missing` 中的 hash。

刷新前会重新读 generation。如果发现 space 或 epoch 改变，它退化为完整 build，
避免把旧记录复制到新 generation 的索引里。

### 9.5 lease 和淘汰

`get()` 返回一个被 lease 的 `SpaceIndex`：

- 查询结束必须 `done(idx)`；
- 有 active reader 的索引不能释放；
- 索引被替换时先 retire，等最后一个 reader 结束再释放；
- `_fit_budget()` 只淘汰无人读取的 LRU space；
- 共享 pool 上的引用计数归零后才释放向量；
- 预算统计包括 pool 向量 bytes、SpaceIndex 的列表、id/hash 字符串和 missing 文本。

因此 budget 是一个计数预算，不保证在“所有 kept 索引都在读取”的瞬间严格低于上限；
实现会在 reader 结束后重新收敛。

### 9.6 heavy gate

构建、刷新和相似度计算都在 `_heavy()` 下执行：

- `heavy_concurrency` 是并发槽位，0 会解析为当前进程可用 CPU；
- 等不到槽位抛 `SearchBusy`；
- 等待另一个 flight 也受 `heavy_wait_s` 限制；
- `SearchBusy` 在 core search 中不被当作普通 StoreBusy 静默跳过，而是让服务返回 503。

dense 相似度不是 ANN。`scores()` 对每个向量做分批 dot product，CHUNK=2048。
索引是完整向量列表的内存副本，不是 HNSW/FAISS 图索引。

## 10. 两路召回与排序

`Core.search()` 的具体顺序：

1. `top_k`、邻居数和 `over = max(top_k * 5, 50)`；
2. 对每个 enabled recall path 取候选；
3. keyword 与 dense 各自返回 `[(record_id, score)]`；
4. 将每条路径的结果加入 `paths`；
5. 用 `merge_rrf(paths, k=60)` 融合；
6. 可选 `rerank()` 对融合后的前 `rerank_n` 做向量余弦重排；
7. `rank()` 按最终分数排序并截断到 `top_k`；
8. `enrich()` 批量取原文、邻居和 per-path score；
9. 默认按 session 分组，组内按 `(ts, turn_index)` 排序。

### 10.1 RRF

`merge_rrf()` 对每个路径的名次计算：

```text
score += 1 / (60 + rank)
```

它忽略每一路原始 score 的数值尺度，只看名次。单路径时排序保持输入顺序。

最终 `SearchHit.score` 是融合后的 RRF 分数；各路径原始分数保存在
`path_scores`，但不会替代最终 score。

### 10.2 dense 失败语义

`DenseRecall.candidates()` 中：

- query 向量拿不到：记 warning，返回空 dense 候选；
- backfill 超时：保留已有候选，跳过剩余 missing；
- 索引构建拿不到 heavy slot：抛 `SearchBusy`；
- 普通 SQLite/vector cache 忙：可能抛 `StoreBusy`。

`Core.search()` 中：

- `SearchBusy` -> 继续抛出，HTTP `/search` 最终 503；
- 其他 `EmbedUnavailable` / `StoreBusy` -> 跳过该 dense path，keyword 继续。

这就是“dense 依赖不可用不应拖垮关键词结果”，但“heavy 资源耗尽应是可重试 503”的实现。

## 11. `SearchHit` 与邻居

`core/models.py::SearchHit` 保存：

- `record_id`
- `space_id`
- `session_id`
- `text`
- 融合分数
- turn、speaker、direction、line、ts、created_at
- `path_scores`
- `neighbors_before`
- `neighbors_after`

`Core.enrich()`：

- 一次连接批量取所有主命中记录；
- 对每个主命中查询当前有效邻居；
- `neighbors()` 按 `turn_index` 在同一 `(space_id, session_id)` 内取前后记录；
- 无效记录直接排除，不会跳过它继续寻找更远的“有效邻居”；
- 没有 `turn_index` 时返回空邻居。

## 12. `/search` 的渲染和邻居候选

`app/main.py` 的 `search()`：

1. 空 query 或 `top_k < 1` 直接返回 HTTP 200 空结果；
2. 调 `Core.search()`；
3. 为每个主命中生成：

```json
{
  "id": "record_id",
  "content": "[YYYY-MM-DD HH:MM] speaker: text",
  "score": 0.123,
  "created_at": "..."
}
```

4. 主命中先全部加入；
5. 如果 `NEIGHBOUR_CANDIDATES` 开启，邻居再逐条作为独立候选加入；
6. 邻居 ID 是：

```text
<主命中 record_id>#nb<邻居 record_id>
```

7. 邻居的 `score=0.0`；
8. 主命中和邻居都按 underlying `record_id` 去重；
9. 总输出不超过 `top_k`。

关键实现事实：邻居不是折进主命中的 `content`，而是独立数据项。这和部分旧测试文件名中的
历史措辞不同，当前 `tests/test_core_contract_bridge.py` 已经明确检查 `content` 只有一行。

`_render()` 的规则：

```text
有 ts:   [YYYY-MM-DD HH:MM] speaker: text
无 ts:   [speaker] text
```

没有事件时间时不会伪造日期。`created_at` 则可能是入库时间。

`SearchRequest.options` 被模型接受，但当前 `/search` 不读取它；它不参与检索分数。

## 13. `/health`

`/health` 不需要认证。

当 lifespan 已经建立 core 时，它会按启用路径探测表：

基础：

- `core_records`
- `core_fts`

dense 路径额外：

- `core_vectors`
- `core_generations`

每次只执行 `SELECT 1 ... LIMIT 1`，成本固定，不做全库计数。缺表或数据库错误会向上
返回 500，不会把“无法检查”假装成 `ok`。

返回配置来自运行中的 `Core.config`，包括：

- recall paths；
- embed provider；
- rerank / stemming；
- neighbour candidates；
- dense index 的 heavy concurrency、wait、query deadline、cache MiB；
- NumPy 线程环境变量；
- build digest。

`/health` 不返回：

- API key；
- DashScope key；
- embedding URL；
- 缺失向量数量（该数量需要全量读取，交给 `scripts/count_missing_vectors.py`）。

## 14. 输入容错与 HTTP 错误

`/add` 的边界是“合约要求的字段必须存在，合约允许的内容尽量可处理”：

- `request_id`、`user_id`、`session_id`、`messages` 缺失 -> 422；
- message 不是对象 -> 跳过；
- content 没有可用文本 -> 跳过该条；
- role 缺失或非字符串 -> user；
- 时间不可解析 -> 没有事件时间；
- 空 `request_id` -> 由内容生成匿名 batch key；
- 空 `session_id` -> 使用 batch key 当会话，避免不同匿名批次互相成为邻居；
- 未知字段 -> 忽略；
- 空 message 列表 -> 200，写入 0 条，但仍处理 batch key。

422 日志只记录 `loc`、`type`、`msg`，不记录 pydantic 的 `input`，所以请求正文不会进入日志。

`/add` 和 `/search` 的核心忙异常映射为 HTTP 503，其他真实错误不吞成 200。

鉴权支持：

```text
Authorization: Bearer <key>
Authorization: Token <key>
X-Api-Key: <key>
```

`/health` 不需要 key。

## 15. 写入格式保护

`core/write_settings.py` 记录的设置：

- `tokenizer`；
- `write_format`；
- `stem`。

规则：

- 空数据库：记录当前设置；
- 有数据且设置一致：允许启动；
- 有数据但设置不一致：启动失败；
- 有数据但没有设置记录：启动失败；
- wipe 不清除设置记录；
- 空库再次启动时，如果设置变化会替换记录。

`rebuilt_fts_index()` 是显式升级路径：清空并重建 `core_fts`，再从 `core_records`
重新写入当前 tokenizer 的索引，最后更新设置记录。

这解决的是“旧 FTS 仍能响应，但使用旧词项，导致静默漏召回”的问题。

## 16. Wipe、回填和缺失向量

### 16.1 Wipe

`Database.wipe()`：

- 只清 `TABLES` 中标记为 evaluation data 的表；
- 不清 `core_write_settings`；
- 不清 `core_generations`；
- 对旧服务遗留表可以通过 `extra_tables` 清理；
- 不删除 SQLite 的 `-wal` / `-shm` 文件；
- 尝试 `wal_checkpoint(TRUNCATE)`；
- 结果可能是 `truncated`、`partial`、`not_wal` 或 `unavailable`。

### 16.2 missing vectors

`find_missing_vectors()` 的判断是事实差集：

```text
valid=1
line 不在 exclude_lines
文本 hash 在 core_vectors 中没有当前 model 的行
```

`core_pending_vectors` 只解释失败原因，不参与“是否缺失”的最终判断。

`scripts/count_missing_vectors.py` 用只读 SQLite URI，最后输出 JSON；
`scripts/backfill_vectors.py` 按 space 和 batch 补算，并对 provider 失败做 per-record
reconciliation。

## 17. Docker、build digest 与部署检查

### 17.1 Dockerfile

镜像：

```text
python:3.11-slim
WORKDIR /srv
COPY app ./app
COPY core ./core
COPY scripts ./scripts
COPY Dockerfile ./Dockerfile
RUN python scripts/tree_digest.py > BUILD_DIGEST
```

提交配置：

```text
DB_PATH=/data/memory.db
PORT=8080
RECALL_PATHS=keyword,dense
EMBED_PROVIDER=dashscope
RERANK_ENABLED=0
STEM_ENGLISH=0
NEIGHBOUR_CANDIDATES=1
EMBED_MAX_CONCURRENCY=64
REQUIRE_REAL_API_KEY=1
```

`API_KEY` 和 `DASHSCOPE_API_KEY` 不在镜像里，必须由宿主环境提供。

### 17.2 build digest

`scripts/tree_digest.py`：

- 覆盖 `Dockerfile`、`requirements.txt`、`app/`、`core/`、`scripts/`；
- 跳过 `__pycache__` 和 `.pyc`/`.pyo`；
- 普通文本把 CRLF 归一成 LF；
- 每个文件 hash 后再整体 hash；
- 输出 12 位十六进制。

有一个实现细节需要准确陈述：代码注释说测试不覆盖，但 `INCLUDE` 包含整个 `core/`，
而 `core/tests/` 位于其中，所以按当前代码，`core/tests` 会被纳入指纹；根目录
`tests/` 不在 INCLUDE 中。

### 17.3 `/health` 回读与 dense 探针

`scripts/deploy_check.py` 做两件事：

1. 检查运行中的 `/health` 配置确实包含 dense、DashScope、无 rerank、无 stemming，
   并验证 build digest；
2. 写入一条“关键词不容易召回，但 dense 可以召回”的测试记忆，要求第一条结果命中
   `greyhound`。

`scripts/verify_deploy.py` 则：

- 从发布 tag 临时 clone；
- 在 clone 里运行自己的 `tree_digest.py`；
- GET 线上 `/health`；
- 比对 build digest；
- 输出 `MATCH`、`MISMATCH` 或 `FAIL <reason>`。

## 18. 评测实现

### 18.1 corpus 和写块

`eval/ruler/corpus.py`：

- 固定问题数 1382；
- 固定 conversation/questions 文件 SHA-256；
- 从 LoCoMo session 时间格式解析 epoch ms；
- 每个 conversation 按 session 切 block；
- block 最多 20 条消息或 2000 个单词；
- 一个 block 不跨 session；
- request_id 包含 conversation/session/chunk 信息。

这是本地 ruler 自己定义的写入近似，不是平台公开的真实切块。

### 18.2 target

`ServiceTarget` 通过 FastAPI TestClient 调用真实的 `/add` 和 `/search`。
`CoreTarget` 是复现旧 ruler 的历史路径，不是部署路径。

ServiceTarget 的 `search()` 只接受 HTTP 200，否则抛 RuntimeError。

### 18.3 partition 和 claim

`split.py` 固定：

- locked：`conv-26, conv-41, conv-42, conv-47, conv-50`，734 问题；
- tune：`conv-30, conv-43, conv-44, conv-48, conv-49`，648 问题。

它拒绝 conversation 或 question count 不匹配的切分。

locked claim 的实现使用：

- `os.open(..., O_EXCL)` 创建 `used.<version>`；
- `claim.json` 先用临时文件再 hard-link；
- 同一 plan 可以 resume；
- 另一个模型顺序、gate、首版本顺序或版本集合会拒绝；
- 中途失败也留下 claim，算作已看 locked。

这不是只写在文档里的约定，而是代码路径。

### 18.4 dense gate

`gate_check.py` 会在 tuning conversation 上做：

1. serial dense baseline；
2. serial keyword baseline；
3. concurrent dense。

通过条件包括：

- `/health` 的 running config 确实是 dense；
- 每个问题都真的调用了 dense 且得到非空结果；
- query embedding 数量等于 distinct query 文本数；
- 没有 503；
- concurrent 结果与 serial dense baseline 按 id 和顺序完全一致；
- dense 与 keyword baseline 至少有一个问题不同，防止 dense 是假的。

这说明它不只检查“开关打开”，还检查“实际使用了语义路径且并发结果不漂移”。

## 19. 测试体现出的契约

从测试文件可以确认以下核心约束不是事后推断：

### 存储

- 文本原样存取；
- speaker、ts、session 不猜；
- space 隔离；
- 同 batch 重放只写一次；
- 失败写入回滚；
- 两个 space 可以使用同一 record_id 和 batch_id；
- 并发写入不会发重复 turn_index；
- snapshot 替换会移除旧行；
- 显式 turn_index 会推进 session 游标。

### 关键词

- 自文本检索应排第一；
- BM25 更匹配应得到更高映射分数；
- stopword 被删除；
- term 去重；
- 月份和日期词可被索引；
- stemming 配置变化会使旧库拒绝启动；
- rebuild index 保持一 record 一 FTS row。

### dense 和向量

- 写时计算向量；
- provider 失败不阻止记录写入；
- replay 不重复 embed；
- search 不会全量补算所有 missing；
- 同一 content hash 只算一次；
- 并发 cold space 只 build 一次；
- generation 改变时旧 build 不保留；
- lease 中的索引不会被淘汰；
- budget 淘汰后共享 pool 引用正确释放；
- wipe 会增加 epoch 和所有 generation；
- query 向量和 backfill 各有独立 deadline。

### HTTP

- `/health` 公共；
- `/add` 和 `/search` 需要 key；
- 空 query/top_k < 1 返回空 200；
- `ServiceTarget` 走真实 HTTP 契约；
- 主命中的 `content` 不被邻居拼接；
- 邻居候选独立生成且总长度不超过 top_k；
- busy core -> 503，真实异常 -> 500；
- build digest 不是 12 位小写 hex 时返回 null 且不 echo 垃圾内容。

## 20. 结合源码可以得到的设计结论

### 20.1 这不是“向量数据库”

`core_vectors` 只是 SQLite 表，真正的搜索是进程内 `DenseIndex` 做全量 dot product。
没有 ANN、HNSW、IVF、量化或外部向量数据库。

### 20.2 这不是完整长期记忆

HTTP 合约没有更新和删除。系统不会抽取事实、合并冲突、形成用户画像，也不会把命中结果
提升成长期 note。`valid` 和 `state` 是核心内部字段，不是产品 API 的记忆生命周期。

### 20.3 真正的实现重点是失效边界

Resurface 花了大量代码处理：

- write lock 有界等待；
- provider 失败只降级 dense；
- 写时向量失败只记 pending；
- dense query 和 backfill deadline；
- in-memory index generation、lease、byte budget；
- single-flight；
- WAL 读并发；
- build digest 和 running config 回读；
- locked-set claim ledger。

这些是检索服务在真实部署中容易失效的地方。

## 21. 源码中值得记录的风险和边界

以下不是官方榜单结论，而是阅读当前实现可以直接推出的边界：

1. **单进程写假设。** `Database` 的写锁是 `threading.Lock`，Docker 也固定
   `--workers 1`。多 worker 不是这套实现的已证明运行模式。
2. **dense 是 O(N) 全量扫描。** 大 space 的搜索成本随向量数量线性增长；当前没有 ANN。
3. **写入可能会等待 embedding。** `/add` 先提交 SQLite，再同步调用向量计算；provider
   失败虽 fail-open，但成功路径仍会增加请求延迟。
4. **没有公开 update/delete。** 不能把 Resurface 说成能持续修正事实的记忆系统。
5. **快照替换不重置 batches 和 vectors。** 旧 batch key 仍可能让新写入被判 replay；
   旧内容向量可因 hash 相同继续复用。
6. **`write_in_tx()` 不计算向量。** 设计上给调用方控制事务，但当前不是 `/add` 路径。
7. **自定义 tokenizer 绕过日期索引和英文 stemming 分支。** 使用插头时必须自行保证
   索引和查询一致。
8. **默认 tokenizer 对中文不是词级分词。** CJK 语义检索主要依赖 dense；关键词路径
   不能等同于语言感知检索。
9. **`core.enrich()` 重新读取行时没有再次检查 valid。** 在召回和回表之间发生内部
   有效性变更时，存在短窗口一致性风险；当前 HTTP 层没有公开 update/delete，影响面有限。
10. **digest 注释和实际 INCLUDE 不完全一致。** 根 `tests/` 不纳入，但 `core/tests/`
    位于纳入的 `core/` 目录下。
11. **邻居的 score 固定为 0.0。** 邻居是独立候选，不携带独立相关性评分。
12. **top_k 是最终候选总数。** 主命中先占名额，邻居只能填剩余名额；不是
    `top_k` 主命中再加邻居。

## 22. 验证状态和限制

本次实现审计验证：

```text
python -c "import core"
# core import ok
python -c "import numpy; print(numpy.__version__)"
# 2.4.6
python -c "import fastapi"
# ModuleNotFoundError: No module named 'fastapi'
```

因此：

- `core` 能在当前环境独立导入；
- NumPy 可用；
- `app.main` 和依赖 FastAPI TestClient 的完整 Resurface 测试无法在当前环境运行；
- 没有把应用测试结果声称为已验证；
- 没有修改 Resurface 工作区；
- 没有上传 GitHub，也没有运行 CI。

## 23. 总体判断

按实现本身评价，Resurface 是一个边界清晰、可靠性处理密集的检索服务：

```text
结构化 turn 存储
  + SQLite FTS5/BM25
  + 可选 OpenAI-compatible / DashScope embedding
  + 内容 hash 向量缓存
  + SQLite generation
  + 进程内全量 dense 索引
  + RRF
  + 可选 rerank
  + 独立邻居候选
  + 可观测的运行配置和 build fingerprint
```

它的核心优势不是“用了 embedding”或“排名第一”，而是每个依赖点和失败点都有对应的
状态、超时、降级或验证路径。它的核心边界则是：它仍然是一个返回证据的检索服务，
不是具备记忆生命周期、事实 consolidation 和 agentic memory control 的系统。
