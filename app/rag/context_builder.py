from __future__ import annotations

import logging
from typing import Any

from app.rag.retriever import Retriever
from app.services.schema_service import SchemaService

logger = logging.getLogger(__name__)


class ContextBuilderError(RuntimeError):
    pass


class RetrievalContextBuilder:
    """Builds retrieval context (schema subset + semantic context text) for NLP-to-SQL.

    This is an orchestration layer between Retriever and downstream SQL generation.
    """

    def __init__(self, schema_service: SchemaService, retriever: Retriever):
        self.schema_service = schema_service
        self.retriever = retriever

    def build_context(self, user_query: str, top_k: int = 3) -> dict[str, Any]:
        if not user_query or not user_query.strip():
            raise ContextBuilderError("user_query cannot be empty")

        retrieval = self.retriever.retrieve(user_query, top_k=top_k)

        retrieved_tables: list[str] = list(retrieval.get("tables", []))
        expanded_tables: list[str] = list(retrieval.get("expanded_tables", []))
        retrieval_results: list[dict[str, Any]] = list(retrieval.get("results", []))

        logger.info("ContextBuilder retrieved tables: %s", retrieved_tables)
        logger.info("ContextBuilder expanded tables: %s", expanded_tables)

        # schema_subset = self._build_schema_subset(expanded_tables)
        # semantic_context = self._build_semantic_context(retrieved_tables, expanded_tables)
        schema_subset = self._build_schema_subset(retrieved_tables)
        semantic_context = self._build_semantic_context(retrieved_tables, retrieved_tables)
        
        return {
            "retrieved_tables": retrieved_tables,
            "expanded_tables": expanded_tables,
            "schema_subset": schema_subset,
            "semantic_context": semantic_context,
            "retrieval_results": retrieval_results,
        }

    def _build_schema_subset(self, table_names: list[str]) -> dict[str, Any]:
        """Return compact normalized schema containing only specified tables.

        Output must remain compatible with:
        - SQLValidator
        - OpenAISQLGenerator._format_schema_for_prompt
        """
        full_schema = self.schema_service.get_normalized_schema()
        tables = full_schema.get("tables", {})
        if not isinstance(tables, dict):
            return {"tables": {}}

        subset: dict[str, Any] = {"tables": {}}

        for t in table_names:
            if t in tables:
                subset["tables"][t] = tables[t]

        # Keep it concise: ensure only columns + foreign_keys exist (drop other keys if any)
        for t, tdef in list(subset["tables"].items()):
            if not isinstance(tdef, dict):
                subset["tables"].pop(t, None)
                continue
            subset["tables"][t] = {
                "columns": dict(tdef.get("columns", {})) if isinstance(tdef.get("columns"), dict) else {},
                "foreign_keys": list(tdef.get("foreign_keys", [])) if isinstance(tdef.get("foreign_keys"), list) else [],
            }

        return subset

    def _build_semantic_context(self, retrieved_tables: list[str], expanded_tables: list[str]) -> str:
        """Create semantic context text with descriptions, aliases, purposes, and key relationships."""
        lines: list[str] = []

        # Prefer retrieved tables first, then additional expanded tables.
        ordered: list[str] = []
        seen = set()
        for t in retrieved_tables + expanded_tables:
            if t and t not in seen:
                ordered.append(t)
                seen.add(t)

        lines.append("SCHEMA SEMANTIC CONTEXT")
        lines.append(f"Retrieved tables: {', '.join(retrieved_tables) if retrieved_tables else '(none)'}")
        lines.append(f"Expanded tables: {', '.join(expanded_tables) if expanded_tables else '(none)'}")
        lines.append("")

        rels = self.schema_service.get_relationships()
        rel_set = {(r.get("from_table"), r.get("from_column"), r.get("to_table"), r.get("to_column")) for r in rels}

        for table_name in ordered:
            tbl = self.schema_service.get_table(table_name) or {}

            desc = tbl.get("description")
            bp = tbl.get("business_purpose")
            aliases = tbl.get("aliases") if isinstance(tbl.get("aliases"), list) else []

            lines.append(f"Table: {table_name}")
            if desc:
                lines.append(f"- Description: {desc}")
            if bp:
                lines.append(f"- Business purpose: {bp}")
            if aliases:
                lines.append(f"- Aliases: {', '.join(str(a) for a in aliases if a)}")

            # Important relationships: only include edges where both tables are in our ordered set
            local_edges: list[str] = []
            local_tables = set(ordered)
            for r in rels:
                ft, fc, tt, tc = r.get("from_table"), r.get("from_column"), r.get("to_table"), r.get("to_column")
                if ft == table_name and tt in local_tables:
                    local_edges.append(f"{ft}.{fc} -> {tt}.{tc}")
                if tt == table_name and ft in local_tables:
                    local_edges.append(f"{ft}.{fc} -> {tt}.{tc}")

            if local_edges:
                # de-dupe while preserving order
                uniq: list[str] = []
                seen_e = set()
                for e in local_edges:
                    if e not in seen_e:
                        uniq.append(e)
                        seen_e.add(e)
                lines.append("- Relationships:")
                for e in uniq:
                    lines.append(f"  - {e}")

            lines.append("")

        return "\n".join(lines).strip() + "\n"
