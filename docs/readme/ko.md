<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**AI Agent를 위한 증거 기반 장기 메모리.**

Mneme는 Agent가 세션을 넘어 기억해야 할 내용을 저장하고 이후 증거를 통해 다시 찾습니다. Agent 루프 자체가 아니라 메모리 런타임입니다.

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme는 Agent에 영구 메모리를 제공하지만 Agent 자체를 소유하지 않습니다. 호스트 Harness는 턴, 도구, 권한, 컨텍스트 주입, 모델 선택을 담당하고 Mneme는 그 결정 뒤의 장기 상태를 담당합니다.

## 아키텍처

```text
┌─────────────────────────────────────────────────────────────┐
│ Host Harness                                                │
│ Agent loop · tools · permissions · context injection        │
└──────────────────────────────┬──────────────────────────────┘
                               │ Harness Adapter
┌──────────────────────────────▼──────────────────────────────┐
│ Mneme public API                                            │
├─────────────────────────────────────────────────────────────┤
│ MnemeCore · RetrievalService · BootstrapBuilder · Usage     │
├──────────────────────┬──────────────────────┬───────────────┤
│ Domain / Lifecycle   │ Storage / Snapshot   │ Mneme AI       │
│ Evidence / Notes     │ SQLite / Markdown    │ Provider layer │
│ Retrieval / Index    │ Dreaming Scheduler   │ Streaming      │
└──────────────────────┴──────────────────────┴───────────────┘
```

의존성은 한 방향입니다.

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> Gradus or any concrete harness
```

## 왜 Mneme인가

### 결론보다 증거 먼저

편집 가능한 메모는 불변 원본 증거와 연결된 상태를 유지할 수 있습니다. 근거를 검사할 수 있는 상태에서 메모리를 발전시킬 수 있습니다.

### 메모리는 Harness와 독립적

Mneme는 자체 공개 API, Provider 전송, 저장 형식, 검색 파이프라인을 가집니다. Gradus는 소비자 중 하나이며 메모리 코어의 소유자가 아닙니다.

### 복구 가능한 설계

Markdown 노트, SQLite 인덱스, 라이프사이클, revision, tombstone, generation 검사, Dreaming snapshot을 통해 검사와 복구가 가능합니다.

## 제공 기능

- 사용자 요청, Agent 턴, 도구 결과, 호스트 관측을 위한 append-only evidence.
- revision, 라이프사이클, 우선순위, 유효기간, tombstone 메타데이터를 가진 Markdown 메모.
- 재구성 가능한 SQLite FTS와 선택적 의미 검색.
- 제한된 Bootstrap 컨텍스트와 정확한 줄 단위 읽기.
- memory citation과 검색/사용 계측.
- lease, retry, crash recovery를 갖춘 트랜잭션 Dreaming.
- Anthropic, Gemini, OpenAI-compatible, OpenAI Responses를 위한 독립 Mneme AI 계층.
- 결정적 release gate와 LongMemEval-V2 도구.

## 빠른 시작

Mneme는 Python 3.13 이상이 필요합니다.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

다른 프로젝트에서 설치:

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

영구 메모 생성 및 인덱싱:

```python
from mneme import MemoryIndex, MemoryScope, MemoryStore, ScopeWorkspace

workspace = ScopeWorkspace(".mneme/project")
store = MemoryStore(workspace, MemoryScope.PROJECT, "project")

store.create_note(
    "notes/package-manager.md",
    "# Package Manager\n\nUse pnpm in this repository.",
    note_id="package-manager",
)

MemoryIndex(workspace).rebuild(store)
```

## Python API

주요 공개 진입점:

- `ScopeWorkspace`와 `scope_directory()`
- `MemoryStore`
- `MemoryIndex`와 `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService`, `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

호스트는 하위 서비스를 조합하거나 `MnemeCore` facade를 사용할 수 있습니다.

## 메모리 모델

| 계층 | 역할 | 권위 |
| --- | --- | --- |
| Evidence | 세션, 도구, 외부 입력의 불변 관측 | 원본 소스 |
| Notes | revision과 라이프사이클을 가진 Markdown 메모리 | 해석된 메모리 |
| Indexes | FTS와 선택적 의미 검색 표현 | 재구성 가능한 파생물 |
| Bootstrap | 호스트 컨텍스트에 주입되는 예산 기반 메모리 맵 | 제한된 투영 |
| Dreaming | Evidence에서 Notes로의 트랜잭션 통합 | 감사된 변경 |

라이프사이클은 `active`, `stale`, `superseded`, `archived`, `deleted`입니다. hard delete는 generation을 증가시켜 오래된 투영과 검색 결과를 무효화합니다.

## 평가

결정적 release gate 실행:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

구조화된 보고서 직접 확인:

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

active note 검색, stale/deleted 제외, scope 격리, evidence 검색, Bootstrap 우선순위를 검증합니다.

LongMemEval-V2 adapter, route 분석, 병렬 실행, release manifest는 [`bench/`](../../bench/README.md)에 있습니다. 외부 benchmark checkout에서 실행되며 메모리 코어에는 들어가지 않습니다.

초기 독립 버전의 로컬 결과:

```text
173 passed, 1 skipped
```

## Gradus 통합

Mneme는 Harness 중립성을 유지한 채 Gradus에서 분리되었습니다. 의존 방향은 다음과 같습니다.

```text
Gradus -> Mneme
```

Gradus는 어댑터를 담당합니다. session evidence 캡처, 메모리 도구, 컨텍스트 주입, Web UI, 권한, 승인입니다. Mneme는 저장, 검색, 라이프사이클, citation, Dreaming을 담당합니다.

## 현재 제한

- 검색은 lexical 우선이며 의미 검색은 embedding provider에 의존합니다.
- scope마다 SQLite 하나를 사용하며 주로 단일 writer에 최적화되어 있습니다.
- Dreaming 자동 트리거와 다중 note scope consolidation은 미완성입니다.
- `MEMORY.md`는 유지되지만 모든 호스트 Bootstrap에 아직 통합되지 않았습니다.
- 안전 스캔은 규칙 기반이며 완전한 policy engine이 아닙니다.
- 매우 큰 scope의 성능은 아직 체계적으로 benchmark되지 않았습니다.

## 문서

| 문서 | 내용 |
| --- | --- |
| [설계](../design.md) | 아키텍처, 라이프사이클, 검색, Dreaming, 제약 |
| [평가 가이드](../../bench/README.md) | LongMemEval-V2 adapter와 분석 도구 |
| [InsightMem 노트](../insightmem.md) | 관련 메모리 시스템 연구 |
| [Resurface 노트](../resurface.md) | 검색 서비스 연구 |
| [연구 색인](../research/README.md) | Benchmark 증거와 설계 감사 |

## 기여

메모리 도메인 로직은 `mneme/`, Harness 동작은 adapter, benchmark 제어 흐름은 `bench/`에 둡니다. 계약을 변경할 때 라이프사이클, 영속성, 검색, 복구 테스트를 함께 추가해야 합니다.

## License

MIT
