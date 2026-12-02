<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**Evidenzbasiertes Langzeitgedächtnis für KI-Agenten.**

Mneme speichert, was ein Agent über Sessions hinweg behalten soll, und findet es später über Evidenz wieder. Es ist eine Memory-Runtime, nicht die Agent-Loop selbst.

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme gibt einem Agenten dauerhaftes Gedächtnis, ohne den Agenten selbst zu besitzen. Der Host-Harness steuert Turns, Tools, Berechtigungen, Kontextinjektion und Modellauswahl; Mneme besitzt den dauerhaften Zustand hinter diesen Entscheidungen.

## Architektur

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

Abhängigkeiten zeigen in eine Richtung:

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> Gradus or any concrete harness
```

## Warum Mneme

### Evidenz vor Annahme

Jede bearbeitbare Notiz kann mit unveränderlicher Quellenevidenz verbunden bleiben. Das Gedächtnis kann sich weiterentwickeln, während die Quellen prüfbar bleiben.

### Gedächtnis überlebt den Harness

Mneme besitzt seine öffentliche API, Provider-Transport, Speicherformat und Retrieval-Pipeline. Gradus ist ein Konsument, nicht der Eigentümer des Memory-Kerns.

### Konstruktiv wiederherstellbar

Markdown-Notizen, SQLite-Indizes, Lifecycle-Zustände, Revisionen, Tombstones, Generation-Prüfungen und Dreaming-Snapshots machen das System prüfbar und wiederherstellbar.

## Funktionsumfang

- Append-only Evidence für Anfragen, Agent-Turns, Tool-Ergebnisse und Host-Beobachtungen.
- Markdown-Notizen mit Revision, Lifecycle, Priorität, Gültigkeit und Tombstone-Metadaten.
- Wiederaufbaubare SQLite-FTS-Indizes und optionale semantische Suche.
- Begrenzter Bootstrap-Kontext und exakte zeilenbasierte Lesezugriffe.
- Memory-Citations sowie Retrieval- und Nutzungsmessung.
- Transaktionales Dreaming mit Leases, Retries und Crash-Recovery.
- Unabhängige Mneme-AI-Schicht für Anthropic, Gemini, OpenAI-kompatible und OpenAI-Responses-Endpunkte.
- Deterministisches Release-Gate und LongMemEval-V2-Tooling.

## Schnellstart

Mneme benötigt Python 3.13 oder neuer.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

Aus einem anderen Projekt installieren:

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

Dauerhafte Notiz erstellen und indexieren:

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

## Python-API

Zentrale öffentliche Einstiegspunkte:

- `ScopeWorkspace` und `scope_directory()`
- `MemoryStore`
- `MemoryIndex` und `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService` und `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

Ein Host kann die unteren Services kombinieren oder die `MnemeCore`-Fassade verwenden.

## Speichermodell

| Ebene | Zweck | Autorität |
| --- | --- | --- |
| Evidence | Unveränderliche Beobachtungen aus Sessions, Tools und Importen | Primärquelle |
| Notes | Markdown-Gedächtnis mit Revisionen und Lifecycle | Interpretiertes Gedächtnis |
| Indexes | FTS- und optionale semantische Repräsentationen | Wiederaufbaubare Ableitung |
| Bootstrap | Budgetierte Gedächtniskarte für den Host-Kontext | Begrenzte Projektion |
| Dreaming | Transaktionale Konsolidierung von Evidence in Notes | Auditierte Änderung |

Lifecycle-Zustände sind `active`, `stale`, `superseded`, `archived` und `deleted`. Hard Delete erhöht generation, damit alte Projektionen und Suchergebnisse ungültig werden.

## Evaluierung

Deterministisches Release-Gate ausführen:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

Strukturierten Bericht direkt prüfen:

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

Das Gate prüft Active-Note-Retrieval, Stale/Deleted-Ausschluss, Scope-Isolation, Evidence-Suche und Bootstrap-Priorität.

LongMemEval-V2-Adapter, Routenanalyse, parallele Ausführung und Release-Manifeste liegen unter [`bench/`](../../bench/README.md). Sie laufen gegen einen externen Benchmark-Checkout und gehören nicht zum Memory-Kern.

Lokales Ergebnis des ersten eigenständigen Snapshots:

```text
173 passed, 1 skipped
```

## Gradus-Integration

Mneme wurde harness-neutral aus Gradus extrahiert. Die Abhängigkeit ist:

```text
Gradus -> Mneme
```

Gradus besitzt den Adapter: Evidence-Erfassung, Memory-Tools, Kontextinjektion, Web-UI, Berechtigungen und Freigaben. Mneme besitzt Speicherung, Retrieval, Lifecycle, Citations und Dreaming.

## Aktuelle Grenzen

- Retrieval ist lexikalisch geprägt; semantische Suche hängt von einem Embedding-Provider ab.
- Jeder Scope nutzt eine SQLite-Datenbank und ist auf einen Writer optimiert.
- Automatischer Dreaming-Trigger und Multi-Note-Scope-Consolidation sind unvollständig.
- `MEMORY.md` wird gepflegt, ist aber noch nicht in jedem Host-Bootstrap enthalten.
- Security-Scanning ist regelbasiert, keine vollständige Policy-Engine.
- Performance bei sehr großen Scopes benötigt noch systematische Benchmarks.

## Dokumentation

| Dokument | Inhalt |
| --- | --- |
| [Design](../design.md) | Architektur, Lifecycle, Retrieval, Dreaming und Grenzen |
| [Benchmark-Leitfaden](../../bench/README.md) | LongMemEval-V2-Adapter und Analysewerkzeuge |
| [InsightMem-Notizen](../insightmem.md) | Verwandte Memory-Systemforschung |
| [Resurface-Notizen](../resurface.md) | Forschung zu Retrieval-Services |
| [Forschungsindex](../research/README.md) | Benchmark-Evidenz und Design-Audits |

## Mitwirken

Logik der Memory-Domäne gehört in `mneme/`, Harness-Verhalten in Adapter und Benchmark-Steuerung in `bench/`. Änderungen an diesen Verträgen sollten Tests für Lifecycle, Persistenz, Retrieval und Recovery enthalten.

## License

MIT
