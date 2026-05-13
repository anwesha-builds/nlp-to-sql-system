from __future__ import annotations

import json
import logging
import os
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

from app.services.schema_service import SchemaService, SchemaServiceError

logger = logging.getLogger(__name__)


class IndexerError(RuntimeError):
    pass


class IndexMetadata:
    """Metadata mapping for FAISS index entries."""

    def __init__(self):
        self.entries: list[dict[str, Any]] = []

    def add(self, table_name: str, document: str):
        """Add a metadata entry for one table."""
        self.entries.append({"table_name": table_name, "document": document})

    def save(self, path: str | os.PathLike[str]):
        """Save metadata to JSON file."""
        path = Path(path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"metadata": self.entries}, f, indent=2, ensure_ascii=False)

    @staticmethod
    def load(path: str | os.PathLike[str]) -> IndexMetadata:
        """Load metadata from JSON file."""
        path = Path(path)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        meta = IndexMetadata()
        meta.entries = data.get("metadata", [])
        return meta

    def get_by_index(self, idx: int) -> dict[str, Any] | None:
        """Retrieve metadata entry by index."""
        if 0 <= idx < len(self.entries):
            return self.entries[idx]
        return None


class Indexer:
    """RAG indexer for NLP-to-SQL schema documentation.

    Builds semantic documents for each table, embeds them with Ollama,
    and stores in a FAISS vector index with metadata.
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

        self.index: faiss.IndexFlatL2 | None = None
        self.metadata = IndexMetadata()
        self._embeddings: np.ndarray | None = None

    @staticmethod
    def _default_index_dir() -> Path:
        # app/rag/indexer.py -> app/data/indexes/
        return Path(__file__).resolve().parents[1] / "data" / "indexes"

    def build_index(self) -> None:
        """Build FAISS index from SchemaService metadata.

        For each table, generates semantic document, embeds it with Ollama,
        and adds to index.
        """
        if faiss is None:
            raise IndexerError("FAISS not installed. Please install 'faiss-cpu' or 'faiss-gpu'.")

        # Reset state
        self.index = None
        self.metadata = IndexMetadata()
        embeddings: list[np.ndarray] = []

        # Load schema and iterate tables
        schema = self.schema_service.get_normalized_schema()
        tables = schema.get("tables", {})

        if not tables:
            raise IndexerError("No tables found in schema service.")

        logger.info(f"Building index for {len(tables)} tables...")

        for table_name in sorted(tables.keys()):
            try:
                # Build semantic document
                document = self.schema_service.build_table_document(table_name)

                # Embed with Ollama
                embedding = self._embed_text(document)
                if embedding is None:
                    logger.warning(f"Failed to embed table '{table_name}', skipping.")
                    continue

                embeddings.append(embedding)
                self.metadata.add(table_name, document)
                logger.debug(f"Indexed table '{table_name}' (embedding dim={len(embedding)})")

            except Exception as e:
                logger.error(f"Error indexing table '{table_name}': {e}")
                continue

        if not embeddings:
            raise IndexerError("No embeddings were generated. Check Ollama service.")

        # Build FAISS index
        embeddings_array = np.array(embeddings, dtype=np.float32)
        dim = embeddings_array.shape[1]

        logger.info(f"Creating FAISS index with {len(embeddings_array)} vectors (dim={dim})...")
        self.index = faiss.IndexFlatL2(dim)
        self.index.add(embeddings_array)
        self._embeddings = embeddings_array

        logger.info(f"Index built successfully with {self.index.ntotal} vectors.")

    def save_index(self) -> None:
        """Save FAISS index and metadata to disk."""
        if self.index is None:
            raise IndexerError("No index to save. Call build_index() first.")

        self.index_dir.mkdir(parents=True, exist_ok=True)

        index_path = self.index_dir / "index.faiss"
        metadata_path = self.index_dir / "metadata.json"

        logger.info(f"Saving FAISS index to {index_path}...")
        faiss.write_index(self.index, str(index_path))

        logger.info(f"Saving metadata to {metadata_path}...")
        self.metadata.save(metadata_path)

        logger.info("Index and metadata saved successfully.")

    def load_index(self) -> None:
        """Load FAISS index and metadata from disk."""
        if faiss is None:
            raise IndexerError("FAISS not installed.")

        index_path = self.index_dir / "index.faiss"
        metadata_path = self.index_dir / "metadata.json"

        if not index_path.exists() or not metadata_path.exists():
            raise IndexerError(f"Index files not found in {self.index_dir}")

        logger.info(f"Loading FAISS index from {index_path}...")
        self.index = faiss.read_index(str(index_path))

        logger.info(f"Loading metadata from {metadata_path}...")
        self.metadata = IndexMetadata.load(metadata_path)

        logger.info(f"Index loaded successfully ({self.index.ntotal} vectors).")

    # -----------------
    # Embedding
    # -----------------

    def _embed_text(self, text: str) -> np.ndarray | None:
        """Embed text using Ollama API."""
        url = f"{self.ollama_base_url}/api/embeddings"
        payload = {"model": self.embedding_model, "prompt": text}

        try:
            response = requests.post(url, json=payload, timeout=60)
            response.raise_for_status()
            data = response.json()
            embedding = data.get("embedding")
            if embedding is None:
                logger.error(f"No embedding in Ollama response: {data}")
                return None
            return np.array(embedding, dtype=np.float32)
        except requests.exceptions.ConnectionError as e:
            logger.error(f"Failed to connect to Ollama at {url}: {e}")
            raise IndexerError(f"Ollama service unreachable at {self.ollama_base_url}") from e
        except Exception as e:
            logger.error(f"Ollama embedding request failed: {e}")
            return None


    def get_index_info(self) -> dict[str, Any]:
        """Return information about the currently loaded index."""
        if self.index is None:
            return {"loaded": False, "message": "No index loaded"}

        return {
            "loaded": True,
            "ntotal": self.index.ntotal,
            "index_type": type(self.index).__name__,
            "metadata_entries": len(self.metadata.entries),
            "embedding_dim": self.index.d if hasattr(self.index, "d") else None,
        }
if __name__ == "__main__":
    from app.services.schema_service import SchemaService

    logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")

    schema_service = SchemaService()

    indexer = Indexer(schema_service)

    logger.info("Building FAISS index...")
    indexer.build_index()

    logger.info("Saving index...")
    indexer.save_index()

    logger.info("FAISS index built successfully.")