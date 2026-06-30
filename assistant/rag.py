"""RAG pipeline — multi-collection retrieval, score normalization, and LLM generation."""
from __future__ import annotations
import threading
from dataclasses import dataclass, field
from typing import Optional

from assistant.config import RETRIEVAL_TOP_K_PER_COLLECTION, RETRIEVAL_MERGED_TOP_K
from assistant.model_provider import ModelProvider, RAGCancelled


@dataclass
class Answer:
    text: str
    sources: list[dict] = field(default_factory=list)


def normalize_scores(scores: list[float]) -> list[float]:
    """Min-max normalize a list of scores to [0, 1].

    Higher input = better. Returns scores scaled to [0, 1] where
    the best score becomes 1.0 and the worst becomes 0.0.
    """
    if len(scores) <= 1:
        return scores
    min_s, max_s = min(scores), max(scores)
    if max_s == min_s:
        return scores
    return [(s - min_s) / (max_s - min_s) for s in scores]


def merge_results(
    results_by_workspace: dict[str, dict],
    top_k: int = RETRIEVAL_MERGED_TOP_K,
) -> list[dict]:
    """Merge and normalize results from multiple Chroma collections.

    Args:
        results_by_workspace: {workspace_name: chroma_query_result}
        top_k: Number of top results to return after merging

    Returns:
        Sorted list of {workspace, text, score, metadata}
    """
    all_items = []
    for ws_name, result in results_by_workspace.items():
        ids_list = result.get("ids", [[]])[0]
        docs_list = result.get("documents", [[]])[0]
        dists_list = result.get("distances", [[]])[0]
        metas_list = result.get("metadatas", [[]])[0]

        if not ids_list:
            continue

        # Chroma distances are lower=better, so invert before normalizing
        inverted = [1.0 - d for d in dists_list]
        norm_scores = normalize_scores(inverted)
        for i in range(len(ids_list)):
            all_items.append({
                "workspace": ws_name,
                "text": docs_list[i] if i < len(docs_list) else "",
                "score": norm_scores[i] if i < len(norm_scores) else 0.0,
                "metadata": metas_list[i] if i < len(metas_list) else {},
                "id": ids_list[i] if i < len(ids_list) else "",
            })

    all_items.sort(key=lambda x: x["score"], reverse=True)
    return all_items[:top_k]


PROMPT_TEMPLATE = """[Role]
You are a lecture/meeting assistant. Answer the question using ONLY the transcript excerpts below.
If the answer is not present in the excerpts, say "This hasn't been mentioned yet."

[Task]
Answer the user's question based on the provided transcript context.

[Context]
{context}

[Requirements]
- Only use information from the provided transcript excerpts
- If the answer is not in the excerpts, say "This hasn't been mentioned yet."
- Be concise and direct

[Output Format]
Plain text answer with optional source references.

Question: {question}
Answer:"""


class RAGPipeline:
    """Runs multi-collection retrieval and delegates generation to a ModelProvider."""

    def __init__(self, index_pipeline, model_provider: ModelProvider) -> None:
        self._index = index_pipeline
        self._provider = model_provider

    @property
    def provider(self) -> ModelProvider:
        return self._provider

    @provider.setter
    def provider(self, value: ModelProvider) -> None:
        self._provider = value

    def ask(self, question: str, collection_ids: list[str],
            workspace_names: dict[str, str],
            cancel_event: threading.Event | None = None):
        """Run RAG pipeline: embed → retrieve from N collections → merge → generate.

        Args:
            question: The user's question
            collection_ids: List of workspace IDs to query
            workspace_names: Map of workspace_id → user-facing name
            cancel_event: Optional threading.Event to cancel generation mid-stream

        Returns:
            Answer with text and sources

        Raises:
            RAGCancelled: If cancel_event is set during generation
        """
        results_by_workspace = {}
        for ws_id in collection_ids:
            ws_name = workspace_names.get(ws_id, ws_id)
            try:
                res = self._index.query(ws_id, question, n_results=RETRIEVAL_TOP_K_PER_COLLECTION)
                results_by_workspace[ws_name] = res
            except Exception:
                continue

        if not results_by_workspace:
            return Answer(text="No transcript data available yet. Start recording or upload a file first.")

        merged = merge_results(results_by_workspace, top_k=RETRIEVAL_MERGED_TOP_K)
        if not merged:
            return Answer(text="I couldn't find anything relevant in the transcript.")

        context = "\n\n".join(
            f"[{item['workspace']}] {item['text']}" for item in merged
        )
        prompt = PROMPT_TEMPLATE.format(context=context, question=question)

        tokens = []
        for token in self._provider.generate(prompt, cancel_event=cancel_event):
            tokens.append(token)
        generated = "".join(tokens).strip()

        sources = [
            {
                "workspace": item["workspace"],
                "text": item["text"][:200],
                "t": item["metadata"].get("t", 0),
            }
            for item in merged[:3]
        ]
        return Answer(text=generated, sources=sources)
