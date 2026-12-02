# 2026 Benchmark Baseline Evidence Matrix

日期：2026-11-28

## 原则

本文件只记录能从官方 README、官方源码或官方论文结果中直接核实的内容。

- “实现了某机制”不等于“该机制更优”。
- “在某 benchmark 上更好”不等于“跨 benchmark 更好”。
- 不同模型、harness、prompt 和 judge 的分数不能直接横比。

## Source Audits

The earlier matrix below is an inventory, not a claim that every baseline was
fully implemented into Mneme. Code-level reviews and transfer decisions are in:

- `docs/research/baseline-audits/LongMemEval-V2-Baselines.md`
- `docs/research/baseline-audits/Cross-Benchmark-Synthesis.md`

Provider-backed systems remain black boxes unless their pinned vendor source is
made available. MemDev-Bench and PULSE remain paper-only until official
benchmark-specific artifacts are released.

## LongMemEval-V2

官方来源：

- `H:\bench\memory-bench\sources\LongMemEval-V2\README.md`
- `H:\bench\memory-bench\sources\LongMemEval-V2\memory_modules\`
- https://arxiv.org/abs/2605.12493

官方 memory baseline：

| Baseline | 官方机制 |
|---|---|
| `no_retrieval` | 不提供历史记忆 |
| `rag_query_to_slice` | 查询检索 raw trajectory/state slice |
| `rag_query_to_slice_notes` | raw slice + trajectory notes |
| `AgentRunbook-R` | 对 raw observations、events、strategy notes 建立知识池后 RAG |
| `codex` | vanilla Codex coding-agent 作为 memory baseline |
| `AgentRunbook-C` | trajectory 保存为文件，在 sandbox 中调用 coding agent 搜集证据 |

官方论文摘要给出的结果：AgentRunbook-C 72.5% 平均准确率，最强 RAG 48.5%，
vanilla coding-agent baseline 69.3%；AgentRunbook-C 的 latency 仍高。

可迁移且有依据：

1. raw evidence 与 compressed notes 并存。
2. 文件化 trajectory + bounded agentic search，比纯向量 RAG 更适合细粒度证据。
3. query latency 与回答准确率必须同时报告。

不能直接推出：

- 不应因为 AgentRunbook-C 分数最高，就在产品中默认每次调用 coding agent。
- 不能把 72.5% 当作其他模型/harness 上可复现的常数。

## MemoryArena

官方来源：

- `H:\bench\memory-bench\sources\MemoryArena\README.md`
- `H:\bench\memory-bench\sources\MemoryArena\memory\memory_systems\`
- `H:\bench\memory-bench\sources\MemoryArena\configs\`
- https://arxiv.org/abs/2602.16313

官方实现的 memory systems：

- Long context
- BM25
- Text embedding RAG
- GraphRAG
- MemoRAG
- ReasoningBank
- Mem0 / Mem0-g
- Letta
- MIRIX
- Zep
- A-Mem
- LightMem

官方 benchmark 设计：

- Memory-Agent-Environment 多 session 循环。
- 前序 subtask 的 observation、reward、action 会影响后续 subtask。
- 同时评估 web navigation、planning、progressive search、formal reasoning。

可迁移且有依据：

1. 记忆不应只保存事实，还应保存 action、observation、reward 和失败经验。
2. 记忆效果应通过后续任务完成率衡量，而不是只测 recall。
3. 同一 agent/environment 下比较不同 memory backend，避免模型差异污染结果。

不能直接推出：

- 官方代码包含 GraphRAG/MemoRAG/Mem0 等，不代表这些系统在 MemoryArena 上都优于 BM25。
- 不能仅凭名称判断哪套 memory 架构最好，必须看对应 benchmark 配置的真实结果。

## DolphinBench

官方来源：

- `H:\bench\memory-bench\sources\DolphinBench\README.md`
- `H:\bench\memory-bench\sources\DolphinBench\docs\CANONICAL_EVALUATION.md`
- `H:\bench\memory-bench\sources\DolphinBench\reference\README.md`

官方 baseline：

- Built-In memory
- Mem0
- Honcho
- Hindsight
- Supermemory

官方 harness/model：

- Hermes + Luna/MiniMax
- Claude Code + Sonnet

官方 `CANONICAL_EVALUATION.md` 对 Morgan 的 paired 结果：

- Built-In：82/200，41%
- Mem0：138/200，69%
- Honcho：126/200，63%

这组数据只能说明该发布切片上 Mem0/Honcho 优于 Built-In，不能说明它们在所有 persona
和全部 600 题上都保持同样差距。

可迁移且有依据：

1. 评分看真实 tool action，不仅看回答文本。
2. 每条 memory write 必须有完成确认，不能把“assistant turn 完成”当作 memory 已落盘。
3. 每个测试使用 fresh app state 和只读完成记忆，防止测试间污染。
4. 同时报告 accuracy、total cost 和 latency。

不能直接推出：

- 不能因为 Mem0 在这一配置中高，就照搬其 hosted service 依赖。
- 不能把 provider-specific ingestion 细节耦合进 Gradus core。

## MemDev-Bench

官方来源：

- https://arxiv.org/abs/2610.27524

官方 baseline：

- `NoMem`
- `FullTraj`
- A-Mem
- Mem0
- MemOS
- Supermemory
- Claude-Mem

官方论文关键结果：

- Improvement Tasks 的 Resolved：NoMem 35.3% -> FullTraj 39.6% ->
  memory systems 最高 42.6%。
- Claude-Mem 在 Relevant/Repo history 为 41.6%/42.6%，Harm 为 5.9%/4.8%。
- Memory 主要改善 line recall、edit recall 和 F2P，file recall 改善有限。
- Preservation Tasks 上 memory 的 Harm 可能抵消 Rescue。
- 失败主要来自不重新评估历史经验是否适用于当前任务。
- FullTraj 保留完整交互过程，显著减少 agent steps，但增加 input tokens。

可迁移且有依据：

1. 代码 memory 必须同时保留 compact abstraction 与 raw process evidence。
2. 需要 applicability reassessment，不能检索到相似历史就直接复用。
3. 评估必须报告 Rescue、Harm、Agent Steps、Input/Output Tokens。
4. 记忆优化目标应包含 line/edit-level 行为，而不只是最终 patch pass。

不能直接推出：

- 当前不能运行 benchmark：未找到官方公开代码/数据仓库，且论文明确依赖 Docker。
- 不能自行重建一个近似 MemDev 环境后声称获得可比分数。

## PULSE

官方来源：

- https://arxiv.org/abs/2611.28374

官方对照：

- HERB ReAct retrieval agent，hybrid BM25 + dense + structured tools。
- Long-context baseline。
- Gold-citation oracle。
- State oracle。
- Recency/enumeration shortcut heuristics。
- Claude Code pilot。

官方论文报告：

- Dense-only RAG 平均 16.8，hybrid 20.6，ReAct 33.0。
- 在 gold evidence 之上再提供显式 project state，仍有明显提升。

可迁移且有依据：

1. 显式 project state 不是 retrieval 的同义词。
2. 状态记录需要 source id、timestamp、lifecycle/open-closed 和可见性。
3. 需要区分“找到证据”与“从证据重建项目状态”。
4. Perspective-conditioned view 是团队 agent 的真实需求。

不能直接推出：

- 当前没有官方公开代码，不能自行拼一个近似 PULSE 并声称可比。

## 应吸收到 Mneme 的内容

按证据强度排序：

1. **过程信息 + 原始证据**
   - LongMemEval-V2、MemDev-Bench、PULSE 都有直接证据。
   - 实施：压缩记忆只做召回，具体编辑/回答仍可回查 raw trajectory。

2. **适用性重评估**
   - MemDev-Bench 明确证明相似历史会造成 regression。
   - 实施：检索后必须验证历史经验与当前仓库状态、错误类型、约束是否一致。

3. **显式状态与生命周期**
   - PULSE、MemDev-Bench 有直接证据。
   - 实施：记录 open/closed、superseded、valid/applicable 状态，而不是只存文本。

4. **Action/outcome 级记忆**
   - MemoryArena、DolphinBench、MemDev-Bench 有直接证据。
   - 实施：保存 tool call、observation、reward、test result，不只保存事实摘要。

5. **成本与回归指标**
   - LongMemEval-V2、DolphinBench、MemDev-Bench 都明确报告 latency、cost、
     Rescue/Harm 或 steps。
   - 实施：任何 Mneme 改进必须同时报告 token、latency、success 和 regression。

## 不应盲目吸收

- 不因某系统名字流行就接 GraphRAG/Mem0/Honcho。
- 不因 AgentRunbook-C 分数高就默认全场景使用 coding agent memory；论文也明确其
  latency 高。
- 不复制 provider-specific ingestion/recovery 到 memory core。
- 不在没有官方代码的 MemDev/PULSE 上自造近似 benchmark。

## 对 Mneme 的下一批启示

下一批不该再改 ranking 小参数，而应做：

1. 检索结果附带 raw process evidence。
2. 增加 applicability check：当前任务是否满足历史经验的适用范围。
3. 记录 tool action、test outcome 和 reward 作为一等记忆。
4. 评估时使用 paired Rescue/Harm，而不是只看平均正确率。

这些项分别有 LongMemEval-V2、MemDev-Bench、MemoryArena、DolphinBench 和 PULSE 的
官方机制或结果支撑。
