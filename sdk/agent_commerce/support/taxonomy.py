"""Support intent taxonomy + prototype phrases.

Ported from the customer_support_agent project (American Airlines Twitter
support): that project's coarse intent taxonomy (Flight delay, Baggage
issues, Service complaint, Positive experience, ...) is re-cut here for
e-commerce support conversations against a Shopify merchant. Each intent
carries prototype example phrases -- the same role the customer_support
project's labelled clusters/centroids played -- which
support/classifier.py:IntentClassifier turns into TF-IDF centroid vectors.
No training data, no GPU, no model download: the centroids are computed from
these phrases at import time, deterministically.

``unknown`` deliberately has no prototypes. The classifier returns it when a
message has no meaningful overlap with any prototype; the policy layer then
escalates rather than guessing (the customer_support project's
low-confidence gating rule).

To adapt this to a real merchant: edit the prototype phrases and the
knowledge base in support/kb.py -- classifier and policy code stay unchanged.
"""
from __future__ import annotations

from enum import Enum


class SupportIntent(str, Enum):
    ORDER_TRACKING = "order_tracking"          # where is my order / has it shipped
    PAYMENT_FAILED = "payment_failed"          # checkout/payment problems
    REFUND_REQUEST = "refund_request"          # money back (execution always escalates)
    DAMAGED_OR_MISSING_ITEM = "damaged_or_missing_item"  # damaged, broken, missing pieces
    RETURN_OR_EXCHANGE = "return_or_exchange"  # how to return / swap
    PRODUCT_QUESTION = "product_question"      # sizes, materials, warranty, availability
    DELIVERY_DELAY = "delivery_delay"          # late / stuck in transit
    ACCOUNT_QUESTION = "account_question"      # address, password reset, profile
    COMPLAINT = "complaint"                    # service/staff complaint (always escalates)
    PRAISE = "praise"                          # positive experience / kudos
    SOCIAL = "social"                          # greeting / social acknowledgement
    LEGAL_OR_DISPUTE = "legal_or_dispute"      # lawyer, chargeback, fraud (always escalates)
    SAFETY_OR_MEDICAL = "safety_or_medical"    # allergy, injury, illness (always escalates)
    UNKNOWN = "unknown"


# Short customer-facing labels (dashboard badges, eval reports).
INTENT_LABELS: dict[SupportIntent, str] = {
    SupportIntent.ORDER_TRACKING: "Order tracking",
    SupportIntent.PAYMENT_FAILED: "Payment problem",
    SupportIntent.REFUND_REQUEST: "Refund request",
    SupportIntent.DAMAGED_OR_MISSING_ITEM: "Damaged / missing item",
    SupportIntent.RETURN_OR_EXCHANGE: "Return / exchange",
    SupportIntent.PRODUCT_QUESTION: "Product question",
    SupportIntent.DELIVERY_DELAY: "Delivery delay",
    SupportIntent.ACCOUNT_QUESTION: "Account question",
    SupportIntent.COMPLAINT: "Complaint",
    SupportIntent.PRAISE: "Praise",
    SupportIntent.SOCIAL: "Social",
    SupportIntent.LEGAL_OR_DISPUTE: "Legal / dispute",
    SupportIntent.SAFETY_OR_MEDICAL: "Safety / medical",
    SupportIntent.UNKNOWN: "Unknown",
}

# Prototype phrases per intent. These double as (a) the classifier's training
# centroids and (b) seed "historical query" examples for grounded retrieval
# (support/kb.py pairs each prototype with its intent's resolution template,
# the same customer-message -> agent-resolution pairing the
# customer_support project's HistoricalResolutionStore indexed).
PROTOTYPES: dict[SupportIntent, list[str]] = {
    SupportIntent.ORDER_TRACKING: [
        "Where is my order?",
        "Can you tell me the delivery status of my order?",
        "Has my parcel shipped yet?",
        "When will my order arrive?",
        "Please track my package",
        "I placed an order yesterday, where is it now?",
    ],
    SupportIntent.PAYMENT_FAILED: [
        "My payment failed at checkout",
        "I tried to pay and it showed payment unsuccessful",
        "Checkout keeps failing when I pay",
        "My payment was declined",
        "Why did my payment fail?",
        "I cannot complete payment on your website",
    ],
    SupportIntent.REFUND_REQUEST: [
        "I want a refund for this order",
        "Please give me my money back",
        "How do I get a refund?",
        "Refund my payment to my card please",
        "I cancelled but I haven't received my refund",
        "When will my refund come?",
    ],
    SupportIntent.DAMAGED_OR_MISSING_ITEM: [
        "The item arrived damaged",
        "My order is missing an item",
        "The product arrived broken",
        "One piece is missing from my delivery",
        "The package arrived torn and the bottle is broken",
        "The shoes I received are damaged and cracked",
    ],
    SupportIntent.RETURN_OR_EXCHANGE: [
        "How do I return this item?",
        "I want to exchange this for a bigger size",
        "What is your return policy?",
        "Can I return these unused shoes?",
        "I need to swap this for a different colour",
        "How do I start a return?",
    ],
    SupportIntent.PRODUCT_QUESTION: [
        "Is this hoodie available in black?",
        "What sizes does this shirt come in?",
        "Is this jacket waterproof?",
        "Does this product come with a warranty?",
        "Can you tell me more about this product?",
        "What material is this made from?",
    ],
    SupportIntent.DELIVERY_DELAY: [
        "My delivery is late",
        "It has been a week and my order still hasn't arrived",
        "Delivery is delayed, when will it come?",
        "The courier is taking too long",
        "My parcel is stuck in transit for days",
        "My order should have arrived two days ago",
    ],
    SupportIntent.ACCOUNT_QUESTION: [
        "How do I update my delivery address?",
        "I forgot my password",
        "How do I change my email address on my account?",
        "Can I add a new payment method to my account?",
        "How do I delete my account?",
        "I need to reset my password",
    ],
    SupportIntent.COMPLAINT: [
        "Terrible service, nobody helped me",
        "I am very unhappy with your support team",
        "Your delivery agent was rude to me",
        "This store's service is disgusting",
        "I want to complain about your staff behaviour",
        "Your representative refused to help me",
    ],
    SupportIntent.PRAISE: [
        "Thank you, great service!",
        "Love the fast delivery, amazing quality",
        "Excellent experience shopping here",
        "Really happy with my purchase, kudos to the team",
        "The support crew was wonderful, thank you so much",
        "Fantastic product and quick delivery, great job",
    ],
    SupportIntent.SOCIAL: [
        "Hello there",
        "Hi, good morning",
        "Hey, anyone there?",
        "Good evening everyone",
        "Hello, I have a question",
        "Hi there!",
    ],
    SupportIntent.LEGAL_OR_DISPUTE: [
        "I will file a chargeback if this is not fixed",
        "My lawyer will handle this matter",
        "I am going to sue your company",
        "This looks like fraud, I am reporting it",
        "I will complain to the consumer forum",
        "I am disputing this charge with my bank",
    ],
    SupportIntent.SAFETY_OR_MEDICAL: [
        "I had an allergic reaction to this cream",
        "My child got sick after using this product",
        "This caused a serious injury and I went to hospital",
        "The supplement made me ill, I need a doctor",
        "My baby had a bad reaction to this lotion",
        "I am having trouble breathing after using this spray",
    ],
    SupportIntent.UNKNOWN: [],
}

# Intents the deterministic policy may auto-handle when no safety/escalation
# rule fires and confidence is sufficient (support/policy.py). Everything
# else escalates by default -- fail-safe, never fail-open.
AUTO_HANDLE_INTENTS: frozenset[SupportIntent] = frozenset(
    {
        SupportIntent.ORDER_TRACKING,
        SupportIntent.PAYMENT_FAILED,
        SupportIntent.RETURN_OR_EXCHANGE,
        SupportIntent.PRODUCT_QUESTION,
        SupportIntent.DELIVERY_DELAY,
        SupportIntent.ACCOUNT_QUESTION,
        SupportIntent.PRAISE,
        SupportIntent.SOCIAL,
    }
)
