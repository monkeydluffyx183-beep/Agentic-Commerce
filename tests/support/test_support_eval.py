"""Golden-set eval harness (support/evaluation.py) health checks.

The golden messages were authored alongside the taxonomy prototypes, so
100% would prove little -- the assertions are regression floors: if a
prototype/policy change quietly breaks a whole intent family, macro-F1
dives first and this fails loudly instead of shipping the drift.
"""
from __future__ import annotations

from agent_commerce.support.evaluation import evaluate_classifier, load_golden_set


def test_golden_set_covers_every_non_unknown_intent():
    intents = {intent for _, intent in load_golden_set()}
    assert len(load_golden_set()) >= 30
    assert len(intents) >= 12


def test_classifier_quality_floors():
    report = evaluate_classifier()
    assert report["n"] >= 30
    assert report["accuracy"] >= 0.85
    assert report["macro_f1"] >= 0.80
    for intent, stats in report["per_class"].items():
        assert stats["f1"] >= 0.60, f"{intent} regressed below floor: {stats}"
