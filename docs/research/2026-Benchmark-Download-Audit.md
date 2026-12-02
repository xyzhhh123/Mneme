# 2026 Benchmark Download and Runtime Audit

日期：2026-11-28

## 下载位置

官方源码：

```text
H:\bench\memory-bench\sources\
  LongMemEval-V2\
  MemoryArena\
  DolphinBench\
```

公开数据：

```text
H:\bench\memory-bench\data\
  longmemeval-v2\
  memoryarena\
```

下载后 H 盘剩余空间：约 76.5 GB。

## LongMemEval-V2

状态：可公开下载，代码和文本数据已获取。

源码：`sources/LongMemEval-V2`，约 0.63 MB。

数据：

- `questions.jsonl`：451 题，286 KB。
- `haystacks/lme_v2_small.json`：823 KB。
- `trajectories.jsonl`：1,195,604,539 bytes。
- 三个文件均通过官方 `checksums.sha256` 校验。
- 29/451 题带图片引用；两部分截图包合计约 5.9 GB，当前未下载。

运行要求：

- 不需要 Docker。
- Python 3.11、PyTorch/conda 环境。
- OpenAI-compatible reader endpoint。
- RAG/AgentRunbook-R 需要 embedding/controller endpoint。
- Codex/AgentRunbook-C 需要额外 Codex binary。
- LLM judge 默认使用外部 OpenAI API。

判断：适合作为下一主 benchmark，先跑文本题和 small tier；需要图片题时再补截图包。

## MemoryArena

状态：可公开下载，代码和五个核心 config 已获取。

源码：`sources/MemoryArena`，约 3.75 MB。

数据：

| Config | Rows | Size |
|---|---:|---:|
| bundled_shopping | 150 | 1.53 MB |
| formal_reasoning_math | 40 | 0.79 MB |
| formal_reasoning_phys | 20 | 0.08 MB |
| group_travel_planner | 270 | 5.88 MB |
| progressive_search | 221 | 3.45 MB |

运行要求：

- 核心 benchmark 不需要 Docker。
- FastAPI environment/memory servers。
- Web search 依赖 FAISS、Java 21、BrowseComp-Plus corpus/embeddings。
- Web shopping 依赖 JDK、本地 product database 和 spaCy。
- Travel Planner 缺少大体积 `clean_Flights_2022.csv`，需单独下载。
- 多个 memory backend 需要 Mem0/Letta/MIRIX 等服务或 API key。
- Formal Reasoning 环境文件包含 CUDA 包，可按 CPU/GPU 环境重新解析。

判断：代码可跑，但全 config 环境重、外部依赖多；应先选 formal reasoning 或单个轻量 config。

## DolphinBench

状态：官方代码和完整发布数据已随仓库下载。

源码：`sources/DolphinBench`，约 566 MB。

数据验证：

- 600 个 test YAML。
- 3 个 persona。
- 6 个 persona history/fact YAML，约 9.06 MB。
- 约 500k user-message tokens/persona。
- 仓储含 mock MCP、graders、reference results 和 harness。

运行要求：

- 自己接 harness：不需要单独 app server，也不需要 Modal。
- 模拟应用通过本地 MCP stdio server 提供。
- 官方隔离 Hermes reference execution 使用 Docker image / Modal。
- 语义 grader 和模型调用需要 API credentials。

判断：适合评测真实 action-level memory，但接入成本主要在 harness 契约和工具调用，不在数据下载。

## MemDev-Bench

状态：论文可读，暂未找到官方公开代码仓库。

论文明确：

- 555 base tasks + 4,869 historical tasks。
- 每个 historical task 在 reproducible Docker environment 中恢复当时的 repository 和 dependencies。

运行要求：

- Docker 是核心要求。
- 还需要真实仓库代码、依赖快照、测试/解决方案 patch 和 harness。

判断：与 Gradus 最相关，但在官方代码和数据公开前不能实际接入。

## PULSE

状态：论文可读，暂未找到官方公开代码仓库。

数据基础是 HERB enterprise dataset，论文包含 Claude Code pilot，但当前没有可直接下载的 PULSE harness。

判断：暂不接入。不能根据论文自行拼一个“近似 PULSE”，那会失去可比性。

## 当前建议

1. 先接 LongMemEval-V2 small 文本题。
2. 若需要 coding-agent 主榜，等待/继续寻找 MemDev-Bench 官方代码。
3. DolphinBench 可作为 action-level memory 第二主线。
4. MemoryArena 先选 formal reasoning 或单 config，避免一次搭全环境。
5. PULSE 在官方代码公开前不做自定义复现。
