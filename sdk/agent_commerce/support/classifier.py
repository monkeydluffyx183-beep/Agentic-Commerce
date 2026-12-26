"""Deterministic intent classifier: TF-IDF prototype centroids + cosine.

This is the customer_support_agent project's "nearest centroid (cosine)"
baseline -- the geometric classifier its evaluation harness benchmarked at
52% against a majority baseline's 16% on airline tweets -- rebuilt as the
always-available floor of *this* system: pure-Python sparse vectors over the
taxonomy prototypes (support/taxonomy.py), so it runs anywhere (CI, a
customer's box, this sandbox) with no model download, no GPU, and no
third-party ML dependency. The interface (``predict`` / confidence) matches
what support/graph.py consumes, so a heavier learned classifier (SetFit /
dual-ensemble, per the original project's results table) can be dropped in
later behind the same seam without touching the workflow.

Confidence calibration: cosine similarities from sparse TF-IDF run small and
compress near zero for short messages, so raw cosine is a poor probability.
Confidence here is the softmax probability of the winning centroid
(temperature 0.08, chosen so a clear prototype match lands well above the
policy's 0.40 gate while a genuine tie stays below it) -- and
``best_cosine`` is still reported separately for retrieval-style gating and
eval diagnostics. ``unknown`` is returned only for a zero-information
message (no known features at all); a merely *ambiguous* message keeps its
best intent with low confidence, and support/policy.py's confidence gate is
what escalates it. That split -- classifier reports, policy decides -- is
the customer_support project's core separation and is kept intact.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from agent_commerce.support.taxonomy import PROTOTYPES, SupportIntent

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Function words excluded from unigram features (bigrams keep them: "where
# is", "money back", "how do" are highly discriminative as pairs).
_STOPWORDS = frozenset(
    {
        "i", "me", "my", "we", "you", "your", "the", "a", "an", "to", "of", "is",
        "it", "this", "that", "and", "or", "for", "in", "on", "at", "was", "are",
        "be", "do", "does", "has", "have", "had", "please", "can", "could",
    }
)

_SOFTMAX_TEMPERATURE = 0.08


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens, dropping single characters."""
    return [t for t in _TOKEN_RE.findall(text.lower()) if len(t) >= 2]


def extract_features(text: str) -> Counter[str]:
    """Content unigrams + all adjacent bigrams, as raw counts."""
    tokens = tokenize(text)
    counts: Counter[str] = Counter()
    for tok in tokens:
        if tok not in _STOPWORDS:
            counts[tok] += 1
    for first, second in zip(tokens, tokens[1:]):
        counts[f"{first} {second}"] += 1
    return counts


def _idf(counters: list[Counter[str]]) -> dict[str, float]:
    df: Counter[str] = Counter()
    for counts in counters:
        for feature in counts:
            df[feature] += 1
    n = max(len(counters), 1)
    return {f: math.log((1 + n) / (1 + d)) + 1.0 for f, d in df.items()}


def _tfidf_vector(counts: Counter[str], idf: dict[str, float]) -> dict[str, float]:
    vec: dict[str, float] = {}
    if not counts:
        return vec
    max_tf = max(counts.values())
    for feature, count in counts.items():
        tf = 0.5 + (0.5 * count / max_tf)  # sublinear tf, as in classic TF-IDF
        vec[feature] = tf * idf.get(feature, 1.0)
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {f: v / norm for f, v in vec.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(f, 0.0) for f, v in a.items())


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    intent: SupportIntent
    confidence: float  # calibrated softmax probability of the winning intent
    best_cosine: float  # raw cosine to the winning centroid (diagnostics/gating)
    runner_up: SupportIntent | None
    runner_up_cosine: float


class IntentClassifier:
    """Centroid classifier over the support-taxonomy prototypes."""

    def __init__(self, prototypes: dict[SupportIntent, list[str]] | None = None) -> None:
        self._prototypes = prototypes or PROTOTYPES
        docs: list[Counter[str]] = []
        per_intent: dict[SupportIntent, list[Counter[str]]] = {}
        for intent, phrases in self._prototypes.items():
            if not phrases:
                continue
            counters = [extract_features(p) for p in phrases]
            per_intent[intent] = counters
            docs.extend(counters)
        self._idf = _idf(docs)
        self._centroids: dict[SupportIntent, dict[str, float]] = {}
        for intent, counters in per_intent.items():
            vectors = [_tfidf_vector(c, self._idf) for c in counters]
            centroid: Counter[str] = Counter()
            for vec in vectors:
                for feature, value in vec.items():
                    centroid[feature] += value / len(vectors)
            norm = math.sqrt(sum(v * v for v in centroid.values())) or 1.0
            self._centroids[intent] = {f: v / norm for f, v in centroid.items()}

    # sklearn-shaped convenience (same surface support/graph.py used before) --
    def predict_one(self, message: str) -> ClassificationResult:
        query = _tfidf_vector(extract_features(message), self._idf)
        if not query:
            return ClassificationResult(SupportIntent.UNKNOWN, 0.0, 0.0, None, 0.0)
        scores = {intent: _cosine(query, centroid) for intent, centroid in self._centroids.items()}
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best_intent, best_score = ranked[0]
        runner_up, runner_up_score = ranked[1] if len(ranked) > 1 else (None, 0.0)
        if best_score <= 0.0:
            return ClassificationResult(SupportIntent.UNKNOWN, 0.0, 0.0, runner_up, runner_up_score)
        scaled = {i: math.exp((s - best_score) / _SOFTMAX_TEMPERATURE) for i, s in scores.items()}
        confidence = 1.0 / sum(scaled.values())
        return ClassificationResult(
            intent=best_intent,
            confidence=round(confidence, 4),
            best_cosine=round(best_score, 4),
            runner_up=runner_up,
            runner_up_cosine=round(runner_up_score, 4),
        )

    def predict(self, messages: list[str]) -> list[SupportIntent]:
        return [self.predict_one(m).intent for m in messages]

    def predict_proba(self, messages: list[str]) -> list[float]:
        return [self.predict_one(m).confidence for m in messages]
