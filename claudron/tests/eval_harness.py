"""Retrieval eval harness — measure recall@k of ``lookup`` on a fixed query set.

The **G1/F2 instrument**: the re-scope defers E4's SQLite/FTS5 scale tier behind a
named trigger (D6/F2 — "paraphrase-miss rate crosses a threshold, or the vault
passes ~1k notes"). This makes the paraphrase-miss half of that trigger
*measurable* instead of assumed. Run it against the reference vault; if
heuristic ``lookup`` already misses too many paraphrases, the scale bet is
warranted — otherwise the deferral is evidence-based.

Test-scoped tooling (lives beside its ``eval/queries.json`` fixture, which the
wheel excludes): stdlib + the existing ``lookup`` only, no new dependency. When
E4's ranking lands, the same harness scores the before/after the roadmap
promises to publish — point it at whichever ``lookup`` is live.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..knowledge import lookup
from ..vault import Vault
from ..session import RECALL_ABSTENTION_FLOOR

SEED_PATH = Path(__file__).parent / "eval" / "queries.json"


@dataclass
class EvalResult:
    total: int
    hits: int  # expected note in top-k
    by_kind: dict[str, list[int]]  # kind -> [hits, total]
    misses: list[dict]  # the queries that missed, for inspection

    accepted: int
    correct: int
    off_topic: int
    abstained: int

    @property
    def precision(self) -> float:
        """Single-target precision among top-k results clearing the recall floor."""
        return self.correct / self.accepted if self.accepted else 0.0

    @property
    def recall(self) -> float:
        return self.hits / self.total if self.total else 0.0

    def kind_recall(self, kind: str) -> float:
        hits, total = self.by_kind.get(kind, (0, 0))
        return hits / total if total else 0.0


def load_seed(path: Path | None = None) -> dict:
    return json.loads((path or SEED_PATH).read_text())


def run_eval(vault: Vault, seed: dict | None = None) -> EvalResult:
    """Score every seed query: is its ``expects`` path in ``lookup``'s top-k?"""
    seed = seed or load_seed()
    k = int(seed.get("k", 5))
    by_kind: dict[str, list[int]] = {}
    misses: list[dict] = []
    hits = accepted = correct = 0
    for q in seed["queries"]:
        results = lookup(q["query"], vault, limit=k)
        got = [str(r.doc.source_path.relative_to(vault.root)) for r in results]
        for path, result in zip(got, results):
            if result.score >= RECALL_ABSTENTION_FLOOR:
                accepted += 1
                correct += path == q["expects"]
        hit = q["expects"] in got
        hits += int(hit)
        kind = q.get("kind", "literal")
        bucket = by_kind.setdefault(kind, [0, 0])
        bucket[0] += int(hit)
        bucket[1] += 1
        if not hit:
            misses.append({"query": q["query"], "kind": kind,
                           "expects": q["expects"], "got": got})
    negatives = seed.get("off_topic", [])
    abstained = sum(
        all(r.score < RECALL_ABSTENTION_FLOOR for r in lookup(query, vault, limit=k))
        for query in negatives
    )
    return EvalResult(
        accepted=accepted, correct=correct, off_topic=len(negatives), abstained=abstained,
        total=len(seed["queries"]), hits=hits, by_kind=by_kind, misses=misses
    )


def format_report(result: EvalResult) -> str:
    lines = [
        f"retrieval eval: recall@k = {result.recall:.0%} "
        f"({result.hits}/{result.total})",
        f"  precision above floor = {result.precision:.0%} ({result.correct}/{result.accepted})",
        f"  off-topic abstentions = {result.abstained}/{result.off_topic}",
    ]
    for kind in sorted(result.by_kind):
        h, t = result.by_kind[kind]
        pct = (h / t) if t else 0.0
        lines.append(f"  {kind:<10s} {h}/{t}  ({pct:.0%})")
    if result.misses:
        lines.append("  misses:")
        for m in result.misses:
            lines.append(f"    [{m['kind']}] {m['query']!r} → wanted {m['expects']}")
    return "\n".join(lines)
