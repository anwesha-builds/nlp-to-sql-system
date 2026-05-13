from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

import requests

try:
    import faiss
except ImportError:
    faiss = None

from app.rag.indexer import IndexMetadata
from app.services.schema_service import SchemaService

logger = logging.getLogger(__name__)


class RetrieverError(RuntimeError):
    pass


class Retriever:
    """Local FAISS + Ollama retriever for NLP-to-SQL.

    Loads a FAISS index + metadata mapping created by Indexer, embeds the user query
    via Ollama, searches the index, and expands results using SchemaService.
    """

    def __init__(
        self,
        schema_service: SchemaService,
        ollama_base_url: str = "http://localhost:11434",
        embedding_model: str = "nomic-embed-text",
        index_dir: str | os.PathLike[str] | None = None,
    ):
        self.schema_service = schema_service
        self.ollama_base_url = ollama_base_url.rstrip("/")
        self.embedding_model = embedding_model
        self.index_dir = Path(index_dir) if index_dir else self._default_index_dir()

        self.index: Any | None = None
        self.metadata: IndexMetadata | None = None

        # Fallback retrieval (no FAISS/index required)
        self._fallback_docs: list[dict[str, Any]] | None = None

    @staticmethod
    def _default_index_dir() -> Path:
        # app/rag/retriever.py -> app/data/indexes/
        return Path(__file__).resolve().parents[1] / "data" / "indexes"

    def load_index(self) -> None:
        """Load FAISS index and metadata mapping from disk."""
        if faiss is None:
            raise RetrieverError("FAISS not installed. Please install 'faiss-cpu' or 'faiss-gpu'.")

        index_path = self.index_dir / "index.faiss"
        metadata_path = self.index_dir / "metadata.json"

        if not index_path.exists() or not metadata_path.exists():
            raise RetrieverError(f"Index files not found in {self.index_dir}")

        logger.info(f"Loading FAISS index from {index_path}")
        self.index = faiss.read_index(str(index_path))

        logger.info(f"Loading metadata from {metadata_path}")
        self.metadata = IndexMetadata.load(metadata_path)

        if self.index.ntotal != len(self.metadata.entries):
            logger.warning(
                "FAISS index size (%s) != metadata entries (%s)",
                self.index.ntotal,
                len(self.metadata.entries),
            )

    def retrieve(self, query: str, top_k: int = 1) -> dict[str, Any]:
        """Retrieve top-k matching tables/documents for the given query.

        Flow:
        - embed user query
        - search FAISS index
        - map hits to table_name + document + scores
        - expand tables using SchemaService.get_related_tables()
        """
        if not query or not query.strip():
            raise RetrieverError("Query cannot be empty")

        # If FAISS isn't available, fall back to a lightweight keyword-overlap retriever.
        # This keeps the architecture intact while avoiding hard runtime dependency on FAISS.
        if faiss is None:
            return self._retrieve_fallback(query, top_k=top_k)

        if np is None:
            raise RetrieverError("NumPy not installed. Please install 'numpy'.")

        if self.index is None or self.metadata is None:
            self.load_index()

        q_emb = self._embed_text(query)
        xq = np.array([q_emb], dtype=np.float32)

        k = max(1, int(top_k))
        k = min(k, int(self.index.ntotal))

        distances, indices = self.index.search(xq, k)
        dist_list = distances[0].tolist() if len(distances) else []
        idx_list = indices[0].tolist() if len(indices) else []

        results: list[dict[str, Any]] = []
        retrieved_tables: list[str] = []

        for rank, (idx, dist) in enumerate(zip(idx_list, dist_list), start=1):
            if idx < 0:
                continue
            meta = self.metadata.get_by_index(int(idx)) if self.metadata else None
            if not meta:
                continue

            # IndexFlatL2 returns squared L2 distances; convert to a monotonic similarity score.
            similarity = 1.0 / (1.0 + float(dist))

            table_name = meta.get("table_name")
            document = meta.get("document")

            if isinstance(table_name, str) and table_name:
                retrieved_tables.append(table_name)

            results.append(
                {
                    "rank": rank,
                    "index": int(idx),
                    "table_name": table_name,
                    "distance": float(dist),
                    "score": float(similarity),
                    "document": document,
                }
            )

        logger.info("Similarity scores: %s", [(r.get("table_name"), r.get("score")) for r in results])
        logger.info("Retrieved tables: %s", retrieved_tables)

        expanded = self.schema_service.get_related_tables(retrieved_tables)
        expanded_only = sorted(set(expanded) - set(retrieved_tables))

        logger.info("Expanded tables: %s", sorted(expanded))

        return {
            "tables": retrieved_tables,
            "results": results,
            "expanded_tables": sorted(expanded),
            "expanded_only": expanded_only,
        }

    def _embed_text(self, text: str) -> np.ndarray:
        """Embed text using Ollama embeddings API."""
        url = f"{self.ollama_base_url}/api/embeddings"
        payload = {"model": self.embedding_model, "prompt": text}

        if np is None:
            raise RetrieverError("NumPy not installed. Please install 'numpy'.")

        try:
            response = requests.post(url, json=payload, timeout=60)
            response.raise_for_status()
            data = response.json()
            embedding = data.get("embedding")
            if embedding is None:
                raise RetrieverError(f"No embedding in Ollama response: {data}")
            return np.array(embedding, dtype=np.float32)
        except requests.exceptions.ConnectionError as e:
            raise RetrieverError(f"Ollama service unreachable at {self.ollama_base_url}") from e
        except Exception as e:
            raise RetrieverError(f"Ollama embedding request failed: {e}") from e

    def _retrieve_fallback(self, query: str, top_k: int = 1) -> dict[str, Any]:
        """Fallback retriever when FAISS isn't available.

        Uses a simple token-overlap score between the query and each table's semantic document.
        """
        if self._fallback_docs is None:
            schema = self.schema_service.get_normalized_schema()
            tables = schema.get("tables", {}) if isinstance(schema, dict) else {}
            table_names = list(tables.keys()) if isinstance(tables, dict) else []

            docs: list[dict[str, Any]] = []
            for t in table_names:
                try:
                    doc = self.schema_service.build_table_document(t)
                except Exception:
                    doc = f"Table: {t}"

                tokens = set(re.findall(r"[a-z0-9_]+", doc.lower()))
                docs.append({"table_name": t, "document": doc, "tokens": tokens})

            self._fallback_docs = docs

        q_tokens = set(re.findall(r"[a-z0-9_]+", query.lower()))
        scored: list[dict[str, Any]] = []
        for d in self._fallback_docs:
            score = float(len(q_tokens & set(d.get("tokens") or set())))
            scored.append({"table_name": d.get("table_name"), "document": d.get("document"), "score": score})

        scored.sort(key=lambda x: x.get("score", 0.0), reverse=True)
        k = max(1, int(top_k))
        top = scored[:k]

        retrieved_tables: list[str] = [t.get("table_name") for t in top if isinstance(t.get("table_name"), str)]
        results: list[dict[str, Any]] = [
            {
                "rank": i + 1,
                "index": None,
                "table_name": r.get("table_name"),
                "distance": None,
                "score": r.get("score"),
                "document": r.get("document"),
            }
            for i, r in enumerate(top)
        ]

        logger.info("FAISS not available; fallback retrieved tables: %s", retrieved_tables)

        expanded = self.schema_service.get_related_tables(retrieved_tables)
        expanded_only = sorted(set(expanded) - set(retrieved_tables))

        return {
            "tables": retrieved_tables,
            "results": results,
            "expanded_tables": sorted(expanded),
            "expanded_only": expanded_only,
        }
