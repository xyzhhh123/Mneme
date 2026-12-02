# InsightMem 技术笔记

## 先说人话

InsightMem 是一个给编程 Agent 使用的“记忆检索服务”。

它做的事情可以用一句话说清楚：

> 把 Agent 会话里的消息存下来，切成小段，再从这些原文里找出最值得给答题模型看的证据。

它不负责回答最终问题，也不负责调用工具完成代码任务。它只接收消息，返回证据。

它和普通文本记忆的区别主要在三个地方：

1. 它知道编程会话里有用户描述、助手总结、思考、工具调用、工具输出等不同内容；
2. 它会从代码标识符、文件路径、驼峰命名和代码片段中拆词，帮助关键词检索；
3. 它会把“让我看一下代码”“接下来运行测试”这类没有信息量的助手过程旁白过滤掉，避免它们占据返回列表。

官方 Cycle 2 结果页已核实：

- 赛道：Coding Memory
- 组别：Open-source Methods
- 系统：InsightMem
- 排名：第 1
- 指标：Overall Resolved
- 结果：63.33%
- 该组共 20 项成绩
- 官方页面：<https://agentmemories.ai/results/cycle-2/>

注意：Coding 赛道展示的是任务解决率（Overall Resolved），不是 Resurface 那种文本记忆综合分。

## 1. 先认识几个词

为了避免后面读起来费劲，先把本文会用到的词用普通话解释一遍。

### 原始消息

平台通过 `/add` 提交的一条对话消息。InsightMem 会原样保存它的文本。

### 小段

原文太长时，系统会切成多个有重叠的小段。之后检索拿到的是小段，最后可以再把相邻小段拼回一个更完整的证据包。

### 检索视图

不是另一份新的记忆，而是“为了检索而保存的一份表示”。

当前代码里，主要保存的是每个小段对应的视图，视图文本来自原文切片。检索时会再把它拆成代码词、路径词和标识符词。

### 关键词检索

按字面词项匹配文本，并用 BM25 打分。它擅长找：

- 错误名；
- 函数名；
- 文件名；
- 路径；
- 用户明确写出的关键词。

### 向量检索

把文本变成一串数字向量，再看查询向量和文本向量有多接近。它擅长处理“字面不一样，但意思相近”的情况。

### 名次融合

关键词检索和向量检索各自给出一个排序。InsightMem 不直接比较两边的原始分数，而是把“排在第几名”换算成分数，再合并。这一方法叫 RRF，本文后面会具体讲。

### 证据

返回给答题模型的原文片段。InsightMem 返回的内容会带一个来源标签，例如：

```text
[source role=assistant kind=assistant_text] ...
```

标签说明这段文字来自什么角色、什么类型，正文本身不被改写。

## 2. 它在系统里的位置

整体结构如下：

```text
平台
  |
  | POST /add
  v
InsightMem
  |
  | POST /search
  v
平台自己的回答模型
```

InsightMem 只提供：

- `/add`：写入一批消息；
- `/search`：根据问题返回证据列表；
- `/health`：返回服务状态和计数。

它没有：

- 回答生成接口；
- 自动修复代码接口；
- 在线更新记忆接口；
- 在线删除单条记忆接口。

## 3. 一次 Add 到底发生了什么

### 3.1 HTTP 层先检查输入

`src/insightmem/api.py` 中的 `AddRequest` 要求：

- `request_id` 非空；
- `user_id` 非空；
- `session_id` 非空；
- `messages` 至少一条；
- 每条消息包含非空的 `role` 和非空的 `content`；
- `timestamp` 可以缺省。

这比 Resurface 更严格。空消息、空内容或缺少必填字段会返回 422。

### 3.2 先计算请求指纹

`CodingMemoryService.add()` 会先把：

- `session_id`
- 每条消息的角色、正文和时间

序列化后算一个 SHA-256，得到本次请求的 `payload_hash`。

然后查数据库里是否有同一个 `(user_id, request_id)`：

- 已有记录且 payload 相同：直接返回上次的切片数；
- 已有记录但 payload 不同：返回 409；
- 没有记录：继续写入。

这样可以防止同一个请求重复写入，也可以发现“同一个 request_id 被错误复用”。

### 3.3 消息分类

`coding/parse.py::parse()` 给每条消息分配稳定 ID，并标记类型：

- `issue_prompt`
- `assistant_text`
- `thinking`
- `tool_call`
- `tool_result`
- `unknown`

分类主要根据：

- 是否是第一条 user 消息；
- 是否以 `[tool_use ...]` 开头；
- 是否以 `[tool_result]` 开头；
- 是否以 `[thinking]` 开头；
- 是否是 assistant 消息。

这些类型不是事实判断，只是根据文本格式做的确定性分类。

### 3.4 切成小段

`chunk_spans()` 不是按固定字符数硬切。

它使用 `TOKEN_PATTERN` 找文本中的：

- 单个中文汉字；
- 英文单词、数字或下划线；
- 标点片段。

切分规则：

- `chunk_units` 默认 320 个 token；
- 小段之间有 `overlap_units` 默认 40 个 token；
- 每段最多 `max_chunk_chars` 个字符；
- 同时在原文中记录 `start_char` 和 `end_char`；
- 切片覆盖原文，不丢 Unicode、空格和换行。

切出来之后，每条原文仍然在 `source_messages` 里完整保存；`source_chunks` 只是它的区间切片。

### 3.5 生成检索视图

每个小段会生成一个 `index_views` 记录：

- `view_id`
- `kind = source`
- `search_text`
- `dense_enabled`

当前 `search_text` 就是小段原文；所谓“代码视图”，主要发生在搜索时：系统会用 `code_tokens()` 把：

- `src/parser.py`
- `Parser.parse`
- `getHTTPResponse`

拆成完整路径、单词和驼峰片段，供关键词检索使用。

### 3.6 计算向量

只有非空白视图才计算向量。

`CodingMemoryService._vectors()` 会：

1. 调 embedder 的 `encode_documents()`；
2. 检查返回矩阵的形状；
3. 检查是否都是有限值；
4. 重新做 L2 归一化；
5. 把向量存成 BLOB 写入 `view_embeddings`。

如果 embedding provider 失败：

- `EmbeddingServiceError` 会被 API 映射为 503；
- 错误信息不会包含 API key、用户正文或 provider 原始错误；
- 这次 Add 不会提交。

### 3.7 一次性提交

真正的数据库写入使用一个 `BEGIN IMMEDIATE` 事务：

1. 再次检查 request_id 是否已存在；
2. 分配该用户的 `ingest_seq`；
3. 写入 `coding_requests`；
4. 写入 `source_messages`；
5. 写入 `source_chunks`；
6. 写入 `index_views`；
7. 写入 `view_sources`；
8. 写入 `view_embeddings`；
9. 提交。

所以 `/add` 返回 200 时，消息、切片、视图和向量已经处在同一份已提交数据里。

## 4. 数据库里有什么

数据库是 SQLite，默认由 `MEMORY_DB_PATH` 指定。

| 表 | 普通话解释 |
|---|---|
| `coding_requests` | 每次 Add 的请求信息、请求指纹、用户内序号 |
| `source_messages` | 原始消息正文、角色、类型、时间 |
| `source_chunks` | 原文中一段一段的字符区间，以及该段原文 |
| `index_views` | 检索时使用的视图文本 |
| `view_sources` | 视图由哪条消息的哪段原文组成 |
| `view_embeddings` | 视图的向量、维度、embedding 身份 |
| `coding_meta` | 数据库格式、配置指纹和 embedding 身份 |

每个业务表都带 `user_id`，查询时所有表都按 `user_id` 过滤。用户隔离不是只在 HTTP 层做一次判断。

`coding_meta` 中还保存：

- schema 版本；
- 检索配置指纹；
- embedding 身份。

如果数据库是用另一个配置或另一个 embedding 模型建立的，服务会拒绝启动，而不是悄悄混用旧数据。

## 5. Search 的真实流程

这是 InsightMem 最关键的部分。

### 5.1 先读一份一致快照

`search()` 打开一个只读查询事务：

```sql
PRAGMA query_only=ON
BEGIN
```

然后一次性读取该用户的：

- chunks；
- messages；
- requests；
- index views；
- view-to-source 映射；
- view embeddings；
- assistant 过程旁白判断需要的消息类型和正文。

读完后关闭连接。这样同一次 Search 不会看到 Add 提交到一半的状态。

### 5.2 只做 query-only 过滤

这一步很容易被误解，下面用普通话解释：

系统会把“让我检查代码”“接下来运行测试”这类助手过程旁白标记出来。

但是，它**不会把这些旁白从原始语料和 BM25 统计里删掉**。

它只是在最后选择返回结果时，不把这些旁白当作可选候选。

为什么要这样做？

因为 BM25 的文档频率、平均长度和排名是基于整个语料算的。如果每道查询都把一些文档删掉再重新算，其他正常结果的分数也会变，结果会不稳定。

所以当前实现选择：

```text
旁白保留在语料里
  -> 仍然参与统计和名次占位
  -> 但不能被最终返回
```

这叫“查询时过滤”，也是 README 里所说“过滤可逆”的实际含义。

### 5.3 第一路：原始小段的关键词检索

对每个 `source_chunk.raw_content` 做 BM25。

优点：

- 错误名、函数名、路径、数字等精确词容易命中；
- 不需要网络；
- 结果可复现。

### 5.4 第二路：代码视图的关键词检索

把每个 view 的 `search_text` 用 `code_tokens()` 拆成代码词，再把查询也拆成代码词。

例如：

```text
src/parser.py
```

会同时产生：

- `src/parser.py`
- `src`
- `parser`
- `py`

这样用户搜 `parser`、`src parser` 或 `parser.py` 时更有机会命中。

这一路仍然使用 BM25，只是使用的“词”更适合代码。

### 5.5 第三路：向量相似度

把查询交给 embedder，得到查询向量；再把该用户所有视图向量拼成矩阵，做点积。

因为向量已经做过 L2 归一化，点积就是余弦相似度。

这一路擅长：

- 同义表达；
- 中文描述；
- 用户没有提到代码标识符的语义问题。

### 5.6 三路如何合并

三路各自先给出排序：

```text
原始关键词排序
代码视图关键词排序
向量相似度排序
```

然后用 RRF 合并：

```text
每个候选得到：1 / (rrf_k + 名次)
```

默认 `rrf_k = 60`。

这里是代码实现的一个细节：`fuse()` 不是简单把每个 chunk 独立当一条名次，而是按“每一组候选”占一个名次。

- 原始关键词那一路，每组通常只有一个 chunk；
- 视图关键词和向量那一路，一个 view 可能对应多个 chunk，所以这些 chunk 会共享同一个名次贡献；
- 只给之前没见过的 chunk 加分，避免一个重复块反复加分；
- 系统保留每个 chunk 的最好名次，最后用综合分排序。

这就是为什么“三路融合”不能只看成三个简单列表相加。

### 5.7 重复和相邻片段

合并后，系统会：

1. 把完全相同正文的候选移到后面；
2. 保留原文中的字符区间；
3. 把同一消息中相邻或重叠的切片合成一个证据包；
4. 证据包本身不替代成员，成员仍然可以单独成为候选；
5. 如果一个证据包已经被选中，覆盖的成员片段会在后续选择中去重。

证据包最大默认 4000 字符，单个证据最大默认 12000 字符。

### 5.8 最终选择

`selection.py::select()` 不是只按原始分数排序。

它综合考虑：

1. 候选的归一化相关性分数；
2. 查询词新覆盖了多少；
3. 文本长度；
4. 是否只是裸工具调用或过程转场。

裸工具调用和过程转场会乘以 0.15 的降权因子，避免它们挤掉真正有信息量的原文。

最终最多返回 `top_k` 条，而且不会超过 100 条。

## 6. 过程旁白过滤

`coding/filter.py::low_information()` 是一个规则系统，不是小模型。

它会过滤类似：

```text
Let me inspect the implementation.
接下来运行相关测试。
The fix is complete. Let me summarize the changes.
```

它会保留包含真实信息的文本，例如：

```text
The parser lives in src/parser.py and uses unescape().
It raises ValueError for negative inputs.
解析器在遇到转义字段时会丢失反斜杠。
```

保护信号包括：

- 代码块；
- 文件路径；
- 函数/类名；
- 数字；
- `because`、`failed`、`None` 等事实词；
- 中文的“因为、报错、失败、根因、返回”等词；
- tool call 和 tool result。

所以它的策略是“宁可保留，也不要把真正发现误删”。

## 7. 它为什么特别适合编程会话

和普通聊天记忆相比，InsightMem 多做了几件针对代码的事：

1. 把用户描述、助手总结、思考、工具调用、工具结果分开；
2. 把路径、标识符、驼峰和代码片段拆成搜索词；
3. 过滤纯过程旁白；
4. 保留原文位置，能合并相邻切片；
5. 返回内容带 role/kind 标签，答题模型知道证据来自哪里。

这些做法不需要一个“会推理的记忆模型”，大部分是确定性处理，所以在相同输入下容易复现。

## 8. 它不是完整的长期记忆系统

这点要说清楚，避免把“榜单第一”理解成“它什么记忆能力都最强”。

当前实现没有：

- 自动总结跨 session 的长期笔记；
- 用户画像；
- 事实冲突合并；
- 在线修改或删除单条记忆；
- 让模型自主规划多轮记忆检索；
- 后台整理任务。

它保存的是一段段原始会话证据，按问题返回给答题模型。

全库清理和按用户清理依靠运维脚本，不是服务 API。

## 9. 部署、并发和失败

### 9.1 运行方式

Dockerfile 使用：

- Python 3.10.12；
- 单 worker；
- SQLite；
- `/app/artifacts` 作为持久化目录；
- `/health` 健康检查。

### 9.2 数据库

- SQLite 开启 WAL；
- 每个数据库连接都有超时；
- Add 使用 `BEGIN IMMEDIATE`；
- Search 使用只读事务快照；
- 服务进程内有一个 `RLock` 用于 embedding 调用；
- 没有多 worker 的共享写锁设计。

### 9.3 失败映射

| 情况 | 返回 |
|---|---|
| 没有配置服务密钥 | 503 |
| 密钥错误 | 401 |
| 同一个 request_id 但 payload 不同 | 409 |
| 请求字段不合法 | 422 |
| embedding provider 失败 | 503 |
| 其他真实服务器错误 | 500 |

### 9.4 Add 的延迟来源

Add 是同步的。它会在返回前完成：

- 解析；
- 切片；
- embedding 请求；
- 数据库事务。

所以 Add 的主要延迟通常不是 SQLite，而是 embedding provider。

## 10. Embedding 的细节

### DashScope

`DashScopeEmbedder`：

- 只接受官方 HTTPS `compatible-mode/v1` 地址；
- 支持 `text-embedding-v4`；
- 维度支持 64 到 2048；
- 每批最多 10 条；
- 并发范围 1 到 16；
- 失败会变成不带正文和密钥的 `EmbeddingServiceError`；
- 返回向量会检查 index、维度、有限值和零向量；
- 本地再做 L2 归一化。

### 控制字符

原始文本中可能包含 NUL、DEL、C0 控制字符。

它们：

- 保留在原始存储中；
- 只在送入 embedding 前替换成空格；
- 不会改变数据库里的用户原文。

### 本地模型

默认的 `BAAI/bge-small-en-v1.5` 使用 `sentence-transformers`。

它对英文查询会加 BGE 查询前缀；DashScope 后端则明确拒绝这个前缀。

## 11. 验证结果

这次实际运行的纯逻辑测试：

```text
test_store.py        3 passed
test_evidence.py     7 passed
test_filter.py       3 passed
test_coding.py      10 passed
```

另外运行了 embedding 测试：

```text
test_embeddings.py   15 tests，14 passed，1 个 Windows 清理错误
```

那个错误发生在测试结束时删除临时 SQLite 文件：

```text
PermissionError: coding.db is still being used by another process
```

它发生在测试清理阶段，不是检索断言或 embedding 断言失败。原因是测试里有一个 SQLite 连接没有被显式关闭；它更像是测试在 Windows 上的清理问题。

没有运行 `test_api.py`，因为当前环境缺少 FastAPI 依赖：

```text
ModuleNotFoundError: No module named 'fastapi'
```

因此：

- 纯逻辑、存储、证据过滤和 coding service 已经实际验证；
- HTTP API 的完整测试没有在本机运行；
- 没有把官方榜单成绩当成我们本机跑出来的结果。

## 12. 和 Resurface 的直观区别

| 维度 | Resurface | InsightMem |
|---|---|---|
| 目标 | 长对话文本证据检索 | 编程 Agent 会话证据检索 |
| 消息处理 | 普通文本消息 | 用户、助手、思考、工具调用、工具结果 |
| 关键词索引 | SQLite 原文文本检索 | 代码词、路径、标识符扩展 |
| 检索 | 关键词 + 向量 + RRF | 原文 BM25 + 代码视图 BM25 + 向量 + RRF |
| 结果处理 | 邻居作为独立候选 | 同消息切片合并为证据包，再做去重选择 |
| 过程过滤 | 主要靠普通文本 | 专门过滤助手过程旁白 |
| 生命周期 | 没有公开更新/删除 | 没有公开更新/删除，另有运维清理脚本 |
| 数据库 | 每个 space 的多表结构 | 每个 user 的请求、消息、切片、视图、向量表 |

两者都不是“会自己写笔记、自己合并事实”的完整长期记忆系统。它们更像是“把原始会话变成可检索证据”的服务。

## 13. 最终评价

InsightMem 的实现重点不是某个单独的算法，而是把编程会话的特殊结构一路贯穿到检索：

```text
消息类型
  -> 代码词
  -> 切片
  -> 三路召回
  -> 旁白过滤
  -> 证据包
  -> 最终证据
```

它真正值得借鉴的地方是：

1. 对编程会话做结构化处理，而不是把消息都当普通文本；
2. 不删除过程旁白，只让它们退出最终候选，保持 BM25 统计稳定；
3. 让相邻切片可以合并，但不丢掉单个切片；
4. 把确定性规则和 embedding 分开，便于解释和复现；
5. 对数据库配置、embedding 身份和请求幂等做明确保护。

它的边界也很明确：

- 依赖 Add 时的同步 embedding；
- 每次 Search 读取该用户全部 chunks 和 vectors，规模变大后需要重新评估；
- 代码扩展主要靠 tokenizer，不是完整的编译器或代码语义图；
- 没有自动长期记忆整理和事实冲突解决。

所以更客观的说法是：

> InsightMem 是一套面向编程会话的证据检索工程，它在“如何把代码上下文稳定地喂给答题模型”上做得很好；它不是一套完整的自主记忆生命周期系统。
