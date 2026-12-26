"""Decision policy: AUTO_HANDLE vs ESCALATE for a support message.

Ported rule-for-rule from the customer_support_agent project's
``SupportDecisionPolicy`` (itself built around four observed failure modes
of naive auto-reply: sarcastic praise masking disruption, staff-conduct
grievances, critical lost items, and gate disputes), re-cut for e-commerce
support. The shape is unchanged -- an ordered rule list, first match wins,
every decision carrying a human-readable reason -- because that is what
makes an escalation auditable by the admin who picks up the ticket.

Two commerce-specific escalations join the ported set:

* **Refund execution** -- issuing money back is a payment movement. The
  support agent may *explain* the refund policy (AUTO_HANDLE knowledge) but
  *requesting* a refund always escalates to a human, exactly as
  ``complete_checkout`` requires explicit approval in the commerce flow.
  The LLM/support layer never moves money.
* **Shared credentials** -- a customer pasting a password/OTP/card number is
  a safety event: escalate, and the reply tells them never to share those
  in chat (the airline project's "move to private DM" rule, adapted).

Ordering matters and matches the original: hard safety signals first
(medical, credentials, sarcasm contradiction, staff grievance, legal,
anger), then intent gates (damaged item, complaint, refund, legal/safety
intent), then the confidence gate (low intent confidence or weak retrieval
evidence -> escalate rather than guess), then the safe auto-handle list.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from agent_commerce.support.taxonomy import AUTO_HANDLE_INTENTS, SupportIntent

ActionType = Literal["AUTO_HANDLE", "ESCALATE"]


@dataclass(frozen=True, slots=True)
class SupportPolicyDecision:
    action: ActionType
    reason: str
    confidence: float
    risk_level: Literal["low", "medium", "high"]
    rule: str  # machine name of the rule that fired (audit/dashboard)


class SupportDecisionPolicy:
    """Evaluates support policy rules to decide AUTO_HANDLE vs ESCALATE."""

    # Safety: allergy / medical / injury -- a human (and possibly urgent
    # product-safety handling), never an automated template.
    SAFETY_MEDICAL_PATTERNS = [
        r"\b(allerg\w+|reaction|hospital|doctor|ambulance|emergency|medical|injury|injured)\b",
        r"\b(got sick|made me ill|made me sick|trouble breathing|breathing|cant breathe|can't breathe)\b",
        r"\b(baby|child|kid)\b.*\b(sick|ill|reaction|hurt|injured)\b",
    ]

    # Credentials shared in chat. "Forgot password" is deliberately NOT here:
    # that is a routine account question the KB can answer with reset steps.
    CREDENTIAL_PATTERNS = [
        r"\b(password|otp|cvv|pin)\s*(is|:|=)\s*\S+",
        r"\b(card number|bank account|upi pin|credit card details|debit card details)\b",
        r"\b(tell|give|share|send) you (my )?(password|otp|cvv|card)\b",
    ]

    # Double-charge: fear of being charged twice is a payment dispute waiting
    # to happen -- finance-aware human, not a status template.
    DOUBLE_CHARGE_PATTERNS = [
        r"\b(charged|debited|deducted) twice\b",
        r"\bdouble charged\b",
        r"\btwo charges\b",
    ]

    # Failure Mode 1 (ported): praise wording wrapped around a severe
    # disruption ("thank you so much for the delivery that never came").
    SARCASM_CONTRADICTION_PATTERNS = [
        r"\b(thank you|thanks|great service|top notch|wonderful|awesome|kudos|excellent service|amazing service|great job)\b.*\b(\d+\s*(hours?|days?|weeks?)|still waiting|not delivered|never arrived|no delivery|stuck|stranded|nightmare|disaster|joke)\b",
        r"\b(\d+\s*(hours?|days?|weeks?)|still waiting|not delivered|never arrived|no delivery|stuck|stranded|nightmare|disaster|joke)\b.*\b(thank you|thanks|great service|top notch|wonderful|awesome|kudos)\b",
        r'"(top notch|great service|stellar|amazing|wonderful)"',
    ]

    # Failure Mode 2 (ported): frontline staff-conduct grievance.
    STAFF_GRIEVANCE_PATTERNS = [
        r"\b(staff|agent|crew|representative|manager|supervisor|delivery agent|delivery boy|support team|support agent)\b.*\b(rude|incompetent|horrible|useless|attitude|disrespect\w*|refused|yelled|lied|clueless|unhelpful)\b",
        r"\b(talking to your staff|dealing with your staff|your staff)\b",
    ]

    LEGAL_REGULATORY_PATTERNS = [
        r"\b(lawyer|attorney|sue|suing|lawsuit|legal action|court|small claims)\b",
        r"\b(consumer forum|consumer court|chargeback|dispute this charge|disputing this charge)\b",
        r"\b(compensation claim|fraud|scam)\b",
    ]

    HIGH_ANGER_PATTERNS = [
        r"\b(fuck|fucking|shit|bitch|bastard|asshole|pissed|liars|crooks|cheats?)\b",
        r"\b(horrible|appalling|disgusting|unacceptable|disgrace|pathetic)\b",
    ]

    # Intent gates with keyword detail (ported baggage-damage rule shape).
    DAMAGE_KEYWORDS = ("damaged", "broken", "ripped", "torn", "cracked", "missing", "stolen", "wrong item")
    REFUND_EXECUTION_KEYWORDS = ("refund", "money back", "reimburse")

    def __init__(
        self,
        confidence_threshold: float = 0.40,
        retrieval_threshold: float = 0.10,
    ) -> None:
        self.confidence_threshold = confidence_threshold
        self.retrieval_threshold = retrieval_threshold

    @staticmethod
    def _decision(
        rule: str, reason: str, confidence: float, risk_level: str
    ) -> SupportPolicyDecision:
        return SupportPolicyDecision(
            action="ESCALATE",
            reason=reason,
            confidence=confidence,
            risk_level=risk_level,  # type: ignore[arg-type]
            rule=rule,
        )

    def evaluate(
        self,
        customer_message: str,
        predicted_intent: SupportIntent | str,
        intent_confidence: float = 1.0,
        retrieval_similarity: float = 1.0,
    ) -> SupportPolicyDecision:
        """Decide whether to auto-handle or escalate, with justification."""
        text = customer_message.lower()
        intent = predicted_intent if isinstance(predicted_intent, SupportIntent) else SupportIntent(str(predicted_intent))

        # 1. Safety / medical -> immediate escalation.
        if any(re.search(p, text) for p in self.SAFETY_MEDICAL_PATTERNS):
            return self._decision(
                "safety_medical",
                "Safety, allergic-reaction, or medical concern detected; needs a human specialist for product-safety follow-up.",
                1.0,
                "high",
            )

        # 2. Credentials shared in chat -> escalate (reply instructs the
        # customer never to share them here; see graph.py's escalate reply).
        if any(re.search(p, text) for p in self.CREDENTIAL_PATTERNS):
            return self._decision(
                "credentials_shared",
                "Customer appears to be sharing credentials or payment details in chat; escalating and directing them to secure channels.",
                1.0,
                "high",
            )

        # 3. Possible double charge -> human/finance, not a template.
        if any(re.search(p, text) for p in self.DOUBLE_CHARGE_PATTERNS):
            return self._decision(
                "double_charge",
                "Possible double charge reported; a human must verify Razorpay payment state before replying.",
                0.95,
                "high",
            )

        # 4. Failure Mode 1: sarcastic praise around severe disruption.
        if any(re.search(p, text) for p in self.SARCASM_CONTRADICTION_PATTERNS):
            return self._decision(
                "sarcasm_contradiction",
                "Praise wording appears to mask a severe disruption (long wait / non-delivery); escalating to a senior support agent.",
                0.92,
                "high",
            )

        # 5. Failure Mode 2: staff-conduct grievance.
        if any(re.search(p, text) for p in self.STAFF_GRIEVANCE_PATTERNS):
            return self._decision(
                "staff_grievance",
                "Frontline staff-conduct grievance detected; escalating to a human supervisor.",
                0.90,
                "high",
            )

        # 6. Legal / regulatory / dispute language.
        if any(re.search(p, text) for p in self.LEGAL_REGULATORY_PATTERNS) or intent is SupportIntent.LEGAL_OR_DISPUTE:
            return self._decision(
                "legal_dispute",
                "Legal, regulatory, or payment-dispute language detected; requires human oversight.",
                0.95,
                "high",
            )

        # 7. High agitation / profanity.
        if any(re.search(p, text) for p in self.HIGH_ANGER_PATTERNS):
            return self._decision(
                "high_anger",
                "High customer agitation detected; escalating to a senior support agent.",
                0.90,
                "high",
            )

        # 8. Safety intent without a pattern hit (classifier caught it).
        if intent is SupportIntent.SAFETY_OR_MEDICAL:
            return self._decision(
                "safety_medical",
                "Possible safety or medical issue classified; needs a human specialist.",
                0.90,
                "high",
            )

        # 9. Physical damage / missing piece claim (ported baggage rule).
        if intent is SupportIntent.DAMAGED_OR_MISSING_ITEM and any(
            k in text for k in self.DAMAGE_KEYWORDS
        ):
            return self._decision(
                "damaged_item_claim",
                "Damaged or incomplete delivery claim requires verification (photos/return inspection) by support staff.",
                0.85,
                "medium",
            )

        # 10. Service complaint (ported: always human supervisor review).
        if intent is SupportIntent.COMPLAINT:
            return self._decision(
                "service_complaint",
                "Customer service or staff-conduct complaint requires human supervisor review.",
                0.80,
                "medium",
            )

        # 11. Refund execution is a money movement -- never the agent's call.
        if intent is SupportIntent.REFUND_REQUEST and any(
            k in text for k in self.REFUND_EXECUTION_KEYWORDS
        ):
            return self._decision(
                "refund_execution",
                "Issuing a refund moves money and requires human finance approval; the support agent explains policy but never executes refunds.",
                0.85,
                "medium",
            )

        # 12. Low-confidence gating (ported): ambiguity -> human, not a guess.
        if intent_confidence < self.confidence_threshold or retrieval_similarity < self.retrieval_threshold:
            return SupportPolicyDecision(
                action="ESCALATE",
                reason=(
                    f"Ambiguous intent or weak grounded evidence (confidence {intent_confidence:.2f}, "
                    f"retrieval {retrieval_similarity:.2f}); routing to a human to avoid an inaccurate automated reply."
                ),
                confidence=round(intent_confidence, 4),
                risk_level="low",
                rule="low_confidence",
            )

        # 13. Safe auto-handle intents.
        if intent in AUTO_HANDLE_INTENTS:
            return SupportPolicyDecision(
                action="AUTO_HANDLE",
                reason=f"Routine {intent.value.replace('_', ' ')} inquiry with confident classification and grounded evidence; safe to auto-handle.",
                confidence=round(intent_confidence, 4),
                risk_level="low",
                rule="safe_auto_handle",
            )

        # Default fallback: anything unclassified escalates (fail-safe).
        return self._decision(
            "unclassified",
            "No auto-handle rule matched; escalating to a human by default.",
            round(intent_confidence, 4),
            "low",
        )
