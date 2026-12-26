"""Golden-set evaluation for the support intent classifier.

Scores support/classifier.py's prototype-centroid classifier against
support/data/golden_set.csv (39 hand-labelled commerce-support messages)
and writes the report to reports/support_eval.json -- the lightweight
descendant of the customer_support_agent project's eval harness (same
accuracy / macro-F1 / per-class / confusion outputs, pure Python).

    python scripts/eval_support.py

Note on honesty: the golden messages were authored alongside the
prototypes, so this measures regression/sharpness, not held-out
generalisation the way the original project's human-annotated split did.
Treat a drop as a signal to re-tune prototypes/policy gates, and add
real resolved conversations via GroundedSupportStore.add_historical_pair
to ground future evaluations.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdk"))

from agent_commerce.support.evaluation import evaluate_classifier  # noqa: E402


def main() -> int:
    report = evaluate_classifier()
    out = ROOT / "reports" / "support_eval.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"n={report['n']}  accuracy={report['accuracy']:.3f}  macro_f1={report['macro_f1']:.3f}  weighted_f1={report['weighted_f1']:.3f}")
    if report["confusion"]:
        print("Confusions (true->predicted):")
        for pair, count in report["confusion"].items():
            print(f"  {pair}: {count}")
    print(f"Report written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
