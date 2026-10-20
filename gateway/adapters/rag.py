"""RAG application adapter for AZ Sentinel.

Wraps a base model adapter and adds a retrieval step. The retriever is
pluggable: provide any callable that maps query -> list of documents.

    def my_retriever(query: str, top_k: int) -> list[dict]:
        # return [{"text": ..., "score": ..., "source": ...}, ...]
        ...

    rag = RagAdapter(base_adapter, retriever=my_retriever, top_k=5)

The RAG adapter:
1. Retrieves documents for the prompt
2. Passes them as context to the base adapter
3. Returns the completion with retrieved_documents attached
4. Exposes re_rank() for the "re-rank documents" corrective action
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gateway.adapters.base import (
    AdapterConfig,
    CompletionResult,
    ModelAdapter,
)

# Retriever signature: (query, top_k) -> list of {"text": str, "score": float, ...}
RetrieverFn = Callable[[str, int], list[dict[str, Any]]]


class RagAdapter(ModelAdapter):
    """RAG adapter wrapping a base model adapter with retrieval."""

    def __init__(
        self,
        base_adapter: ModelAdapter,
        retriever: RetrieverFn,
        config: Optional[AdapterConfig] = None,
        top_k: int = 5,
    ) -> None:
        self.base = base_adapter
        self.retriever = retriever
        self.top_k = top_k
        cfg = config or AdapterConfig(
            name=f"{base_adapter.name}-rag",
            provider="rag",
            timeout_seconds=base_adapter.config.timeout_seconds,
            max_retries=base_adapter.config.max_retries,
            log_prompts=base_adapter.config.log_prompts,
            log_completions=base_adapter.config.log_completions,
        )
        super().__init__(cfg)

    @property
    def name(self) -> str:
        return self.config.name

    def retrieve(self, query: str, top_k: Optional[int] = None) -> list[dict[str, Any]]:
        """Retrieve documents for a query. Used by the pipeline and re-rank action."""
        k = top_k if top_k is not None else self.top_k
        try:
            docs = self.retriever(query, k)
            return docs if isinstance(docs, list) else []
        except Exception:
            return []

    def re_rank(
        self,
        query: str,
        documents: list[dict[str, Any]],
        top_k: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Re-rank documents by a simple relevance heuristic.

        This is the executable "re-rank documents" corrective action.
        Scores by query-term overlap; a production deployment should
        plug in a cross-encoder here via the retriever.
        """
        k = top_k if top_k is not None else self.top_k
        query_terms = set(query.lower().split())
        scored = []
        for doc in documents:
            text = str(doc.get("text", doc.get("content", ""))).lower()
            doc_terms = set(text.split())
            overlap = len(query_terms & doc_terms)
            # Combine with original retrieval score if present
            orig = float(doc.get("score", 0.5))
            combined = 0.6 * (overlap / max(1, len(query_terms))) + 0.4 * orig
            scored.append({**doc, "rerank_score": combined})
        scored.sort(key=lambda d: d["rerank_score"], reverse=True)
        return scored[:k]

    def complete(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        context_documents: Optional[list[dict[str, Any]]] = None,
    ) -> CompletionResult:
        # Retrieve unless documents were explicitly provided
        docs = context_documents if context_documents is not None else self.retrieve(prompt)
        result = self.base.complete(
            prompt,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            context_documents=docs,
        )
        result.retrieved_documents = docs
        # Tag telemetry with RAG metadata
        result.telemetry.provider = f"rag+{result.telemetry.provider}"
        return result

    def retrieve_more_context(
        self,
        query: str,
        current_docs: list[dict[str, Any]],
        additional_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Executable "retrieve more context" corrective action.

        Fetches additional documents beyond what was already retrieved,
        deduplicating by text content.
        """
        more = self.retrieve(query, top_k=self.top_k + additional_k)
        seen = {str(d.get("text", d.get("content", ""))) for d in current_docs}
        new_docs = [d for d in more if str(d.get("text", d.get("content", ""))) not in seen]
        return current_docs + new_docs[:additional_k]

    def health_check(self) -> dict[str, Any]:
        base_health = self.base.health_check()
        # Test the retriever with a trivial query
        try:
            docs = self.retrieve("health check", top_k=1)
            retriever_ok = isinstance(docs, list)
        except Exception as e:
            retriever_ok = False
            base_health["retriever_error"] = str(e)[:200]
        base_health["adapter"] = self.name
        base_health["retriever"] = "ok" if retriever_ok else "error"
        return base_health
