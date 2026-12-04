<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**Memoria a largo plazo basada en evidencia para agentes de IA.**

Mneme guarda lo que un agente debe recordar entre sesiones y después lo encuentra mediante evidencia. Es un runtime de memoria, no el bucle del agente.

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme proporciona memoria duradera a un agente sin poseer el agente. El harness anfitrión controla turnos, herramientas, permisos, inyección de contexto y selección de modelo; Mneme controla el estado duradero detrás de esas decisiones.

## 🧱 Arquitectura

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

Las dependencias apuntan en una sola dirección:

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> cualquier harness concreto
```

## 🔄 Ciclo de vida de la memoria

1. El host elige un scope id estable global, de proyecto o de hilo.
2. Al iniciar la sesión, Mneme construye un Bootstrap limitado desde notas activas, no expiradas y verificadas.
3. El host registra solicitudes, turnos del agente y resultados de herramientas como evidence append-only.
4. Las consultas enrutan entre memory y evidence y solo devuelven fuentes visibles.
5. Las lecturas exactas usan rangos de línea, event index y content hash.
6. Las citas y eventos de lectura/recuperación entran en el ledger de uso.
7. Al terminar la sesión, el host llama `seal_session()` para reconstruir evidence y encolar Dreaming.
8. Dreaming aplica un patch comprobado por generation a notas, índices y Bootstrap.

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

## 📁 Distribución de datos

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

Markdown y evidence son datos duraderos auditables; los índices SQLite son derivados reconstruibles. Se rechazan rutas absolutas, `..`, backslashes y escapes por symlink.

## 🔎 Pipeline de recuperación

| Ruta | Busca | Uso principal |
| --- | --- | --- |
| `memory_fts` | Unidades de memoria Markdown | Búsqueda léxica de ruta, encabezado y cuerpo |
| `evidence_event_fts` | Eventos de evidence brutos | Recuperar sesión completa y salida de herramientas |
| `evidence_element_fts` | Elementos accesibles/estructurados | Páginas, controles y hechos atómicos |
| `semantic_memory` | Vectores de memoria | Recuerdo semántico y sinónimos |
| `semantic_evidence` | Vectores de eventos | Recuerdo semántico de eventos |
| `semantic_element` | Vectores de elementos | Recuperación fina de UI y datos estructurados |
| `memory_recent` | Unidades de memoria en una ventana explícita | Recuerdo por hora de actualización |
| `evidence_recent` | Eventos de evidence en una ventana explícita | Recuerdo por hora del evento |
| `memory_hierarchy` | Padres, hijos y hermanos de encabezados Markdown | Expansión por secciones |
| `memory_graph` | Enlaces, backlinks y supersesión explícita | Expansión por relaciones |
| `evidence_hierarchy` | Eventos padre y elementos atómicos | Expansión padre y hermanos de evidence |

Los route budgets limitan candidatos y las clasificaciones lexical, semántica, temporal, jerárquica y de grafo se fusionan con RRF; un reranker opcional solo procesa un top-N acotado después de RRF. Los filtros excluyen registros inactivos, expirados y modificados sin verificar; un fallo opcional genera diagnóstico sin bloquear lexical. Cada `SearchHit` conserva contribuciones de ruta, puntuaciones de rerank y procedencia de relaciones.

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

## 🌙 Transacciones Dreaming

Dreaming tiene dos etapas:

1. Stage A lee la evidence de una sesión y propone un patch de memoria.
2. Stage B valida base generation, revisiones, evidence refs y ciclo de vida.
3. El engine toma un scope lock, captura snapshot y aplica creates, updates, supersessions y deletes en una transacción.
4. Al confirmar, reconstruye índices afectados; el cambio de generation invalida Bootstrap y cachés antiguas.
5. Un lease por scope evita workers duplicados; timeout o crash convierte trabajos running en repairs en vez de repetir patches obsoletos.

El modelo propone candidatos. El código determinista controla transiciones, conflictos y commit final.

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

## 🔌 Contrato del harness

- Proporcionar un `scope_id` estable y reproducible por límite de memoria.
- Capturar user request, turn, tool result, agent completion y error evidence.
- Inyectar Bootstrap como contexto de baja autoridad que no sustituye instrucciones actuales.
- Exponer herramientas search, list, read, remember y forget; el host aprueba writes/deletes.
- Parsear `<mneme-memory-citation>`, registrar usage y eliminar el bloque de la salida visible.
- Llamar `seal_session()` al terminar; un worker en segundo plano drena Dreaming.
- Registrar route diagnostics, notas omitidas, degradación semántica y conflictos de generation.

## 🔒 Límites de seguridad

- Las rutas quedan dentro de un scope; se rechazan symlinks, `.meta` y escrituras en evidence.
- El texto persistente se escanea en busca de claves, JWT, emails e inyecciones comunes.
- El borrado confirma primero el lifecycle; citas y cachés antiguas no pueden seguir devolviendo contenido.
- Sandbox, permisos y aprobación de herramientas pertenecen al harness; Mneme no los sustituye.
- `MnemeCore.export()`, lifecycle audit, revisión y snapshots Dreaming permiten auditar y recuperar.

## 🎯 Por qué Mneme

### Evidencia antes que creencia

Cada nota editable puede permanecer vinculada a evidencia original inmutable. La memoria puede evolucionar mientras las fuentes que la justifican siguen siendo inspeccionables.

### La memoria sobrevive al harness

Mneme posee su API pública, transporte de proveedores, formato de almacenamiento y pipeline de recuperación. El harness es un consumidor, no el propietario del núcleo de memoria.

### Recuperable por diseño

Las notas Markdown, índices SQLite, estados de ciclo de vida, revisiones, tombstones, comprobaciones de generation y snapshots de Dreaming hacen que el sistema sea auditable y recuperable.

## ✨ Qué proporciona

- Evidence append-only para solicitudes, turnos del agente, resultados de herramientas y observaciones del host.
- Notas Markdown con revisión, ciclo de vida, prioridad, validez y metadatos tombstone.
- Índices SQLite FTS reconstruibles y búsqueda semántica opcional.
- Contexto Bootstrap limitado y lecturas exactas por línea.
- Citas de memoria y contabilidad de recuperación y uso.
- Dreaming transaccional con leases, reintentos y recuperación tras fallos.
- Una capa Mneme AI independiente para Anthropic, Gemini, OpenAI-compatible y OpenAI Responses.
- Evaluación determinista de release gate y herramientas LongMemEval-V2.

## 🚀 Inicio rápido

Mneme requiere Python 3.13 o superior.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

Instalación desde otro proyecto:

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

Crear e indexar una nota duradera:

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

## 🐍 API de Python

Puntos de entrada públicos principales:

- `ScopeWorkspace` y `scope_directory()`
- `MemoryStore`
- `MemoryIndex` y `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService` y `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

El host puede componer los servicios de bajo nivel o usar la fachada `MnemeCore`.

## 🧩 Modelo de memoria

| Capa | Propósito | Autoridad |
| --- | --- | --- |
| Evidence | Observaciones inmutables de sesión, herramientas e importaciones | Fuente primaria |
| Notes | Memoria Markdown con revisiones y ciclo de vida | Memoria interpretada |
| Indexes | Representaciones FTS y semánticas opcionales | Derivado reconstruible |
| Bootstrap | Mapa de memoria presupuestado para el contexto del host | Proyección limitada |
| Dreaming | Consolidación transaccional de Evidence en Notes | Mutación auditada |

Los estados incluyen `active`, `stale`, `superseded`, `archived` y `deleted`. El borrado duro incrementa generation para invalidar proyecciones y resultados antiguos.

## 🧪 Evaluación

Ejecutar el release gate determinista:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

Inspeccionar el informe estructurado:

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

La puerta cubre recuperación de notas activas, exclusión stale/deleted, aislamiento de scope, búsqueda de evidence y prioridad de Bootstrap.

Los adaptadores LongMemEval-V2, análisis de rutas, ejecución paralela y manifiestos de release están en [`bench/`](../../bench/README.md). Se ejecutan contra un checkout externo y no entran en el núcleo.

Resultado local de la instantánea independiente inicial:

```text
173 passed, 1 skipped
```

## ⚠️ Límites actuales

- La recuperación prioriza léxico; la búsqueda semántica depende de un proveedor de embeddings.
- Cada scope usa una base SQLite y está optimizado para un escritor.
- El disparo automático de Dreaming y la consolidación multi-note están incompletos.
- `MEMORY.md` se mantiene, pero aún no forma parte de todos los Bootstrap.
- El escaneo de seguridad se basa en reglas, no es un motor de políticas completo.
- El rendimiento con scopes muy grandes aún necesita benchmarks sistemáticos.

## 📚 Documentación

| Documento | Contenido |
| --- | --- |
| [Diseño](../design.md) | Arquitectura, ciclo de vida, recuperación, Dreaming y restricciones |
| [Guía de benchmarks](../../bench/README.md) | Adaptadores LongMemEval-V2 y análisis |
| [Notas InsightMem](../insightmem.md) | Investigación relacionada con memoria |
| [Notas Resurface](../resurface.md) | Investigación sobre servicios de recuperación |
| [Índice de investigación](../research/README.md) | Evidencia de benchmark y auditorías de diseño |

## 🤝 Contribución

La lógica del dominio de memoria vive en `mneme/`, el comportamiento del harness en los adaptadores y el control de benchmarks en `bench/`. Los cambios de contrato deben incluir pruebas de ciclo de vida, persistencia, recuperación y recuperación tras fallos.

## ⚖️ License

MIT
