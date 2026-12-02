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

## Arquitectura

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

Mneme -X-> Gradus or any concrete harness
```

## Por qué Mneme

### Evidencia antes que creencia

Cada nota editable puede permanecer vinculada a evidencia original inmutable. La memoria puede evolucionar mientras las fuentes que la justifican siguen siendo inspeccionables.

### La memoria sobrevive al harness

Mneme posee su API pública, transporte de proveedores, formato de almacenamiento y pipeline de recuperación. Gradus es un consumidor, no el propietario del núcleo de memoria.

### Recuperable por diseño

Las notas Markdown, índices SQLite, estados de ciclo de vida, revisiones, tombstones, comprobaciones de generation y snapshots de Dreaming hacen que el sistema sea auditable y recuperable.

## Qué proporciona

- Evidence append-only para solicitudes, turnos del agente, resultados de herramientas y observaciones del host.
- Notas Markdown con revisión, ciclo de vida, prioridad, validez y metadatos tombstone.
- Índices SQLite FTS reconstruibles y búsqueda semántica opcional.
- Contexto Bootstrap limitado y lecturas exactas por línea.
- Citas de memoria y contabilidad de recuperación y uso.
- Dreaming transaccional con leases, reintentos y recuperación tras fallos.
- Una capa Mneme AI independiente para Anthropic, Gemini, OpenAI-compatible y OpenAI Responses.
- Evaluación determinista de release gate y herramientas LongMemEval-V2.

## Inicio rápido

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

## API de Python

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

## Modelo de memoria

| Capa | Propósito | Autoridad |
| --- | --- | --- |
| Evidence | Observaciones inmutables de sesión, herramientas e importaciones | Fuente primaria |
| Notes | Memoria Markdown con revisiones y ciclo de vida | Memoria interpretada |
| Indexes | Representaciones FTS y semánticas opcionales | Derivado reconstruible |
| Bootstrap | Mapa de memoria presupuestado para el contexto del host | Proyección limitada |
| Dreaming | Consolidación transaccional de Evidence en Notes | Mutación auditada |

Los estados incluyen `active`, `stale`, `superseded`, `archived` y `deleted`. El borrado duro incrementa generation para invalidar proyecciones y resultados antiguos.

## Evaluación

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

## Integración con Gradus

Mneme se extrajo de Gradus manteniéndose neutral respecto al harness. La dependencia es:

```text
Gradus -> Mneme
```

Gradus posee el adaptador: captura de evidence, herramientas de memoria, inyección de contexto, Web UI, permisos y aprobaciones. Mneme posee almacenamiento, recuperación, ciclo de vida, citas y Dreaming.

## Límites actuales

- La recuperación prioriza léxico; la búsqueda semántica depende de un proveedor de embeddings.
- Cada scope usa una base SQLite y está optimizado para un escritor.
- El disparo automático de Dreaming y la consolidación multi-note están incompletos.
- `MEMORY.md` se mantiene, pero aún no forma parte de todos los Bootstrap.
- El escaneo de seguridad se basa en reglas, no es un motor de políticas completo.
- El rendimiento con scopes muy grandes aún necesita benchmarks sistemáticos.

## Documentación

| Documento | Contenido |
| --- | --- |
| [Diseño](../design.md) | Arquitectura, ciclo de vida, recuperación, Dreaming y restricciones |
| [Guía de benchmarks](../../bench/README.md) | Adaptadores LongMemEval-V2 y análisis |
| [Notas InsightMem](../insightmem.md) | Investigación relacionada con memoria |
| [Notas Resurface](../resurface.md) | Investigación sobre servicios de recuperación |
| [Índice de investigación](../research/README.md) | Evidencia de benchmark y auditorías de diseño |

## Contribución

La lógica del dominio de memoria vive en `mneme/`, el comportamiento del harness en los adaptadores y el control de benchmarks en `bench/`. Los cambios de contrato deben incluir pruebas de ciclo de vida, persistencia, recuperación y recuperación tras fallos.

## License

MIT
