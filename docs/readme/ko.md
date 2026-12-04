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

## 🧱 아키텍처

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

Mneme -X-> 모든 구체적 Harness
```

## 🔄 메모리 라이프사이클

1. 호스트는 global, project, thread 중 하나에서 안정적인 scope id를 선택합니다.
2. 세션 시작 시 active, 만료되지 않았고 검증된 note로 제한된 Bootstrap을 만듭니다.
3. 호스트는 사용자 요청, Agent 턴, 도구 결과를 append-only evidence로 기록합니다.
4. 검색은 memory와 evidence를 라우팅하며 현재 보이는 source만 반환합니다.
5. 정확한 읽기는 line range, event index, content hash를 사용합니다.
6. citation과 검색/읽기 이벤트는 usage ledger에 기록됩니다.
7. 세션 완료 시 `seal_session()`이 evidence를 재구축하고 Dreaming을 enqueue합니다.
8. Dreaming은 generation 검사를 통과한 patch를 note, index, Bootstrap에 적용합니다.

```mermaid
sequenceDiagram
    participant H as Host Harness
    participant M as Mneme
    participant W as Workspace
    participant D as Dreaming
    H->>M: start_session(scope_id)
    M->>W: load visible notes
    M-->>H: bounded Bootstrap
    H->>W: append evidence
    H->>M: search(query)
    M->>W: routes + visibility filters
    M-->>H: hits + citations
    H->>M: read(citation)
    M-->>H: exact source + content hash
    H->>M: seal_session()
    M->>W: rebuild evidence index
    M->>D: queue Dreaming job
    D->>W: snapshot + validate patch
    D->>W: commit notes and indexes
    D-->>M: generation update
```

## 📁 데이터 레이아웃

```text
<scope>/
├── notes/ topics/ wiki/ playbooks/ inbox/   # editable Markdown
├── MEMORY.md                                # compact navigation map
├── evidence/sessions/                       # append-only source evidence
├── archive/                                 # archived material
└── .meta/
    ├── memory.sqlite                        # metadata, lifecycle, FTS, usage
    ├── scope.lock                           # one writer per scope
    ├── revisions/<note-id>/000001.md        # note-body revisions
    └── dream-jobs/                          # Dreaming leases and jobs
```

Markdown과 evidence는 감사 가능한 영구 데이터이고 SQLite index는 재구축 가능한 파생물입니다. 절대 경로, `..`, backslash, symlink escape는 거부됩니다.

## 🔎 검색 파이프라인

| Route | 검색 대상 | 주요 용도 |
| --- | --- | --- |
| `memory_fts` | Markdown memory units | path, heading, 본문 lexical 검색 |
| `evidence_event_fts` | raw evidence event | 전체 session과 tool output 복원 |
| `evidence_element_fts` | accessibility/structured element | page, control, atomic fact |
| `semantic_memory` | memory vector | 동의어와 의미 검색 |
| `semantic_evidence` | evidence event vector | semantic event recall |
| `semantic_element` | element vector | 세밀한 UI와 구조화 recall |
| `memory_recent` | 명시적 시간 범위의 memory unit | memory 갱신 시각 기준 recall |
| `evidence_recent` | 명시적 시간 범위의 evidence event | event 시각 기준 recall |
| `memory_hierarchy` | Markdown heading 부모, 자식, 형제 | section 계층 확장 |
| `memory_graph` | link, backlink, 명시적 supersession | 관계 기반 후보 확장 |
| `evidence_hierarchy` | parent event와 atomic element | evidence 부모·형제 확장 |

route budget이 후보 수를 제한하고 lexical, semantic, temporal, hierarchy, graph 순위를 RRF로 융합합니다. 선택적 reranker는 RRF 이후 bounded top-N만 처리합니다. inactive, expired, 변경 후 미검증 record는 제외되며 선택 기능 failure는 diagnostic만 남기고 lexical route를 막지 않습니다. 각 `SearchHit`는 설명 가능한 route contribution, rerank score, relation provenance를 유지합니다.

```mermaid
flowchart LR
    Q["Query"] --> R["Candidate routes<br/>FTS · semantic · temporal · hierarchy · graph"]
    R --> F["RRF fusion"]
    F --> X{"Reranker enabled?"}
    X -->|yes| RR["Bounded top-N rerank"]
    X -->|no| S["Deterministic selection"]
    RR --> S
    S --> D["Visibility + source dedupe"]
    D --> N["Optional neighbor expansion"]
    N --> P["Page + diagnostics"]
```

## 🌙 Dreaming 트랜잭션

Dreaming은 두 단계입니다.

1. Stage A가 session evidence를 읽고 memory patch를 제안합니다.
2. Stage B가 base generation, note revision, evidence ref, lifecycle을 검증합니다.
3. engine은 scope lock과 snapshot 아래에서 create, update, supersede, delete를 하나의 transaction으로 적용합니다.
4. commit 후 영향받은 index를 재구축하고 generation 변경으로 오래된 Bootstrap과 cache를 무효화합니다.
5. per-scope lease가 중복 worker를 막고 timeout/crash는 stale patch 재적용 대신 repair로 전환합니다.

모델은 후보만 제안하며 상태 전이, 충돌 검사, 최종 commit은 결정적 코드가 담당합니다.

```mermaid
sequenceDiagram
    participant A as Stage A
    participant B as Stage B
    participant S as Snapshot + Store
    participant I as Indexes
    A->>S: read session evidence
    A->>B: candidate patch
    B->>S: verify generation, refs, lifecycle
    B->>S: capture rollback snapshot
    B->>S: apply patch in one transaction under scope lock
    S->>I: rebuild affected indexes
    I-->>B: new generation
    B-->>A: applied receipt or repair
```

## 🔌 Harness 계약

- 각 memory boundary에 안정적이고 재현 가능한 `scope_id`를 제공합니다.
- user request, turn, tool result, agent completion, error evidence를 기록합니다.
- Bootstrap을 낮은 권위의 배경으로 주입하고 현재 지시를 덮어쓰지 못하게 합니다.
- search, list, read, remember, forget 도구를 노출하고 write/delete 승인은 host가 담당합니다.
- `<mneme-memory-citation>`을 파싱해 usage를 기록하고 사용자 출력에서 block을 제거합니다.
- session 완료 시 `seal_session()`을 호출하고 background worker가 Dreaming을 drain합니다.
- route diagnostics, omitted notes, semantic degradation, generation conflict를 log에 남깁니다.

## 🔒 보안 경계

- workspace path는 하나의 scope 안으로 제한하고 symlink, `.meta`, evidence 쓰기를 거부합니다.
- 영구 텍스트는 API key, private key, JWT, 이메일, 일반 prompt injection을 scan합니다.
- 삭제는 lifecycle state를 먼저 commit하여 오래된 citation과 cache가 본문을 반환하지 못하게 합니다.
- sandbox, permission, tool approval은 Harness 책임이며 Mneme가 대체하지 않습니다.
- `MnemeCore.export()`, lifecycle audit, revision, Dreaming snapshot이 감사와 복구를 지원합니다.

## 🎯 왜 Mneme인가

### 결론보다 증거 먼저

편집 가능한 메모는 불변 원본 증거와 연결된 상태를 유지할 수 있습니다. 근거를 검사할 수 있는 상태에서 메모리를 발전시킬 수 있습니다.

### 메모리는 Harness와 독립적

Mneme는 자체 공개 API, Provider 전송, 저장 형식, 검색 파이프라인을 가집니다. Harness는 소비자이며 메모리 코어의 소유자가 아닙니다.

### 복구 가능한 설계

Markdown 노트, SQLite 인덱스, 라이프사이클, revision, tombstone, generation 검사, Dreaming snapshot을 통해 검사와 복구가 가능합니다.

## ✨ 제공 기능

- 사용자 요청, Agent 턴, 도구 결과, 호스트 관측을 위한 append-only evidence.
- revision, 라이프사이클, 우선순위, 유효기간, tombstone 메타데이터를 가진 Markdown 메모.
- 재구성 가능한 SQLite FTS와 선택적 의미 검색.
- 제한된 Bootstrap 컨텍스트와 정확한 줄 단위 읽기.
- memory citation과 검색/사용 계측.
- lease, retry, crash recovery를 갖춘 트랜잭션 Dreaming.
- Anthropic, Gemini, OpenAI-compatible, OpenAI Responses를 위한 독립 Mneme AI 계층.
- 결정적 release gate와 LongMemEval-V2 도구.

## 🚀 빠른 시작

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

## 🐍 Python API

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

## 🧩 메모리 모델

| 계층 | 역할 | 권위 |
| --- | --- | --- |
| Evidence | 세션, 도구, 외부 입력의 불변 관측 | 원본 소스 |
| Notes | revision과 라이프사이클을 가진 Markdown 메모리 | 해석된 메모리 |
| Indexes | FTS와 선택적 의미 검색 표현 | 재구성 가능한 파생물 |
| Bootstrap | 호스트 컨텍스트에 주입되는 예산 기반 메모리 맵 | 제한된 투영 |
| Dreaming | Evidence에서 Notes로의 트랜잭션 통합 | 감사된 변경 |

라이프사이클은 `active`, `stale`, `superseded`, `archived`, `deleted`입니다. hard delete는 generation을 증가시켜 오래된 투영과 검색 결과를 무효화합니다.

## 🧪 평가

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

## ⚠️ 현재 제한

- 검색은 lexical 우선이며 의미 검색은 embedding provider에 의존합니다.
- scope마다 SQLite 하나를 사용하며 주로 단일 writer에 최적화되어 있습니다.
- Dreaming 자동 트리거와 다중 note scope consolidation은 미완성입니다.
- `MEMORY.md`는 유지되지만 모든 호스트 Bootstrap에 아직 통합되지 않았습니다.
- 안전 스캔은 규칙 기반이며 완전한 policy engine이 아닙니다.
- 매우 큰 scope의 성능은 아직 체계적으로 benchmark되지 않았습니다.

## 📚 문서

| 문서 | 내용 |
| --- | --- |
| [설계](../design.md) | 아키텍처, 라이프사이클, 검색, Dreaming, 제약 |
| [평가 가이드](../../bench/README.md) | LongMemEval-V2 adapter와 분석 도구 |
| [InsightMem 노트](../insightmem.md) | 관련 메모리 시스템 연구 |
| [Resurface 노트](../resurface.md) | 검색 서비스 연구 |
| [연구 색인](../research/README.md) | Benchmark 증거와 설계 감사 |

## 🤝 기여

메모리 도메인 로직은 `mneme/`, Harness 동작은 adapter, benchmark 제어 흐름은 `bench/`에 둡니다. 계약을 변경할 때 라이프사이클, 영속성, 검색, 복구 테스트를 함께 추가해야 합니다.

## ⚖️ License

MIT
