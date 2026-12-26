"""Golden-set evaluation for the support intent classifier.

Port of the customer_support_agent project's evaluation harness idea
(held-out, human-labelled messages scored with accuracy / macro-F1 /
confusion matrix -- its headline table compared majority, centroid,
logistic-regression, SetFit and ensemble classifiers on the same split),
reduced to what this dependency-free port needs: score the centroid
classifier in support/classifier.py against
``support/data/golden_set.csv`` (``message,intent`` rows) and report the
same metrics in plain Python. Run it any time prototypes or the taxonomy
change:

    python scripts/eval_support.py            # prints + writes reports/support_eval.json
    python -m agent_commerce.support eval     # same, via the package CLI
"""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from agent_commerce.support.classifier import IntentClassifier
from agent_commerce.support.taxonomy import SupportIntent

GOLDEN_SET_PATH = Path(__file__).parent / "data" / "golden_set.csv"


def load_golden_set(path: Path | None = None) -> list[tuple[str, SupportIntent]]:
    path = path or GOLDEN_SET_PATH
    rows: list[tuple[str, SupportIntent]] = []
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows.append((row["message"].strip(), SupportIntent(row["intent"].strip())))
    return rows


def evaluate_classifier(
    classifier: IntentClassifier | None = None,
    rows: list[tuple[str, SupportIntent]] | None = None,
) -> dict:
    """Accuracy, per-class precision/recall/F1, macro-F1, weighted-F1, confusion."""
    classifier = classifier or IntentClassifier()
    rows = rows if rows is not None else load_golden_set()
    confusion: Counter[tuple[str, str]] = Counter()
    correct = 0
    for message, true_intent in rows:
        predicted = classifier.predict_one(message).intent
        confusion[(true_intent.value, predicted.value)] += 1
        correct += int(predicted is true_intent)

    per_class: dict[str, dict] = {}
    labels = sorted({t for t, _ in confusion} | {p for _, p in confusion})
    f1s: list[float] = []
    weighted_sum = 0.0
    for label in labels:
        tp = confusion.get((label, label), 0)
        fp = sum(c for (t, p), c in confusion.items() if p == label and t != label)
        fn = sum(c for (t, p), c in confusion.items() if t == label and p != label)
        support = tp + fn
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        per_class[label] = {
            "support": support,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        }
        f1s.append(f1)
        weighted_sum += f1 * support

    total = len(rows)
    return {
        "n": total,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else 0.0,
        "weighted_f1": round(weighted_sum / total, 4) if total else 0.0,
        "per_class": per_class,
        "confusion": {f"{t}->{p}": c for (t, p), c in sorted(confusion.items()) if t != p},
        "model": "tfidf-prototype-centroid (support/classifier.py)",
    }
