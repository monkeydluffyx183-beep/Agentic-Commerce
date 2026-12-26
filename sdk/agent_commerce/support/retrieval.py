"""Grounded retrieval over merchant support knowledge + historical pairs.

Port of the customer_support_agent project's ``HistoricalResolutionStore``
(which indexed (customer_query -> agent_resolution) pairs from 12k+ real
American Airlines conversations behind FAISS + sentence-transformer
embeddings) onto a dependency-free sparse TF-IDF index:

* **Documents** are the merchant knowledge base (support/kb.py) -- policy
  facts plus the customer-facing resolution for each topic.
* **Historical pairs** are built the same way the original built them --
  a customer query paired with the resolution that closed it -- except the
  "historical" queries here are the taxonomy prototypes and the resolutions
  the KB templates, instead of mined tweets. A real merchant can append its
  own resolved conversations with ``add_historical_pair`` and they join the
  same index.

The return contract is intentionally the original's: ``retrieve(query,
top_k)`` -> dicts with the matched text and a cosine ``score``. Swapping
the sparse scorer for a dense embedding model later changes only this
module; graph.py and the policy's retrieval-similarity gate consume scores,
not vectors.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from agent_commerce.support.classifier import extract_features
from agent_commerce.support.kb import KNOWLEDGE_BASE, RESOLUTION_TEMPLATES, KBDocument
from agent_commerce.support.taxonomy import PROTOTYPES, SupportIntent


@dataclass(frozen=True, slots=True)
class RetrievedDocument:
    doc_id: str
    intent: SupportIntent
    title: str
    content: str
    resolution: str
    score: float

    def as_dict(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "intent": self.intent.value,
            "title": self.title,
            "content": self.content,
            "resolution": self.resolution,
            "score": round(self.score, 4),
        }


@dataclass(slots=True)
class _IndexedDoc:
    document: KBDocument
    vector: dict[str, float]


class GroundedSupportStore:
    """In-memory TF-IDF cosine store over KB docs + historical pairs."""

    def __init__(self, documents: list[KBDocument] | None = None) -> None:
        self._docs: dict[str, KBDocument] = {}
        for doc in documents or []:
            self._docs[doc.doc_id] = doc
        self._indexed: list[_IndexedDoc] = []
        self._idf: dict[str, float] = {}
        self._rebuild()

    # -- construction ------------------------------------------------------
    @classmethod
    def from_default(cls) -> GroundedSupportStore:
        """Default demo store: KB documents + prototype historical pairs."""
        documents = list(KNOWLEDGE_BASE)
        for intent, phrases in PROTOTYPES.items():
            if intent is SupportIntent.UNKNOWN:
                continue
            for idx, phrase in enumerate(phrases):
                documents.append(
                    KBDocument(
                        doc_id=f"hist.{intent.value}.{idx}",
                        intent=intent,
                        title=f"Resolved: {intent.value.replace('_', ' ')}",
                        # The "customer query" side of the pair, indexed for
                        # retrieval; content carries the resolution template.
                        content=phrase,
                        resolution=RESOLUTION_TEMPLATES[intent],
                    )
                )
        return cls(documents)

    def add_document(self, document: KBDocument) -> None:
        """Add/replace a merchant-specific document (live KB update)."""
        self._docs[document.doc_id] = document
        self._rebuild()

    def add_historical_pair(self, customer_query: str, agent_resolution: str, intent: SupportIntent) -> None:
        """Append a real resolved conversation to the grounding index."""
        doc_id = f"hist.custom.{len(self._docs)}"
        self._docs[doc_id] = KBDocument(
            doc_id=doc_id,
            intent=intent,
            title="Resolved conversation",
            content=customer_query,
            resolution=agent_resolution,
        )
        self._rebuild()

    def _rebuild(self) -> None:
        counters = [extract_features(f"{d.title} {d.content} {d.resolution}") for d in self._docs.values()]
        df: dict[str, int] = {}
        for counts in counters:
            for feature in counts:
                df[feature] = df.get(feature, 0) + 1
        n = max(len(counters), 1)
        self._idf = {f: math.log((1 + n) / (1 + d)) + 1.0 for f, d in df.items()}
        self._indexed = [
            _IndexedDoc(document=doc, vector=self._vectorize(f"{doc.title} {doc.content} {doc.resolution}"))
            for doc in self._docs.values()
        ]

    def _vectorize(self, text: str) -> dict[str, float]:
        counts = extract_features(text)
        if not counts:
            return {}
        max_tf = max(counts.values())
        vec = {
            f: (0.5 + 0.5 * c / max_tf) * self._idf.get(f, 1.0) for f, c in counts.items()
        }
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {f: v / norm for f, v in vec.items()}

    # -- query -------------------------------------------------------------
    def retrieve(self, query: str, top_k: int = 3) -> list[RetrievedDocument]:
        """Top-k documents by cosine similarity (score in [0, 1]-ish)."""
        if not query or not self._indexed:
            return []
        q_vec = self._vectorize(query)
        if not q_vec:
            return []
        scored: list[RetrievedDocument] = []
        for entry in self._indexed:
            vec = entry.vector
            small, large = (q_vec, vec) if len(q_vec) <= len(vec) else (vec, q_vec)
            score = sum(v * large.get(f, 0.0) for f, v in small.items())
            if score > 0:
                doc = entry.document
                scored.append(
                    RetrievedDocument(
                        doc_id=doc.doc_id,
                        intent=doc.intent,
                        title=doc.title,
                        content=doc.content,
                        resolution=doc.resolution,
                        score=round(score, 4),
                    )
                )
        scored.sort(key=lambda d: d.score, reverse=True)
        return scored[:top_k]

    def __len__(self) -> int:
        return len(self._docs)


# Original project's class name, kept as an alias: this module is that store,
# re-implemented on sparse vectors instead of FAISS embeddings.
HistoricalResolutionStore = GroundedSupportStore
