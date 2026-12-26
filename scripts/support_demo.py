"""Interactive support-workflow demo (no DB / credentials needed).

The customer_support_agent project's ``main.py agent "...."`` idea, adapted:
run customer messages through the pure support workflow and print the
intent, confidence, AUTO_HANDLE/ESCALATE verdict, policy reason, grounded
reply, and retrieved evidence -- the same telemetry its TUI showed, in a
terminal-friendly form.

    python scripts/support_demo.py "Where is my order?"
    python scripts/support_demo.py --order-status shipped "Has it shipped?"
    python scripts/support_demo.py --interactive

Requires the SDK importable: ``pip install -e ./sdk`` or run with
``PYTHONPATH=sdk``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk"))

from agent_commerce.support.graph import SupportWorkflow  # noqa: E402

_PRESETS = [
    "Thank you so much, amazing service!",
    "My flight— er, my order—was cancelled. How do I get my money back?",
    "Where is my order?",
    "The item arrived damaged and one piece is missing",
    "I was charged twice for the same order",
    "I had an allergic reaction to this cream",
]


def _show(workflow: SupportWorkflow, message: str, facts: dict | None) -> None:
    outcome = workflow.run(message, order_facts=facts)
    print(f"\nCustomer: {message}")
    print(f"Intent:   {outcome.intent.value} (confidence {outcome.intent_confidence:.2f})")
    print(f"Action:   {outcome.action} [{outcome.rule}] risk={outcome.risk_level}")
    print(f"Reason:   {outcome.action_reason}")
    print(f"Evidence: {', '.join(outcome.evidence) or '(none)'}")
    print(f"Reply:    {outcome.reply}")
    if outcome.ticket_required:
        print("Ticket:   would be raised for a human specialist (support:write)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("message", nargs="?", help="One customer message to route")
    parser.add_argument("--order-id", default="order-demo")
    parser.add_argument("--order-status", default=None, help="Attach simulated verified order facts")
    parser.add_argument("--interactive", action="store_true", help="REPL; presets at :1..:6, :exit to quit")
    parser.add_argument("--json", action="store_true", help="Print the raw outcome JSON for one message")
    args = parser.parse_args(argv)

    workflow = SupportWorkflow()
    facts = {"order_id": args.order_id, "status": args.order_status} if args.order_status else None

    if args.message:
        if args.json:
            print(json.dumps(workflow.run(args.message, order_facts=facts).as_dict(), indent=2))
        else:
            _show(workflow, args.message, facts)
        return 0

    if not args.interactive:
        parser.print_help()
        return 2

    print("Support demo — type a customer message. Presets: " + ", ".join(f":{i+1}" for i in range(len(_PRESETS))) + "; :exit to quit.")
    for i, preset in enumerate(_PRESETS, 1):
        print(f"  :{i}  {preset}")
    while True:
        try:
            line = input("\ncustomer> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line in {"", ":exit", ":quit"}:
            continue
        if line.startswith(":") and line[1:].isdigit():
            idx = int(line[1:]) - 1
            if 0 <= idx < len(_PRESETS):
                _show(workflow, _PRESETS[idx], facts)
            continue
        _show(workflow, line, facts)


if __name__ == "__main__":
    raise SystemExit(main())
