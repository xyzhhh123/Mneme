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

## 🧱 Architektur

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

Mneme -X-> jeder konkrete Harness
```

## 🔄 Lifecycle des Gedächtnisses

1. Der Host wählt eine stabile Scope-ID für global, Projekt oder Thread.
2. Beim Sessionstart baut Mneme einen begrenzten Bootstrap aus aktiven, nicht abgelaufenen und verifizierten Notizen.
3. Der Host speichert Anfragen, Agent-Turns und Tool-Ergebnisse als append-only Evidence.
4. Abfragen routen zwischen Memory und Evidence und liefern nur sichtbare Quellen.
5. Exakte Reads nutzen Zeilenbereiche, Event-Index und Content-Hash.
6. Citations sowie Retrieval- und Read-Events gelangen in das Usage-Ledger.
7. Bei Sessionende ruft der Host `seal_session()` auf, um Evidence neu zu bauen und Dreaming einzureihen.
8. Dreaming wendet einen generation-geprüften Patch auf Notizen, Indexe und Bootstrap an.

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

## 📁 Datenlayout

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

Markdown und Evidence sind dauerhafte auditierbare Daten; SQLite-Indizes sind wiederaufbaubare Ableitungen. Absolute Pfade, `..`, Backslashes und Symlink-Escapes werden abgelehnt.

## 🔎 Retrieval-Pipeline

| Route | Sucht | Hauptnutzung |
| --- | --- | --- |
| `memory_fts` | Markdown-Memory-Units | Lexikalische Suche nach Pfad, Überschrift und Text |
| `evidence_event_fts` | Roh-Evidence-Events | Vollständige Session- und Tool-Ausgaben wiederherstellen |
| `evidence_element_fts` | Accessibility-/Strukturelemente | Seiten, Controls und atomare Fakten |
| `semantic_memory` | Memory-Vektoren | Semantischer und synonymbasierter Recall |
| `semantic_evidence` | Evidence-Event-Vektoren | Semantischer Event-Recall |
| `semantic_element` | Element-Vektoren | Feingranularer UI- und Struktur-Recall |
| `memory_recent` | Memory-Units in einem expliziten Zeitfenster | Recall nach Memory-Aktualisierungszeit |
| `evidence_recent` | Evidence-Events in einem expliziten Zeitfenster | Recall nach Event-Zeit |
| `memory_hierarchy` | Eltern, Kinder und Geschwister von Markdown-Headings | Expansion auf Abschnittsebene |
| `memory_graph` | Links, Backlinks und explizite Supersession | Relationsbasierte Expansion |
| `evidence_hierarchy` | Parent-Events und atomare Elemente | Evidence-Expansion für Eltern und Geschwister |

Route-Budgets begrenzen Kandidaten; lexikalische, semantische, zeitliche, hierarchische und Graph-Rankings werden per RRF fusioniert; ein optionaler Reranker verarbeitet nur ein begrenztes Top-N nach RRF. Filter entfernen inaktive, abgelaufene und geänderte-unverifizierte Datensätze; optionale Fehler erzeugen Diagnostik ohne den lexikalischen Pfad zu blockieren. Jeder `SearchHit` behält Route-Beiträge, Rerank-Scores und Relationsherkunft.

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

## 🌙 Dreaming-Transaktionen

Dreaming hat zwei Stufen:

1. Stage A liest Evidence einer Session und schlägt einen Memory-Patch vor.
2. Stage B prüft Base Generation, Revisionen, Evidence-Refs und Lifecycle.
3. Die Engine nimmt einen Scope-Lock, erstellt einen Snapshot und wendet Creates, Updates, Supersessions und Deletes in einer Transaktion an.
4. Nach dem Commit werden betroffene Indizes neu gebaut; Generation-Änderungen invalidieren alten Bootstrap und Caches.
5. Ein Lease pro Scope verhindert doppelte Worker; Timeout oder Crash überführt laufende Jobs in Reparatur statt alte Patches erneut anzuwenden.

Das Modell schlägt Kandidaten vor. Deterministischer Code kontrolliert Übergänge, Konflikte und den finalen Commit.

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

## 🔌 Harness-Vertrag

- Für jede Memory-Grenze eine stabile, reproduzierbare `scope_id` bereitstellen.
- User Request, Turn, Tool Result, Agent Completion und Error Evidence erfassen.
- Bootstrap als Hintergrund mit niedriger Autorität injizieren, der aktuelle Anweisungen nicht ersetzt.
- Search, List, Read, Remember und Forget bereitstellen; Write/Delete-Freigabe bleibt beim Host.
- `<mneme-memory-citation>` parsen, Usage erfassen und den Block aus sichtbarer Ausgabe entfernen.
- Am Sessionende `seal_session()` aufrufen; ein Background-Worker drainiert Dreaming.
- Route Diagnostics, ausgelassene Notizen, semantische Degradation und Generation-Konflikte protokollieren.

## 🔒 Sicherheitsgrenzen

- Workspace-Pfade bleiben in einem Scope; Symlinks, `.meta` und Evidence-Schreibzugriffe werden abgelehnt.
- Persistenter Text wird auf API Keys, private Keys, JWTs, E-Mails und übliche Prompt-Injection geprüft.
- Löschen committet zuerst den Lifecycle; alte Citations und Caches können keinen Inhalt mehr liefern.
- Sandbox, Berechtigungen und Tool-Freigaben bleiben Harness-Aufgaben; Mneme ersetzt sie nicht.
- `MnemeCore.export()`, Lifecycle-Audit, Revisionen und Dreaming-Snapshots unterstützen Prüfung und Recovery.

## 🎯 Warum Mneme

### Evidenz vor Annahme

Jede bearbeitbare Notiz kann mit unveränderlicher Quellenevidenz verbunden bleiben. Das Gedächtnis kann sich weiterentwickeln, während die Quellen prüfbar bleiben.

### Gedächtnis überlebt den Harness

Mneme besitzt seine öffentliche API, Provider-Transport, Speicherformat und Retrieval-Pipeline. Der Harness ist ein Konsument, nicht der Eigentümer des Memory-Kerns.

### Konstruktiv wiederherstellbar

Markdown-Notizen, SQLite-Indizes, Lifecycle-Zustände, Revisionen, Tombstones, Generation-Prüfungen und Dreaming-Snapshots machen das System prüfbar und wiederherstellbar.

## ✨ Funktionsumfang

- Append-only Evidence für Anfragen, Agent-Turns, Tool-Ergebnisse und Host-Beobachtungen.
- Markdown-Notizen mit Revision, Lifecycle, Priorität, Gültigkeit und Tombstone-Metadaten.
- Wiederaufbaubare SQLite-FTS-Indizes und optionale semantische Suche.
- Begrenzter Bootstrap-Kontext und exakte zeilenbasierte Lesezugriffe.
- Memory-Citations sowie Retrieval- und Nutzungsmessung.
- Transaktionales Dreaming mit Leases, Retries und Crash-Recovery.
- Unabhängige Mneme-AI-Schicht für Anthropic, Gemini, OpenAI-kompatible und OpenAI-Responses-Endpunkte.
- Deterministisches Release-Gate und LongMemEval-V2-Tooling.

## 🚀 Schnellstart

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

## 🐍 Python-API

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

## 🧩 Speichermodell

| Ebene | Zweck | Autorität |
| --- | --- | --- |
| Evidence | Unveränderliche Beobachtungen aus Sessions, Tools und Importen | Primärquelle |
| Notes | Markdown-Gedächtnis mit Revisionen und Lifecycle | Interpretiertes Gedächtnis |
| Indexes | FTS- und optionale semantische Repräsentationen | Wiederaufbaubare Ableitung |
| Bootstrap | Budgetierte Gedächtniskarte für den Host-Kontext | Begrenzte Projektion |
| Dreaming | Transaktionale Konsolidierung von Evidence in Notes | Auditierte Änderung |

Lifecycle-Zustände sind `active`, `stale`, `superseded`, `archived` und `deleted`. Hard Delete erhöht generation, damit alte Projektionen und Suchergebnisse ungültig werden.

## 🧪 Evaluierung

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

## ⚠️ Aktuelle Grenzen

- Retrieval ist lexikalisch geprägt; semantische Suche hängt von einem Embedding-Provider ab.
- Jeder Scope nutzt eine SQLite-Datenbank und ist auf einen Writer optimiert.
- Automatischer Dreaming-Trigger und Multi-Note-Scope-Consolidation sind unvollständig.
- `MEMORY.md` wird gepflegt, ist aber noch nicht in jedem Host-Bootstrap enthalten.
- Security-Scanning ist regelbasiert, keine vollständige Policy-Engine.
- Performance bei sehr großen Scopes benötigt noch systematische Benchmarks.

## 📚 Dokumentation

| Dokument | Inhalt |
| --- | --- |
| [Design](../design.md) | Architektur, Lifecycle, Retrieval, Dreaming und Grenzen |
| [Benchmark-Leitfaden](../../bench/README.md) | LongMemEval-V2-Adapter und Analysewerkzeuge |
| [InsightMem-Notizen](../insightmem.md) | Verwandte Memory-Systemforschung |
| [Resurface-Notizen](../resurface.md) | Forschung zu Retrieval-Services |
| [Forschungsindex](../research/README.md) | Benchmark-Evidenz und Design-Audits |

## 🤝 Mitwirken

Logik der Memory-Domäne gehört in `mneme/`, Harness-Verhalten in Adapter und Benchmark-Steuerung in `bench/`. Änderungen an diesen Verträgen sollten Tests für Lifecycle, Persistenz, Retrieval und Recovery enthalten.

## ⚖️ License

MIT
