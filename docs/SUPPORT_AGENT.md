# Customer Support Agent (`kind: "support"`)

The third agent persona in this control plane, alongside the **shopper**
(buying under deterministic policy + approval) and the **merchant
companion** (admin growth insights). It answers customers' support
questions -- order tracking, payment failures, returns, product and account
questions -- from grounded merchant knowledge, and escalates everything
sensitive to a human ticket queue. It is a port of the author's standalone
[`customer_support_agent`](https://github.com/PR-HARIHARAN/customer_support_agent)
project (LangGraph workflow + intent classification + grounded retrieval +
AUTO_HANDLE/ESCALATE policy + evaluation harness for `@AmericanAir`),
rebuilt on this SDK's seams and re-cut from airline tweets to e-commerce
support. See `NOTICE.md` for provenance and what changed in the port.

```
customer message
      |
      v
[classify]  TF-IDF prototype centroids ............ support/classifier.py
      |         intent + calibrated confidence
      v
[retrieve]  grounded KB + historical pairs ........ support/retrieval.py, support/kb.py
      |         top-k cosine evidence (doc ids + scores)
      v
[decide]    deterministic policy .................. support/policy.py
      |         AUTO_HANDLE  |  ESCALATE (+ rule, reason, risk)
      v
[respond]   draft from retrieved resolution
      |       + verified order facts only ......... support/graph.py
      v
service.py: ticket persistence (support:write only) + audit ledger
```

No step involves an LLM. The dashboard chat persona for a `support` agent
(`agent/prompts.py:SUPPORT_SYSTEM_PROMPT`) calls `support_ask` and relays
its reply; the same "LLM proposes/explains, code decides" rule that stops
the shopper LLM authorizing payments stops this one promising refunds.

## Running it

No credentials, database, or GPU needed for the pure workflow:

```bash
python scripts/support_demo.py "Where is my order?"               # one-shot routing
python scripts/support_demo.py --order-status shipped "Has it shipped?"
python scripts/support_demo.py --interactive                      # REPL, presets :1..:6
python scripts/eval_support.py                                    # golden-set report -> reports/support_eval.json
PYTHONPATH=sdk python -m agent_commerce.support ask "How do I return this?"
pip install -e ./sdk[support]                                     # optional: LangGraph backend
```

With the full stack: `scripts/seed_demo.py` prints a dedicated support
bearer token (`support:read` + `support:write` + `orders:read`); create a
`kind: "support"` agent in the dashboard/API, issue it that grant, assign
it to customers like any agent, and chat with it -- or point any MCP client
at `/mcp` with the support token. Admins work the escalations on the
dashboard's **Support tickets** page.

## Intent taxonomy (`support/taxonomy.py`)

| Intent | Examples | Default path |
| --- | --- | --- |
| `order_tracking` | "Where is my order?", "Has it shipped?" | auto-handle (attaches verified status when `order_id` + `orders:read`) |
| `payment_failed` | "Payment declined at checkout" | auto-handle (double-charge wording escalates) |
| `refund_request` | "I want my money back" | **escalate** -- refund execution is a money movement |
| `damaged_or_missing_item` | "Arrived broken", "missing piece" | **escalate** -- needs verification/photos |
| `return_or_exchange` | "How do I return this?" | auto-handle with KB steps |
| `product_question` | sizes, materials, warranty | auto-handle |
| `delivery_delay` | "Parcel stuck in transit" | auto-handle |
| `account_question` | address, password reset | auto-handle (never asks for/secrets) |
| `complaint` | staff/service grievances | **escalate** to supervisor |
| `praise` | kudos/thanks | auto-handle |
| `social` | greetings | auto-handle |
| `legal_or_dispute` | lawyer, chargeback, fraud | **escalate** |
| `safety_or_medical` | allergic reaction, injury | **escalate** immediately |
| `unknown` | no learnable signal | **escalate** (confidence gate) |

Defaults are policy, not classifier output: every row can be overridden by a
hard safety rule below, and anything unlisted escalates by default.

## Classifier (`support/classifier.py`)

TF-IDF centroids over the taxonomy's prototype phrases (content unigrams +
bigrams, sublinear TF, cosine), confidence = temperature-softmax over
centroid cosines. This is the original project's **nearest-centroid
baseline** geometry -- the tier that scored 52% vs the majority baseline's
16% on its held-out airline split -- kept here as the deterministic floor:
zero dependencies, reproducible in CI. The original's heavier tiers
(SetFit contrastive, calibrated dual ensemble, 76%) can be dropped in later
behind the same `predict_one` interface without touching graph/policy; the
golden-set harness below is how you'd prove the swap is an improvement.

## Retrieval (`support/retrieval.py`, `support/kb.py`)

Sparse TF-IDF cosine over two corpora in one index:

- **Knowledge base** -- merchant policy documents with customer-facing
  resolutions. Ships demo-store defaults (7-day returns, refund timelines,
  tracking behaviour); a real merchant replaces/augments them per merchant
  via `GroundedSupportStore.add_document`. This is the *only* policy source
  auto-handled replies may cite.
- **Historical pairs** -- (customer query -> resolution) pairs, mirroring
  how the original mined pairs from real conversations. Seeds are the
  taxonomy prototypes paired with their intent resolutions; add real
  resolved conversations with `add_historical_pair`.

`retrieve()` scores gate the policy: below `SUPPORT_RETRIEVAL_THRESHOLD`
(default 0.10 -- calibrated for sparse cosine; the original's dense
embeddings used 0.25) the workflow escalates rather than answering
ungrounded.

## Decision policy (`support/policy.py`)

Ordered rules, first match wins, every decision carrying a reason + machine
rule name for the ticket/audit. Ported from the original, in order:

1. **Safety/medical** (allergy, injury, hospital...) -> escalate, high.
2. **Credentials shared in chat** (password/OTP/CVV/card numbers) ->
   escalate, high; reply instructs the customer to change them and never
   share secrets (the original's "move to private DM" rule, adapted).
   "Forgot password" is *not* here -- it's a routine KB answer.
3. **Double charge** -> escalate (human verifies gateway state first).
4. **Sarcasm contradiction** (failure mode 1: praise wording around severe
   disruption) -> escalate.
5. **Staff grievance** (failure mode 2) -> escalate to a supervisor.
6. **Legal/regulatory/dispute** -> escalate.
7. **High anger/profanity** -> escalate.
8. Intent gates: damaged item (ported baggage-damage rule), service
   complaint (always supervisor), **refund execution** (money movement =
   human finance approval, like `complete_checkout` needing approval).
9. **Confidence gate**: intent confidence < `SUPPORT_CONFIDENCE_THRESHOLD`
   (0.40) or retrieval < floor -> escalate rather than guess.
10. Safe auto-handle intents, else default escalate (fail-safe).

## Workflow (`support/graph.py`)

Nodes `classify -> retrieve -> decide -> respond_auto | respond_escalate`.
Runs on LangGraph when the `support` extra is installed, else as a plain
executor over the *same node functions* (parity is test-covered) -- the
SDK must import and test in minimal environments, which the standalone
original never had to consider. Auto replies compose the top retrieved
resolution (when its intent matches) or the intent template, prefixed with
an order-status sentence *only* when the service layer passed
ownership-verified facts. Escalate replies never promise outcomes: the
refund template says a specialist must approve, the credentials reply is a
safety warning, and no branch may state a refund date, compensation, or
policy that retrieval didn't supply.

## Tickets & audit (`support/service.py`)

- `support_ask` under `support:read`+`support:write`: ESCALATE persists a
  ticket (`OPEN`, priority from policy risk: high -> `high`, medium ->
  `normal`, low -> `low`) and the reply gains its reference. Under
  `support:read` alone: no write -- the caller gets `ticket_draft` and must
  call `create_support_ticket` (itself `support:write`). Least privilege,
  same propose/approve shape as purchases/campaigns.
- Reads are ownership-checked (`require_ownership`): raiser only via MCP;
  REST additionally lets the owning merchant admin read the queue.
- Status moves (`OPEN -> IN_PROGRESS -> RESOLVED -> CLOSED`) happen only in
  `update_ticket` for the merchant-owner admin -- never for an agent grant.
- Audit: `SUPPORT_ASKED` on every turn (intent/action/rule/confidence in
  metadata), `SUPPORT_AUTO_HANDLED`, `SUPPORT_ESCALATED`,
  `SUPPORT_TICKET_CREATED`, `SUPPORT_TICKET_UPDATED`, plus the
  `TOOL_SUPPORT_*` dispatcher events.
- Idempotency: `support_ask`/`create_support_ticket` accept
  `idempotency_key`, scoped per user (`security/idempotency.py`); retries
  replay the original outcome/ticket instead of duplicating it.

## Evaluation (`support/evaluation.py`, `scripts/eval_support.py`)

Golden set: `support/data/golden_set.csv` (39 hand-labelled messages).
Pure-Python accuracy / per-class precision-recall-F1 / macro & weighted F1 /
off-diagonal confusion -- the original harness's report shape. Run it after
any prototype, taxonomy, or scorer change:

```bash
python scripts/eval_support.py   # writes reports/support_eval.json
```

Honesty note (also in the script): the golden messages were authored
alongside the prototypes, so a perfect score measures sharpness/regression,
not held-out generalisation the way the original's human-annotated split
did. Add real per-merchant resolved conversations (`add_historical_pair`)
and label fresh messages to build a true held-out set before claiming
field accuracy.

## Security invariants (inherited, verified by `tests/support/`)

- Support scopes are disjoint from money scopes in both directions
  (scope-isolation tests run through the real dispatcher).
- The LLM never authorizes outcomes; intents/confidence/orders facts come
  from code. Tool inputs are strict-schema validated (`extra="forbid"`).
- No credential handling: the workflow neither asks for nor echoes secrets;
  sharing them triggers escalation + a change-them-now reply.
- Cross-user ticket/order access is denied indistinguishably from missing
  (no existence leak), exactly as carts/checkouts behave.
- Groundedness: auto replies cite only retrieved KB text + verified order
  facts; escalate replies contain no refund/compensation promises
  (asserted in workflow tests).
