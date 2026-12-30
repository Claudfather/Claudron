"""Retrieval eval harness — measure recall@k of ``lookup`` on a fixed query set.

The **G1/F2 instrument**: the re-scope defers E4's SQLite/FTS5 scale tier behind a
named trigger (D6/F2 — "paraphrase-miss rate crosses a threshold, or the vault
passes ~1k notes"). This makes the paraphrase-miss half of that trigger
*measurable* instead of assumed. Run it against the reference vault; if
heuristic ``lookup`` already misses too many paraphrases, the scale bet is
warranted — otherwise the deferral is evidence-based.

Run ``python -m pytest -q -s -rx claudron/tests/test_eval.py`` from the repo root.
The tests use temporary fixtures. Keep held-out rephrasings separate from tuning.
Compare lookup with reviewed paths that survive rendering, grouped by kind and
whitespace word count. Empty means no reviewed notes. Whole-brief costs include
conventions and unverified notices, using UTF-8 bytes and the engine token proxy.
The scripted poster task scores two fields without an LLM. Its known correction
failure (#176) is reported as XFAIL while the original summary persists.
Add ``--runxfail -k corrected`` to expose that assertion directly.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ..knowledge import lookup
from ..schema import count_tokens, is_reviewed, parse_note
from ..session import RECALL_ABSTENTION_FLOOR, recall, render_brief_with_sources
from ..vault import Vault, is_vault_file, read_vault_text

SEED_PATH = Path(__file__).parent / "eval" / "queries.json"


@dataclass
class BriefStats:
    queries: int = 0
    targets: int = 0  # reviewed targets, including those missed by lookup
    hits: int = 0
    shown: int = 0  # all reviewed rows, including non-targets
    empty: int = 0
    byte_count: int = 0
    tokens: int = 0

    def add(self, text: str, paths: set[str], target: str | None) -> None:
        self.queries += 1
        if target is not None:
            self.targets += 1
            self.hits += target in paths
        self.shown += len(paths)
        self.empty += not paths
        self.byte_count += len(text.encode("utf-8"))
        self.tokens += count_tokens(text)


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
    briefs: dict[str, BriefStats]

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
    briefs = defaultdict(BriefStats)

    def rendered(query: str) -> tuple[str, set[str]]:
        text, sources = render_brief_with_sources(recall(vault, query=query, limit=k))
        return text, {path for path, role in sources if role == "reviewed"}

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
        # Read the fixture independently so a retrieval miss stays in the denominator.
        # A comparison vault can lack the target. Count the lookup miss without inferring review.
        target = None
        path = vault.root / q["expects"]
        if is_vault_file(path, vault.root):
            fm, _, _ = parse_note(read_vault_text(path, vault.root))
            if fm and is_reviewed(fm.get("maturity")):
                target = q["expects"]
        text, paths = rendered(q["query"])
        words = len(q["query"].split())
        band = "1-6 words" if words <= 6 else "7-10 words" if words <= 10 else "11+ words"
        for group in ("positive", kind, band):
            briefs[group].add(text, paths, target)

    negatives = seed.get("off_topic", [])
    abstained = 0
    for query in negatives:
        abstained += all(r.score < RECALL_ABSTENTION_FLOOR for r in lookup(query, vault, limit=k))
        text, paths = rendered(query)
        briefs["negative"].add(text, paths, None)
    return EvalResult(
        accepted=accepted, correct=correct, off_topic=len(negatives), abstained=abstained,
        total=len(seed["queries"]), hits=hits, by_kind=by_kind, misses=misses, briefs=dict(briefs)
    )


def format_report(result: EvalResult) -> str:
    precision = f"{result.precision:.0%}" if result.accepted else "n/a"
    lines = [
        f"retrieval eval: recall@k = {result.recall:.0%} "
        f"({result.hits}/{result.total})",
        f"  precision above floor = {precision} ({result.correct}/{result.accepted})",
        f"  off-topic abstentions = {result.abstained}/{result.off_topic}",
    ]
    for kind in sorted(result.by_kind):
        h, t = result.by_kind[kind]
        pct = (h / t) if t else 0.0
        lines.append(f"  {kind:<10s} {h}/{t}  ({pct:.0%})")
    lines.append("  Rendered briefs (reviewed rows, mean whole-brief cost)")
    for group, stats in result.briefs.items():
        coverage = f"{stats.hits}/{stats.targets}" if stats.targets else "n/a"
        lines.append(
            f"  {group:<11} target {coverage}, shown {stats.shown}, empty {stats.empty}/{stats.queries}, "
            f"{stats.byte_count / stats.queries:.1f} bytes, {stats.tokens / stats.queries:.1f} est. tokens"
        )
    if result.misses:
        lines.append("  misses:")
        for m in result.misses:
            lines.append(f"    [{m['kind']}] {m['query']!r} → wanted {m['expects']}")
    return "\n".join(lines)
