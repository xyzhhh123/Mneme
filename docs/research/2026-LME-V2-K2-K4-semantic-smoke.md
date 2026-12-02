# K2-K4 Semantic Smoke

日期：2026-11-30

## 目标

验证三件事：

1. 阿里云百炼 `text-embedding-v4` 能否被当前 OpenAI-compatible adapter 调用；
2. `SemanticIndex` 能否在真实缓存上生成候选；
3. semantic route 能否进入 LongMemEval harness，同时不触发重建 memory。

## 百炼 API 验证

- endpoint：`https://dashscope.aliyuncs.com/compatible-mode/v1`
- model：`text-embedding-v4`
- dimensions：`1024`
- 输入：2 条文本
- 返回：2 个向量，每个 1024 维，数值有限

结果：通过。

## SemanticIndex 验证

先用一个临时 Mneme scope 写入一条中文数据库配置说明，再查询：

```text
数据库地址在哪里配置？
```

结果：

```text
count=1
score=0.597294
```

说明真实 embedding 已经接入 `SemanticIndex`，不是 fake provider。

## 大 document smoke 的失败

第一次尝试在 enterprise 缓存上使用 200 个文档、batch=10、每文档最多 1000 字符：

```text
IncompleteRead
```

这不是 key 错误，也不是向量维度错误；同一 provider 用小 batch 可以正常返回。
该失败验证了 semantic route 的失败隔离，但也说明：

- 大批量真实 embedding 需要更保守的 batch；
- provider 连接错误不能阻塞 lexical route；
- 已加入有限重试，但重试不改变最终的 route-level fallback。

## Benchmark smoke

配置：

```text
bench/configs/lme_mneme_semantic_smoke.json
```

为了控制成本，semantic 只使用 10 个 memory unit：

- `semantic_max_documents=10`
- `semantic_max_chars_per_document=500`
- `semantic_embed_batch_size=2`
- provider：百炼 `text-embedding-v4`

运行：

```text
lme-heldout12-semantic-smoke-r1
```

结果：

- enterprise：`3/5`
- semantic route 真实出现在 query trace 中
- 唯一 semantic source 数量：10
- 没有重新 Dreaming，加载的是已有的 `lme-heldout12-phaseh-r1` memory_state

这个分数不能作为 K2 的性能结论，因为 semantic 只索引了 10 个文档，属于集成 smoke，
不是完整 held-out 对比。

## Reader Ablation

使用同一个 enterprise `memory_state`，同一套 reader，只改变 retrieval route：

| Run | Routes | Score |
|---|---|---:|
| `lme-heldout12-ablation-control1` | lexical only | 3/5 |
| `lme-heldout12-ablation-semantic1` | lexical + 10-doc `semantic_memory` | 3/5 |

逐题观察：

- `233f9f09` 在 control 回答 `E`，在 semantic treatment 回答 `UNKNOWN`；两者都不计分。
- 其余四题分数相同。
- semantic 没有带来净提升，也没有带来额外正确答案。

因此当前 semantic route **不能作为默认启用项**。这次结果至少证明：

- route ablation 工具和 reader 对照可以复现；
- semantic route 确实参与了上下文生成；
- 10 文档 semantic smoke 没有证明收益；
- 不能把 `3/5` 当作 semantic 成功的证据。

## 当前结论

- 百炼 key、endpoint、模型和维度可用；
- Mneme 的真实 semantic candidate 路径可用；
- semantic route 能在 LongMemEval query trace 中被观察到；
- 完整 semantic 评测仍需决定 document/event 的索引范围和 embedding 成本上限。
