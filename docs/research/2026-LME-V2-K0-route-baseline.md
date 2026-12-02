# LongMemEval-V2 K0 Retrieval Route Baseline

日期：2026-11-30

## 这次测了什么

K0 不是再跑一遍模型，而是复用已有的 `memory_state`，把 J2 r4 中真实发生的
`memory_search` 调用重新执行一次，观察每条检索路线到底召回了什么、最终提交了什么。

使用的数据：

- 结果：`lme-heldout12-phasej-j2-compare-r4-mneme-enterprise`
- 结果：`lme-heldout12-phasej-j2-compare-r4-mneme-web`
- 缓存：`lme-heldout12-phaseh-r1-mneme-enterprise/memory_state`
- 缓存：`lme-heldout12-phaseh-r1-mneme-web/memory_state`

这两组结果和缓存使用同一份 `gradus-text-heldout12-phaseh` slice、同一份
Mneme 配置和同一个模型。没有重新 Dreaming，没有重新建索引，也没有调用 reader。

工具：

```text
uv run python bench/analyze_lme_routes.py
  --run-dir <completed-run>
  --memory-state <compatible-memory-state>
```

## 路线定义

- `memory_fts`：Dreaming 后的 Markdown memory unit 搜索；
- `evidence_event_fts`：原始 event/state 的全文搜索；
- `evidence_element_fts`：accessibility tree 中原子 UI element 的搜索；
- event 与 element 命中后仍按 RRF 融合，但每个候选会保留自己的路线名、路线内名次和原始分数。

路线分数只用于诊断，不进入模型看到的工具结果。

## 总体结果

| Domain | Correct | `memory_fts` submitted | `evidence_event_fts` submitted | `evidence_element_fts` submitted |
|---|---:|---:|---:|---:|
| enterprise | 2/5 | 3 | 18 | 22 |
| web | 3/6 | 1 | 39 | 33 |
| 合计 | 5/11 | 4 | 57 | 55 |

搜索阶段的路线命中总量：

- `memory_fts`: 168
- `evidence_event_fts`: 860
- `evidence_element_fts`: 618

三条路线的路线内名次中位数都在 4 到 6 之间。也就是说，问题不是“只靠第一条路线才能看到正确候选”；
大量候选已经进入 discovery page，但主 Agent 没有提交，或者提交后 reader 没有答对。
同一 event 可能同时被 event 与 element 路线命中，所以提交路线计数可重叠，不能直接相加当
“唯一证据数”。

## 失败层

| Domain | Failure layer | 数量 |
|---|---|---:|
| enterprise | `candidate_present_not_submitted` | 1 |
| enterprise | `submitted_but_reader_or_evidence_failed` | 2 |
| web | `submitted_but_reader_or_evidence_failed` | 3 |
| 合计 | `no_lexical_candidate` | 0 |

唯一的 `candidate_present_not_submitted` 是 enterprise 的 `2e90de97`：

- query agent 做了 17 次搜索；
- 没有任何 `submit_context` 调用；
- 最终终止原因是 `context_budget`。

这不是“缺一条 semantic route”的证据，首先是 discovery/预算/提交策略没有收口。
其余失败已经提交了证据，失败发生在 evidence selection、reader 使用证据或 benchmark
本身存在歧义，不能仅凭这些样本归因于召回路线。

## 结论

K0 的结论是保守但明确的：

1. 当前 11 题 held-out 中，没有任何失败能证明 semantic/dense route 是短板；
2. 先加 semantic route 会增加索引、供应商调用、延迟和噪声，但没有对应的失败证据；
3. 应先修 query agent 的预算与提交收口，再修 route-aware evidence assembly；
4. 只有在更大的独立切片上出现真实 `no_lexical_candidate` 或 semantic-only oracle
   hit，才进入 K2；
5. 当前先完成 K1 的统一候选契约，不把 benchmark 题目、域名或期望答案写进运行时。

## 预算实验复核

针对唯一的 `candidate_present_not_submitted`，曾加入按上下文比例计算的提交保留区，
并使用同一份缓存运行 `lme-heldout12-k-budget-r1`：

- enterprise `2/5`，web `3/6`，合计 `5/11`；
- 所有题目都终止为 `submitted`，没有 `context_budget`；
- 但 11 题中只触发 3 次预算警告；
- `2e90de97` 变成正确，但它在整个轨迹中没有触发预算警告，是自然提交；
- `5849c18b` 触发预算警告后提交了不充分证据，从正确变成错误；
- `c4c0e117` 也触发警告后提交，仍然错误。

因此这不是有效改进：总分为 `5/11`，与 J2 r4 相同；所谓 `context_budget` 修复来自
模型随机变化而不是机制本身，同时警告会诱发 abstention 题草率提交。该实验已从 active
query agent 中撤回，不保留预算告警或强制提交逻辑。

## 限制

- 这次是离线重放，不是重新执行 reader；`submitted_but_reader_or_evidence_failed`
  里仍可能同时包含证据窗口错误。
- `candidate_present_not_submitted` 只说明 discovery 看到过候选，不等于候选一定足以回答。
- 预算告警实验说明了“提前要求提交”会伤害 abstention，不能只看终止原因是否消失。
- 这次样本只有 11 题，不能据此宣称 semantic route 永远无效；它只说明当前不能拿它当
  已验证的修复，更不能为了刷这个切片而加入。

## 下一步

- K1：已经在 active `mneme` 中加入内部 `RouteContribution` 契约，路线调试信息只进入
  trace，不进入模型上下文。
- K0 follow-up：预算告警实验已拒绝并撤回；下一轮应转向更小心的 discovery budget
  和 evidence assembly，而不是强制模型提前提交。
- K2：暂不启动；只有新失败样本证明词法候选确实缺失时才重新评估。
