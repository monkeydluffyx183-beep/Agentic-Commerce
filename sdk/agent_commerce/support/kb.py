"""Demo merchant support knowledge base + resolution templates.

This is the grounded source of truth the support workflow answers from --
the analogue of the customer_support_agent project's historical
@AmericanAir resolution corpus. Every auto-handled reply is composed from
these documents (support/retrieval.py) plus verified order facts supplied
by the service layer; the workflow has no other facts to invent from, which
is what "grounded" means operationally here.

The policies below are **demo merchant defaults** for the seeded demo store
(free shipping over the free-shipping threshold, 7-day returns, refund
review timelines). A real deployment replaces/augments them per merchant
via ``GroundedSupportStore.add_document`` with that merchant's actual
policies -- the classifier, policy rules and graph do not change.

``RESOLUTION_TEMPLATES`` mirrors how the original project paired each
historical customer query with the human resolution that closed it: the
template is the resolution shape for an intent, and retrieval supplies the
merchant-specific wording.
"""
from __future__ import annotations

from dataclasses import dataclass

from agent_commerce.support.taxonomy import SupportIntent


@dataclass(frozen=True, slots=True)
class KBDocument:
    doc_id: str
    intent: SupportIntent
    title: str
    content: str  # merchant policy facts (grounding evidence)
    resolution: str  # customer-facing resolution shape for this document


KNOWLEDGE_BASE: list[KBDocument] = [
    KBDocument(
        doc_id="kb.order_tracking",
        intent=SupportIntent.ORDER_TRACKING,
        title="Tracking your order",
        content=(
            "Orders are packed within 24 hours and handed to the courier with a tracking "
            "link shared by email and SMS. Delivery typically takes 2-5 business days "
            "depending on the destination pincode. The order status shown in your account "
            "and in agent replies is the live status from the store's order system."
        ),
        resolution=(
            "You can follow your parcel with the tracking link we emailed when the order "
            "shipped. If you share your order reference here, I can confirm the current "
            "status from your order record."
        ),
    ),
    KBDocument(
        doc_id="kb.delivery_delay",
        intent=SupportIntent.DELIVERY_DELAY,
        title="Delayed deliveries",
        content=(
            "Delays can occur due to courier hub congestion, weather, or remote pincode "
            "routing. If a parcel shows no movement for 3+ business days, support can "
            "raise a trace request with the courier. Deliveries are not considered lost "
            "until 10 business days after dispatch."
        ),
        resolution=(
            "I'm sorry your delivery is taking longer than usual. Delays on a route are "
            "usually hub-related and the parcel keeps moving once it's sorted; if there's "
            "no movement for a few more days, please reply here and we'll raise a trace "
            "with the courier for you."
        ),
    ),
    KBDocument(
        doc_id="kb.payment_failed",
        intent=SupportIntent.PAYMENT_FAILED,
        title="Payment failures and retries",
        content=(
            "If a payment fails, no order is confirmed and any temporary hold on the "
            "card/bank account is released by the bank, typically within a few business "
            "days. You can safely retry checkout. If money was debited but the order was "
            "not confirmed, share the payment reference and support will verify it "
            "against the payment gateway before confirming next steps."
        ),
        resolution=(
            "If the payment didn't go through, your order isn't confirmed yet and you can "
            "retry checkout safely. If money left your account, please don't pay again "
            "for the same order — share the payment reference here and we'll verify it "
            "against the gateway first. Never share card numbers, CVV, or OTPs in chat."
        ),
    ),
    KBDocument(
        doc_id="kb.refund_policy",
        intent=SupportIntent.REFUND_REQUEST,
        title="Refund policy and timelines",
        content=(
            "Refunds are issued to the original payment method after a return is "
            "received and inspected, or after support approves a cancellation before "
            "dispatch. Gateway refunds typically reflect in 5-7 business days after "
            "approval. Refund approval and execution are always handled by a human "
            "support/finance specialist -- automated agents never issue refunds."
        ),
        resolution=(
            "I can explain the refund steps, but issuing a refund needs a human "
            "specialist's approval. I've raised a ticket with everything you've told "
            "me so they can review and process it."
        ),
    ),
    KBDocument(
        doc_id="kb.return_exchange",
        intent=SupportIntent.RETURN_OR_EXCHANGE,
        title="Returns and exchanges",
        content=(
            "Unused items in original packaging can be returned within 7 days of "
            "delivery. Size/colour exchanges are subject to stock. Start a return from "
            "your account orders section or by replying here with your order reference; "
            "a prepaid courier pickup is arranged for damaged/wrong items."
        ),
        resolution=(
            "You can return or exchange unused items within 7 days of delivery. Reply "
            "here with your order reference and the item/size you'd like instead, and "
            "we'll arrange the pickup and the exchange."
        ),
    ),
    KBDocument(
        doc_id="kb.damaged_item",
        intent=SupportIntent.DAMAGED_OR_MISSING_ITEM,
        title="Damaged or incomplete deliveries",
        content=(
            "Damaged, defective, or incomplete deliveries are replaced or refunded "
            "after support verifies the claim (usually a photo of the damage is "
            "enough). Report damage within 48 hours of delivery for the fastest "
            "resolution. A prepaid pickup/replacement dispatch is arranged by support."
        ),
        resolution=(
            "I'm really sorry the item arrived in that condition. Please share a photo "
            "of the damage along with your order reference here — a specialist will "
            "verify it and arrange a replacement or pickup right away."
        ),
    ),
    KBDocument(
        doc_id="kb.product_questions",
        intent=SupportIntent.PRODUCT_QUESTION,
        title="Product questions, sizes and availability",
        content=(
            "Size, material, care, and warranty details are listed on each product "
            "page. Output/sizes depend on live stock: if a size shows unavailable it "
            "is currently out of stock and a restock date cannot be promised. "
            "Electronics carry a 1-year store warranty unless the product page says "
            "otherwise."
        ),
        resolution=(
            "The product page lists the available sizes/colours and material details "
            "for that item. If you'd like, tell me the product name and size you're "
            "looking for and I can check what's currently in stock."
        ),
    ),
    KBDocument(
        doc_id="kb.account",
        intent=SupportIntent.ACCOUNT_QUESTION,
        title="Account help",
        content=(
            "Delivery address, email, and payment methods can be updated from your "
            "account settings. Password resets use the 'Forgot password' link on the "
            "sign-in page -- we never ask for your password in chat or email. Address "
            "changes after dispatch must go through the courier, so contact support "
            "before the parcel is handed over."
        ),
        resolution=(
            "You can update your address, email, and saved payment methods from account "
            "settings, and reset a forgotten password from the sign-in page's "
            "'Forgot password' link. We'll never ask for your password or OTP here."
        ),
    ),
    KBDocument(
        doc_id="kb.complaints",
        intent=SupportIntent.COMPLAINT,
        title="Complaints and service feedback",
        content=(
            "Complaints about service quality or staff conduct are reviewed by a "
            "supervisor, not by automated agents. The store commits to acknowledging "
            "complaints within 1 business day and closing the review within 3 "
            "business days."
        ),
        resolution=(
            "I'm sorry about that experience — you're right to flag it. I've passed "
            "your complaint to a supervisor for review; they'll follow up personally."
        ),
    ),
    KBDocument(
        doc_id="kb.praise",
        intent=SupportIntent.PRAISE,
        title="Thank-you messages",
        content=(
            "Positive feedback is shared with the relevant store/courier teams. "
            "Customers can also leave a review on the product page."
        ),
        resolution=(
            "Thank you so much — we're glad we could help! We've passed your kind "
            "words to the team. If anything else comes up, we're here."
        ),
    ),
    KBDocument(
        doc_id="kb.social",
        intent=SupportIntent.SOCIAL,
        title="Greetings",
        content="Support chat is answered by an automated assistant for routine questions and by human specialists for escalations.",
        resolution="Hello! How can I help — are you checking on an order, a payment, or a product?",
    ),
    KBDocument(
        doc_id="kb.legal_disputes",
        intent=SupportIntent.LEGAL_OR_DISPUTE,
        title="Disputes and legal matters",
        content=(
            "Legal notices, chargebacks, and regulator complaints are handled "
            "directly by the store's operations/finance team with full records. "
            "Automated agents never negotiate settlements or admit liability in chat."
        ),
        resolution=(
            "I understand this is serious. I've escalated your message to our "
            "operations team with the full context, and a specialist will reply "
            "personally."
        ),
    ),
    KBDocument(
        doc_id="kb.safety",
        intent=SupportIntent.SAFETY_OR_MEDICAL,
        title="Safety and adverse reactions",
        content=(
            "Reports of allergic reactions, injury, or illness from a product are "
            "treated as product-safety cases: a human specialist follows up, the "
            "batch/lot is recorded, and the customer is advised to stop using the "
            "product and seek medical care if symptoms are serious."
        ),
        resolution=(
            "I'm very sorry to hear that. Please stop using the product, and if "
            "symptoms are serious please seek medical care right away. I've "
            "escalated this to a human specialist for product-safety follow-up."
        ),
    ),
]


# Per-intent customer-facing resolution shape (see module docstring). Used as
# the reply body when retrieval's top document is for a different intent, and
# as the historical-pair target for prototype queries.
RESOLUTION_TEMPLATES: dict[SupportIntent, str] = {
    SupportIntent.ORDER_TRACKING: (
        "Your tracking link was shared by email and SMS when the order shipped. "
        "Share your order reference here and I can confirm the live status from "
        "your order record."
    ),
    SupportIntent.PAYMENT_FAILED: (
        "If the payment didn't go through, the order isn't confirmed yet and you "
        "can retry checkout safely. If money left your account, please don't pay "
        "again — share the payment reference and we'll verify it first. Never "
        "share card numbers, CVV, or OTPs in chat."
    ),
    SupportIntent.REFUND_REQUEST: (
        "I can explain the refund steps, but issuing a refund needs a human "
        "specialist's approval. I've escalated this with a ticket so they can "
        "review and process it."
    ),
    SupportIntent.DAMAGED_OR_MISSING_ITEM: (
        "I'm sorry the item arrived like that. Please share a photo of the damage "
        "with your order reference — a specialist will verify it and arrange a "
        "replacement or pickup."
    ),
    SupportIntent.RETURN_OR_EXCHANGE: (
        "Unused items can be returned or exchanged within 7 days of delivery. "
        "Reply with your order reference and the size/colour you'd like instead "
        "and we'll arrange it."
    ),
    SupportIntent.PRODUCT_QUESTION: (
        "The product page lists sizes, materials, and warranty details for that "
        "item. Tell me the product name and what you're looking for and I can "
        "check current stock."
    ),
    SupportIntent.DELIVERY_DELAY: (
        "I'm sorry for the delay. If there's been no movement for 3+ business "
        "days, reply here and we'll raise a trace request with the courier."
    ),
    SupportIntent.ACCOUNT_QUESTION: (
        "You can update your address, email, and payment methods from account "
        "settings, and reset a forgotten password from the sign-in page. We "
        "never ask for your password or OTP in chat."
    ),
    SupportIntent.COMPLAINT: (
        "I'm sorry about that experience. I've passed your complaint to a "
        "supervisor for review — they'll follow up personally."
    ),
    SupportIntent.PRAISE: "Thank you so much — we've shared your kind words with the team!",
    SupportIntent.SOCIAL: "Hello! How can I help — an order, a payment, or a product question?",
    SupportIntent.LEGAL_OR_DISPUTE: (
        "I understand this is serious. I've escalated your message to our "
        "operations team with the full context, and a specialist will reply personally."
    ),
    SupportIntent.SAFETY_OR_MEDICAL: (
        "I'm very sorry to hear that. Please stop using the product and seek "
        "medical care if symptoms are serious. I've escalated this to a human "
        "specialist for product-safety follow-up."
    ),
    SupportIntent.UNKNOWN: (
        "Thanks for reaching out. I want to make sure I help accurately, so I've "
        "passed this to a human specialist who will follow up."
    ),
}
