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

## Architecture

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

Mneme -X-> Gradus or any concrete harness
```

## Pourquoi Mneme

### La preuve avant la croyance

Chaque note modifiable peut rester liée à une preuve source immuable. La mémoire évolue tandis que les sources qui la justifient restent inspectables.

### La mémoire survit au harness

Mneme possède son API publique, son transport de fournisseurs, son format de stockage et son pipeline de recherche. Gradus est un consommateur, pas le propriétaire du cœur mémoire.

### Récupérable par construction

Notes Markdown, index SQLite, cycle de vie, révisions, tombstones, contrôles de generation et snapshots Dreaming rendent le système auditable et récupérable.

## Fonctionnalités

- Evidence append-only pour requêtes, tours de l'agent, résultats d'outils et observations du host.
- Notes Markdown avec révision, cycle de vie, priorité, validité et métadonnées tombstone.
- Index SQLite FTS reconstruisibles et recherche sémantique optionnelle.
- Contexte Bootstrap borné et lectures exactes par ligne.
- Citations mémoire et comptabilité de recherche et d'utilisation.
- Dreaming transactionnel avec leases, retries et récupération après panne.
- Couche Mneme AI indépendante pour Anthropic, Gemini, OpenAI-compatible et OpenAI Responses.
- Évaluation déterministe release gate et outils LongMemEval-V2.

## Démarrage rapide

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

## API Python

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

## Modèle de mémoire

| Couche | Rôle | Autorité |
| --- | --- | --- |
| Evidence | Observations immuables des sessions, outils et imports | Source primaire |
| Notes | Mémoire Markdown avec révisions et cycle de vie | Mémoire interprétée |
| Indexes | Représentations FTS et sémantiques optionnelles | Dérivé reconstruisible |
| Bootstrap | Carte mémoire budgétée injectée dans le contexte | Projection bornée |
| Dreaming | Consolidation transactionnelle d'Evidence vers Notes | Mutation auditée |

Les états incluent `active`, `stale`, `superseded`, `archived` et `deleted`. Une suppression dure incrémente generation afin d'invalider les projections et résultats obsolètes.

## Évaluation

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

## Intégration Gradus

Mneme a été extrait de Gradus tout en restant neutre vis-à-vis du harness. La dépendance est :

```text
Gradus -> Mneme
```

Gradus possède l'adaptateur : capture d'evidence, outils mémoire, injection de contexte, Web UI, permissions et approbations. Mneme possède stockage, recherche, cycle de vie, citations et Dreaming.

## Limites actuelles

- La recherche privilégie le lexical ; la recherche sémantique dépend d'un fournisseur d'embeddings.
- Chaque scope utilise une base SQLite et privilégie un seul writer.
- Le déclenchement automatique de Dreaming et la consolidation multi-note sont incomplets.
- `MEMORY.md` est maintenu, mais pas encore intégré à tous les Bootstrap.
- Le scan de sécurité repose sur des règles, pas sur un moteur de politiques complet.
- Les performances sur de très grands scopes demandent encore des benchmarks.

## Documentation

| Document | Contenu |
| --- | --- |
| [Design](../design.md) | Architecture, cycle de vie, recherche, Dreaming et contraintes |
| [Guide benchmark](../../bench/README.md) | Adaptateurs LongMemEval-V2 et outils d'analyse |
| [Notes InsightMem](../insightmem.md) | Recherche liée aux systèmes de mémoire |
| [Notes Resurface](../resurface.md) | Recherche sur les services de récupération |
| [Index de recherche](../research/README.md) | Preuves benchmark et audits de design |

## Contribution

La logique du domaine mémoire vit dans `mneme/`, le comportement du harness dans les adaptateurs et le contrôle des benchmarks dans `bench/`. Toute modification de contrat doit inclure des tests de cycle de vie, persistance, recherche et récupération.

## License

MIT
