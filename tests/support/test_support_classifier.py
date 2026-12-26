"""IntentClassifier: TF-IDF prototype centroids (support/classifier.py).

Pure-Python, no DB -- the same "nearest centroid" geometry the
customer_support_agent project benchmarked as its always-available floor.
"""
from __future__ import annotations

import pytest
from agent_commerce.support.classifier import IntentClassifier
from agent_commerce.support.taxonomy import SupportIntent


@pytest.fixture(scope="module")
def classifier() -> IntentClassifier:
    return IntentClassifier()


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Where is my order right now?", SupportIntent.ORDER_TRACKING),
        ("My payment keeps failing at checkout", SupportIntent.PAYMENT_FAILED),
        ("I want my money back for this order", SupportIntent.REFUND_REQUEST),
        ("The item arrived broken and cracked", SupportIntent.DAMAGED_OR_MISSING_ITEM),
        ("How do I return this product?", SupportIntent.RETURN_OR_EXCHANGE),
        ("Is this hoodie available in medium size?", SupportIntent.PRODUCT_QUESTION),
        ("My delivery is late by three days", SupportIntent.DELIVERY_DELAY),
        ("How do I change my delivery address?", SupportIntent.ACCOUNT_QUESTION),
        ("Your delivery agent was very rude to me", SupportIntent.COMPLAINT),
        ("Thank you so much for the great service!", SupportIntent.PRAISE),
        ("Hi there, I have a question", SupportIntent.SOCIAL),
        ("My lawyer will be contacting you about this", SupportIntent.LEGAL_OR_DISPUTE),
        ("I had an allergic reaction to this cream", SupportIntent.SAFETY_OR_MEDICAL),
    ],
)
def test_classifier_recognises_each_intent(classifier, message, expected):
    result = classifier.predict_one(message)
    assert result.intent is expected
    assert 0.0 < result.confidence <= 1.0
    assert result.best_cosine > 0.0


def test_empty_message_is_unknown_with_zero_confidence(classifier):
    result = classifier.predict_one("   ")
    assert result.intent is SupportIntent.UNKNOWN
    assert result.confidence == 0.0


def test_gibberish_keeps_low_confidence_for_policy_gate(classifier):
    """Ambiguous input must surface as low confidence so support/policy.py
    escalates instead of the classifier guessing -- classifier reports,
    policy decides."""
    result = classifier.predict_one("asdf qwer zxcv blorp")
    assert result.confidence < 0.40


def test_sklearn_shaped_batch_api(classifier):
    messages = ["Where is my order?", "Thank you, great service!"]
    assert classifier.predict(messages) == [SupportIntent.ORDER_TRACKING, SupportIntent.PRAISE]
    probas = classifier.predict_proba(messages)
    assert len(probas) == 2 and all(0.0 <= p <= 1.0 for p in probas)


def test_runner_up_is_reported(classifier):
    result = classifier.predict_one("my payment failed and I want a refund")
    assert result.intent in {SupportIntent.PAYMENT_FAILED, SupportIntent.REFUND_REQUEST}
    assert result.runner_up is not None
    assert result.runner_up_cosine <= result.best_cosine
