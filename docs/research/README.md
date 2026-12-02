# Research Document Guide

这个目录只保留当前设计、可复核实验结果和仍会影响决策的源码审计。
历史过程、重复调研和已经废弃的架构说明不再留在这里。

## 当前设计依据

- `Anthropic-Agent-Memory.md`：Anthropic agent memory 的公开设计原则。
- `../design.md`：Mneme 的权威架构设计。

## 当前实验记录

- `2026-LongMemEval-V2-Unattended-Run.md`：LongMemEval-V2 基线、失败归因和
  coverage-first 结果。
- `2026-LME-V2-J2-compare.md`：Phase J2 状态对比的 live 结果。
- `2026-LME-V2-K0-route-baseline.md`：复用缓存重放的检索路线基线与失败层。
- `2026-LME-V2-K2-K4-semantic-smoke.md`：百炼 embedding、SemanticIndex 和
  LongMemEval semantic route 的集成 smoke。
- `2026-LME-V2-L-closeout.md`：Phase L 的重复 evidence assembly、
  去重、精确重读和四层失败归因结果。
- `2026-LME-V2-M-release.md`：Phase M 全六路 20+20 实测结果、历史 lexical
  12 题泛化记录、运行缺陷修复和泄漏扫描。

## 源码审计

- `AgentRunbook-C-Architecture.md`：AgentRunbook-C 的实际检索与导航结构。
- `baseline-audits/LongMemEval-V2-Baselines.md`：LongMemEval-V2 官方 baseline
  的逐项源码审计。
- `baseline-audits/Cross-Benchmark-Synthesis.md`：跨 benchmark 的可迁移机制、
  条件机制和拒绝项。
- `2026-Benchmark-Baseline-Evidence.md`：benchmark 官方机制和结果证据矩阵。
- `2026-Benchmark-Download-Audit.md`：本地 benchmark 数据和运行时可用性。

## 使用规则

- 设计冲突时，以 `docs/design.md` 为准。
- benchmark 数字必须同时记录模型、harness、数据切片和来源；不能跨配置直接横比。
- 不再新增纯历史总结。被新结论取代的文档应直接删除，而不是长期归档。
