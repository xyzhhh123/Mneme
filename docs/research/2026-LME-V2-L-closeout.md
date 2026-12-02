# LongMemEval-V2 Phase L Evidence Assembly Closeout

Date: 2026-12-01 Asia/Shanghai

## 目标

Phase L 检查的问题不是“有没有召回到”，而是：

> 召回结果进入最终 reader 上下文时，是否仍然保留了正确的原始证据？

这一阶段需要同时回答三件事：

1. 失败是在 retrieval、assembly、reader，还是证据歧义层；
2. 去重是否减少重复正文，同时没有丢掉提交的来源；
3. 精确重读是否改善结果，并且没有造成明显成本回归。

## 已实现的诊断

Query agent 现在会在 trace 中记录一个内部 `assembly` 事件：

- 提交了多少 result；
- 实际重读并写入最终上下文多少 result；
- 覆盖了多少唯一 source；
- 有多少正文因重复被移除；
- 有多少 result 缺 handle、缺 anchor、因预算未处理或被截断；
- 最终上下文字符数。

这些字段只进入 benchmark trace，不进入模型可见上下文。

`bench/analyze_lme_results.py` 已增加最终上下文的 source/body 去重统计和 assembly 汇总：

```text
context_blocks
context_unique_sources
context_unique_bodies
context_duplicate_sources
context_duplicate_bodies
assembly_submitted_results
assembly_rendered_results
assembly_incomplete_results
assembly_loss_questions
```

`bench/diagnose_lme_evidence.py` 将错误归为四个 L 层：

```text
retrieval_miss
assembly_loss
reader_failure
ambiguous_evidence
```

lexical gold-phrase 规则只能作为启发式。对于答案依赖推导、多状态比较或 abstention
的题目，使用 `bench/labels/longmemeval-v2-heldout12-l.json` 作为诊断用人工 oracle。
该文件只做离线分析，不进入 Mneme、query-agent 或 reader。

## 数据与配对

- Slice: `gradus-text-heldout12-phaseh`
- Questions: 11 text-only questions
- Domains: enterprise 5, web 6
- Model: `deepseek-v4.1-flash`
- Prompt/reader/budget/config: 与 immediate pre-L run 相同
- Control:
  - `lme-heldout12-phasej-j2-compare-r4-mneme-enterprise`
  - `lme-heldout12-phasej-j2-compare-r4-mneme-web`
- First L1 treatment:
  - `lme-heldout12-l1-exact-element-r1-mneme-enterprise`
  - `lme-heldout12-l1-exact-element-r1-mneme-web`
- Repeated L1 treatment:
  - `lme-heldout12-l1-exact-element-repeat-r3-lexical-mneme-enterprise`
  - `lme-heldout12-l1-exact-element-repeat-r3-lexical-c4c0e117-retry2-mneme-enterprise`
    for the environment-error retry
  - `lme-heldout12-l1-exact-element-repeat-r3-lexical-mneme-web`
- Repeated config: `bench/configs/lme_mneme_lexical.json`

Control 不是完美的单变量 baseline：它发生在 J2 实验被拒绝之前。不过它使用同一
slice、模型、reader 参数和上下文预算，且 J2 的额外工具在 11 题中只被调用过一次。
因此它适合作为 immediate pre-L 对照，但不能把全部差异都归因于 exact-element
rehydration。

## Paired Results

| Metric | pre-L control | L1 treatment |
|---|---:|---:|
| Correct | 5/11 | 7/11 |
| Unknown | 3 | 0 |
| Reader prompt tokens | 27,569 | 31,394 |
| Reader completion tokens | 38,489 | 33,242 |
| Reader total tokens | 66,058 | 64,636 |
| Memory context tokens | 27,891 | 31,743 |
| Context blocks | 56 | 53 |
| Duplicate body blocks | 9 | 4 |
| Duplicate-body ratio | 16.1% | 7.5% |

Second treatment run:

| Metric | pre-L control | L1 repeat |
|---|---:|---:|
| Correct | 5/11 | 7/11 |
| Unknown | 3 | 0 |
| Reader prompt tokens | 27,569 | 33,548 |
| Reader completion tokens | 38,489 | 32,647 |
| Reader total tokens | 66,058 | 66,195 |
| Memory context tokens | 27,891 | 34,588 |
| Context blocks | 56 | 42 |
| Duplicate body blocks | 9 | 0 |
| Duplicate-body ratio | 16.1% | 0.0% |
| Memory query seconds | 796.2 | 1,230.4 |

Paired outcomes:

```text
both correct:   5
treatment only: 2
control only:   0
neither:        4
```

第一轮结果是 `+2`，且没有 control-only 回退。总 reader token 基本持平，prompt
token 上升、completion token 下降。最终上下文正文长度上升，因此这不是“上下文
更小”的结果；它只说明重复正文比例下降。

第二轮结果与第一轮相同：

```text
first treatment:  7/11
second treatment: 7/11
pairwise outcomes: both 5, treatment-only 2, control-only 0, neither 4
```

两轮 treatment 的逐题正确性一致率为 `10/11`。唯一变化是：

- 第一轮 `edc22f24` 失败、`d47ca5c8` 正确；
- 第二轮 `edc22f24` 正确、`d47ca5c8` 失败。

因此总分稳定，但不是每一道题的答案稳定。第二轮总 reader token 与 control 基本
相同，但 memory query time 明显上升；这是需要继续计入 release 成本的回归。

第二轮 mechanical assembly 结果：

```text
submitted results: 76
rendered results:  42
duplicate bodies removed: 0
missing handle/anchor: 0
no-materialization assembly loss: 0
```

有 25 个 result 未完整物化，来自 context budget skip 或尾部 truncation；这不自动
等于“缺失必需来源”，因为完整结果仍可能在预算内。真正的必需来源丢失由逐题 oracle
判断，第二轮仍只有 `c4c0e117` 被归为 assembly loss。

## Failure Layers

两轮 L1 treatment 都只有 4 个失败，而且失败层分布一致：

| Question | Primary layer | Reason |
|---|---|---|
| `233f9f09` | `retrieval_miss` | 建立正确 catalog item 比较所需的证据没有进入最终上下文 |
| `c4c0e117` | `assembly_loss` | 最终上下文只有 dynamic transition 的一侧 |
| `edc22f24` | `reader_failure` | 精确 Update Attributes 状态已存在，但 reader 生成了不存在的 UI 内容 |
| `e532c01e` | `ambiguous_evidence` | 观察到的 Hide controls 与 benchmark gold answer 冲突 |

这使第一轮 treatment 的归因为：

```text
correct:            7
retrieval_miss:     1
assembly_loss:      1
reader_failure:     1
ambiguous_evidence: 1
```

第二轮归因完全相同：

```text
correct:            7
retrieval_miss:     1  # 233f9f09
assembly_loss:      1  # c4c0e117
reader_failure:     1  # d47ca5c8 in repeat
ambiguous_evidence: 1  # e532c01e
```

## Cache Compatibility Fix

重复运行旧 `memory_state` 时发现一个真实错误：

```text
sqlite3.OperationalError: no such table: semantic_vectors
```

原因是 LongMemEval adapter 先初始化 Mneme schema，随后 `_load_backend()` 用旧缓存
SQLite 覆盖数据库，旧缓存没有后来新增的 semantic index 表。

修复后，store、memory index、evidence index 和 semantic index 都提供幂等
`ensure_schema()`；加载缓存后重新执行全部 migration。该失败发生在 prompt build，
没有产生可计分答案，因此允许使用新的 run ID 重跑。

## 结论

- L0 source/body 去重和 L1 exact rehydration 已有可观测实现；
- 两次 treatment 都是 `7/11`；相对 immediate pre-L control 均为 `+2`，
  没有 control-only 回退；
- 重复正文块从 control 的 `9/56` 降到第一轮 `4/53`，第二轮 `0/42`；
- 两次 treatment 的失败都分别归入四个 L 层，且分布一致；
- 旧缓存加载现在会重新执行 Mneme schema migration；
- 没有出现 handle/anchor/完全未物化类型的 assembly loss；
- 已知的 `c4c0e117` 仍属于语义层面的 assembly loss，说明 L 仍有一个真实
  证据配对问题，而不是所有错误都能归咎于 reader；
- total reader token 基本持平，但 memory query latency 上升，必须在后续 release
  验收中继续报告。

Phase L 的实现和 repeated held-out 归因已经完成。退出条件是“每个失败只有一个
主要层级”和“重复配对没有 source coverage 回退”，这两项在两次 treatment 中均满足；
`c4c0e117` 的装配问题作为已定位的真实缺陷保留给后续通用 evidence pairing 改进。

## Verification

Targeted Phase L tests:

```text
50 passed
```

Full offline suite:

```text
1242 passed, 29 skipped
```
