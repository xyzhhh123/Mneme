<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**Mémoire à long terme fondée sur les preuves pour les agents IA.**

Mneme conserve ce qu'un agent doit retenir entre les sessions, puis le retrouve à partir des preuves. C'est un runtime de mémoire, pas la boucle de l'agent.

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme fournit une mémoire durable à un agent sans posséder l'agent. Le harness hôte gère les tours, outils, permissions, l'injection de contexte et le choix du modèle ; Mneme gère l'état durable derrière ces décisions.

## 🧱 Architecture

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

Les dépendances vont dans une seule direction :

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> tout harness concret
```

## 🔄 Cycle de vie de la mémoire

1. Le host choisit un scope id stable global, projet ou thread.
2. Au démarrage, Mneme construit un Bootstrap borné depuis les notes actives, non expirées et vérifiées.
3. Le host enregistre requêtes, tours de l'agent et résultats d'outils comme evidence append-only.
4. Les requêtes routent entre memory et evidence et ne renvoient que les sources visibles.
5. Les lectures exactes utilisent plages de lignes, event index et content hash.
6. Les citations et événements de lecture/récupération entrent dans le ledger d'usage.
7. À la fin de session, le host appelle `seal_session()` pour reconstruire evidence et enfiler Dreaming.
8. Dreaming applique un patch contrôlé par generation aux notes, index et Bootstrap.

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

## 📁 Disposition des données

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

Markdown et evidence sont des données durables auditables ; les index SQLite sont des dérivés reconstruisibles. Les chemins absolus, `..`, backslashes et échappements symlink sont refusés.

## 🔎 Pipeline de récupération

| Route | Recherche | Usage principal |
| --- | --- | --- |
| `memory_fts` | Unités de mémoire Markdown | Recherche lexicale de chemin, titre et corps |
| `evidence_event_fts` | Événements evidence bruts | Récupérer session complète et sortie d'outils |
| `evidence_element_fts` | Éléments accessibles/structurés | Pages, contrôles et faits atomiques |
| `semantic_memory` | Vecteurs mémoire | Rappel sémantique et synonymes |
| `semantic_evidence` | Vecteurs d'événements | Rappel sémantique d'événements |
| `semantic_element` | Vecteurs d'éléments | Rappel fin d'UI et de données structurées |
| `memory_recent` | Unités mémoire dans une fenêtre explicite | Rappel par heure de mise à jour |
| `evidence_recent` | Événements evidence dans une fenêtre explicite | Rappel par heure d'événement |
| `memory_hierarchy` | Parents, enfants et frères des titres Markdown | Expansion par section |
| `memory_graph` | Liens, backlinks et supersession explicite | Expansion par relations |
| `evidence_hierarchy` | Événements parents et éléments atomiques | Expansion parente et frère d'evidence |

Les route budgets bornent les candidats et les classements lexical, sémantique, temporel, hiérarchique et de graphe sont fusionnés par RRF ; un reranker optionnel ne traite qu'un top-N borné après RRF. Les filtres excluent les enregistrements inactifs, expirés ou modifiés sans vérification ; un échec optionnel produit un diagnostic sans bloquer lexical. Chaque `SearchHit` conserve ses contributions de route, scores de rerank et provenance de relation.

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

## 🌙 Transactions Dreaming

Dreaming possède deux étapes :

1. Stage A lit l'evidence d'une session et propose un patch mémoire.
2. Stage B valide base generation, révisions, evidence refs et cycle de vie.
3. L'engine prend un scope lock, capture un snapshot et applique creates, updates, supersessions et deletes en une transaction.
4. Après commit, il reconstruit les index affectés ; un changement de generation invalide Bootstrap et caches.
5. Un lease par scope évite les workers doubles ; timeout ou crash transforme les jobs running en repairs au lieu de rejouer un patch obsolète.

Le modèle propose des candidats. Le code déterministe gère transitions, conflits et commit final.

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

## 🔌 Contrat du harness

- Fournir un `scope_id` stable et reproductible par frontière mémoire.
- Capturer user request, turn, tool result, agent completion et error evidence.
- Injecter Bootstrap comme contexte de faible autorité, sans remplacer les instructions courantes.
- Exposer search, list, read, remember et forget ; le host approuve writes et deletes.
- Parser `<mneme-memory-citation>`, enregistrer l'usage et retirer le bloc de la sortie visible.
- Appeler `seal_session()` à la fin ; un worker en arrière-plan draine Dreaming.
- Journaliser route diagnostics, notes omises, dégradation sémantique et conflits de generation.

## 🔒 Limites de sécurité

- Les chemins restent dans un scope ; symlinks, `.meta` et écritures evidence sont rejetés.
- Le texte persistant est analysé pour clés API, clés privées, JWT, emails et injections courantes.
- La suppression valide d'abord le lifecycle ; anciennes citations et caches ne peuvent plus renvoyer le contenu.
- Sandbox, permissions et approbation d'outils restent au harness ; Mneme ne les remplace pas.
- `MnemeCore.export()`, lifecycle audit, révisions et snapshots Dreaming permettent audit et récupération.

## 🎯 Pourquoi Mneme

### La preuve avant la croyance

Chaque note modifiable peut rester liée à une preuve source immuable. La mémoire évolue tandis que les sources qui la justifient restent inspectables.

### La mémoire survit au harness

Mneme possède son API publique, son transport de fournisseurs, son format de stockage et son pipeline de recherche. Le harness est un consommateur, pas le propriétaire du cœur mémoire.

### Récupérable par construction

Notes Markdown, index SQLite, cycle de vie, révisions, tombstones, contrôles de generation et snapshots Dreaming rendent le système auditable et récupérable.

## ✨ Fonctionnalités

- Evidence append-only pour requêtes, tours de l'agent, résultats d'outils et observations du host.
- Notes Markdown avec révision, cycle de vie, priorité, validité et métadonnées tombstone.
- Index SQLite FTS reconstruisibles et recherche sémantique optionnelle.
- Contexte Bootstrap borné et lectures exactes par ligne.
- Citations mémoire et comptabilité de recherche et d'utilisation.
- Dreaming transactionnel avec leases, retries et récupération après panne.
- Couche Mneme AI indépendante pour Anthropic, Gemini, OpenAI-compatible et OpenAI Responses.
- Évaluation déterministe release gate et outils LongMemEval-V2.

## 🚀 Démarrage rapide

Mneme nécessite Python 3.13 ou plus récent.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

Installer depuis un autre projet :

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

Créer et indexer une note durable :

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

## 🐍 API Python

Points d'entrée publics principaux :

- `ScopeWorkspace` et `scope_directory()`
- `MemoryStore`
- `MemoryIndex` et `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService` et `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

Le host peut composer les services ou utiliser la façade `MnemeCore`.

## 🧩 Modèle de mémoire

| Couche | Rôle | Autorité |
| --- | --- | --- |
| Evidence | Observations immuables des sessions, outils et imports | Source primaire |
| Notes | Mémoire Markdown avec révisions et cycle de vie | Mémoire interprétée |
| Indexes | Représentations FTS et sémantiques optionnelles | Dérivé reconstruisible |
| Bootstrap | Carte mémoire budgétée injectée dans le contexte | Projection bornée |
| Dreaming | Consolidation transactionnelle d'Evidence vers Notes | Mutation auditée |

Les états incluent `active`, `stale`, `superseded`, `archived` et `deleted`. Une suppression dure incrémente generation afin d'invalider les projections et résultats obsolètes.

## 🧪 Évaluation

Exécuter le release gate déterministe :

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

Inspecter directement le rapport structuré :

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

Le gate couvre la recherche de notes actives, l'exclusion stale/deleted, l'isolation des scopes, la recherche d'evidence et la priorité Bootstrap.

Les adaptateurs LongMemEval-V2, l'analyse de routes, l'exécution parallèle et les manifests de release vivent dans [`bench/`](../../bench/README.md). Ils s'exécutent sur un checkout externe et n'entrent pas dans le cœur.

Résultat local du premier snapshot autonome :

```text
173 passed, 1 skipped
```

## ⚠️ Limites actuelles

- La recherche privilégie le lexical ; la recherche sémantique dépend d'un fournisseur d'embeddings.
- Chaque scope utilise une base SQLite et privilégie un seul writer.
- Le déclenchement automatique de Dreaming et la consolidation multi-note sont incomplets.
- `MEMORY.md` est maintenu, mais pas encore intégré à tous les Bootstrap.
- Le scan de sécurité repose sur des règles, pas sur un moteur de politiques complet.
- Les performances sur de très grands scopes demandent encore des benchmarks.

## 📚 Documentation

| Document | Contenu |
| --- | --- |
| [Design](../design.md) | Architecture, cycle de vie, recherche, Dreaming et contraintes |
| [Guide benchmark](../../bench/README.md) | Adaptateurs LongMemEval-V2 et outils d'analyse |
| [Notes InsightMem](../insightmem.md) | Recherche liée aux systèmes de mémoire |
| [Notes Resurface](../resurface.md) | Recherche sur les services de récupération |
| [Index de recherche](../research/README.md) | Preuves benchmark et audits de design |

## 🤝 Contribution

La logique du domaine mémoire vit dans `mneme/`, le comportement du harness dans les adaptateurs et le contrôle des benchmarks dans `bench/`. Toute modification de contrat doit inclure des tests de cycle de vie, persistance, recherche et récupération.

## ⚖️ License

MIT
