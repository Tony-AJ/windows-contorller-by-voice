"""Hybrid ranking: keyword + vector seeds, then bounded graph expansion and split scoring.

Copied from hybrid-rag-and-rlm `app/retrieval/fusion.py` and adapted (not imported;
see docs/adr/0005). Kept: multi-source BFS over outgoing edges that visits each node
once, graph_score = 1/(1+hop), min-max normalised seed scores, and

    final = alpha*norm (seeds) or beta*graph_score (graph-only) - gamma*hop/max_depth

with node and per-node edge budgets so traversal is always bounded.

Added: seeds come from two rankers (vector similarity and SQLite FTS5 bm25), merged
with reciprocal rank fusion before the graph step, because for short commands and
file names exact words matter as much as meaning.
"""

from __future__ import annotations

import collections
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

NORM_EPSILON = 1e-6
RRF_K = 60


@dataclass(frozen=True)
class FusionConfig:
    top_k: int = 8
    max_depth: int = 1
    alpha: float = 0.7
    beta: float = 0.35
    gamma: float = 0.1
    max_nodes: int = 200
    max_edges_per_node: int = 50


@dataclass
class Edge:
    source: str
    target: str
    type: str
    weight: float = 1.0


@dataclass
class Candidate:
    id: str
    text: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    seed_score: float | None = None  # fused keyword/vector score; None for graph-only
    graph_score: float = 0.0
    hop: int = 0
    reached_from: str | None = None
    via: Edge | None = None
    score: float = 0.0

    @property
    def origin(self) -> str:
        return "seed" if self.seed_score is not None else "graph"


def rrf(*rankings: list[str], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion of several best-first id lists."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def expand(
    seeds: dict[str, float],
    successors: Callable[[str, int], list[Edge]],
    config: FusionConfig,
) -> dict[str, Candidate]:
    """Seeds (id -> fused score), best first, then BFS up to max_depth."""
    order = sorted(seeds, key=lambda i: -seeds[i])
    cands = {i: Candidate(i, seed_score=seeds[i]) for i in order}
    queue = collections.deque((i, 0, None, None) for i in order)
    visited = {i: 0 for i in order}
    while queue:
        current, hops, parent, via = queue.popleft()
        g = 1.0 / (1.0 + hops)
        row = cands.get(current)
        if row is None:
            cands[current] = Candidate(current, graph_score=g, hop=hops, reached_from=parent, via=via)
        elif g > row.graph_score:
            row.graph_score, row.hop = g, hops
        if hops >= config.max_depth:
            continue
        for edge in successors(current, config.max_edges_per_node)[: config.max_edges_per_node]:
            if edge.target in visited or len(visited) >= config.max_nodes:
                continue
            visited[edge.target] = hops + 1
            queue.append((edge.target, hops + 1, current, edge))
    return cands


def score(cands: dict[str, Candidate], config: FusionConfig) -> list[Candidate]:
    raw = [c.seed_score for c in cands.values() if c.seed_score is not None]
    lo, hi = (min(raw), max(raw)) if raw else (0.0, 0.0)
    degenerate = len(raw) < 2 or hi - lo < NORM_EPSILON
    for c in cands.values():
        penalty = config.gamma * (c.hop / config.max_depth if config.max_depth else 0.0)
        if c.seed_score is not None:
            norm = 1.0 if degenerate else (c.seed_score - lo) / (hi - lo + NORM_EPSILON)
            graph_credit = config.beta * c.graph_score if c.hop else 0.0
            final = config.alpha * norm + graph_credit - penalty
        else:
            weight = c.via.weight if c.via else 1.0
            final = config.beta * c.graph_score * weight - penalty
        c.score = round(max(0.0, final), 4)
    return sorted(cands.values(), key=lambda c: -c.score)
