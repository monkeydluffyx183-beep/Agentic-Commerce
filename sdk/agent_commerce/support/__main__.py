"""Package CLI (the customer_support_agent ``main.py agent "..."`` idea):

    python -m agent_commerce.support ask "Where is my order?"
    python -m agent_commerce.support eval [--out reports/support_eval.json]

``ask`` runs the pure workflow only -- no DB, no Ollama, no credentials --
so it works as a smoke test anywhere the SDK imports. ``eval`` scores the
classifier against the golden set (support/evaluation.py).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_commerce.support.evaluation import evaluate_classifier
from agent_commerce.support.graph import SupportWorkflow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent_commerce.support")
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", help="Run one support message through the workflow")
    ask.add_argument("message", help="The customer message to handle")
    ask.add_argument("--order-status", default=None, help="Simulate verified order facts: order status")
    ask.add_argument("--order-id", default="order-demo", help="Order id used with --order-status")

    ev = sub.add_parser("eval", help="Evaluate the classifier on the golden set")
    ev.add_argument("--out", default=None, help="Also write the metrics JSON to this path")

    args = parser.parse_args(argv)
    if args.command == "ask":
        facts = (
            {"order_id": args.order_id, "status": args.order_status} if args.order_status else None
        )
        outcome = SupportWorkflow().run(args.message, order_facts=facts)
        print(json.dumps(outcome.as_dict(), indent=2))
        return 0
    if args.command == "eval":
        report = evaluate_classifier()
        print(json.dumps(report, indent=2))
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
