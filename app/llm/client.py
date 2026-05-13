import re
import logging
from typing import Any

import requests

logger = logging.getLogger(__name__)

class OpenAISQLGenerator:
    def __init__(self, model: str = "qwen2.5:3b"):        
        self.model = model
        self.base_url = "http://localhost:11434/api/generate"

    def generate_sql(
        self,
        user_query: str,
        schema: dict[str, Any],
        semantic_context: str | None = None,
    ) -> str:
        schema_block, rel_block = self._format_schema_for_prompt(schema)
        semantic_block = (semantic_context or "").strip() or "(none)"
        prompt = f"""
Generate ONE valid SQLite SELECT query.

Use ONLY tables and columns from the schema.

Allowed relationships:
{rel_block}

Schema:
{schema_block}

Question:
{user_query}

Return ONLY SQL.
"""

#         prompt = f"""You are a SQL generator. Return ONLY ONE SQL query.

# HARD RULES (must follow):
# - Output SQL only. No markdown. No commentary.
# - Must be a single read-only SELECT query (WITH ... SELECT allowed).
# - Do NOT use INSERT/UPDATE/DELETE/MERGE/DDL.
# - Use ONLY identifiers (tables/columns) that appear in the provided schema block.
# - Joins are RESTRICTED:
#   - You may join tables ONLY using the foreign-key relationships listed in RELATIONSHIPS.
#   - Every JOIN must have an ON clause that matches one of the listed relationships exactly (direction can be reversed).
#   - If a requested join path is not supported by RELATIONSHIPS, DO NOT guess; instead return: SELECT 1 WHERE 1=0
# - Prefer explicit column lists (avoid SELECT *) unless user explicitly asks.
# - Add a reasonable LIMIT (e.g., 100) unless the user asks for all rows or an aggregate.

# SCHEMA (tables + columns):
# {schema_block}

# RELATIONSHIPS (allowed join edges):
# {rel_block}

# SEMANTIC CONTEXT (hints; never add identifiers not in SCHEMA):
# {semantic_block}

# USER QUESTION:
# {user_query}

# Self-check before final SQL:
# - Every table exists in SCHEMA.
# - Every column exists under its table in SCHEMA.
# - Every JOIN uses only an allowed relationship from RELATIONSHIPS.
# """
        logger.info("llm_generate_request model=%s prompt_len=%s", self.model, len(prompt))
        response = requests.post(
            self.base_url,
            json={
                "model": self.model,
                "prompt": prompt,
                "stream": False,
            },
            timeout=120
        )
        logger.info("llm_generate_response status=%s", response.status_code)
        result = response.json()

        if "response" not in result:
            raise ValueError(f"Ollama error: {result}")

        sql = self._clean_sql(result["response"])
        self._enforce_select_only(sql)
        return sql

    @staticmethod
    def _format_schema_for_prompt(schema: dict[str, Any]) -> tuple[str, str]:
        """
        Expected (recommended) schema shape:
        {
          "tables": {
            "orders": {
              "columns": {"id": "int", "customer_id": "int", "total": "numeric"},
              "primary_key": ["id"],
              "foreign_keys": [{"column":"customer_id","ref_table":"customers","ref_column":"id"}]
            },
            "customers": {"columns": {"id":"int","name":"text"}, "primary_key":["id"]}
          }
        }

        Tolerates simpler shapes like:
          {"orders": {"columns": {...}, "foreign_keys":[...]}, "customers": {...}}
        """
        tables = schema.get("tables") if isinstance(schema.get("tables"), dict) else schema
        if not isinstance(tables, dict) or not tables:
            raise ValueError("schema must be a non-empty dict (prefer { 'tables': {...} }).")

        lines: list[str] = []
        rels: list[str] = []

        for table_name, tdef in tables.items():
            if not isinstance(tdef, dict):
                continue

            cols = tdef.get("columns", {})
            if not isinstance(cols, dict):
                cols = {}

            pk = tdef.get("primary_key") or tdef.get("pk") or []
            if isinstance(pk, str):
                pk = [pk]
            if not isinstance(pk, list):
                pk = []

            lines.append(f"- {table_name}")
            if pk:
                lines.append(f"  PK: ({', '.join(pk)})")
            if cols:
                lines.append("  Columns:")
                for col, ctype in cols.items():
                    ctype_s = str(ctype) if ctype is not None else "unknown"
                    lines.append(f"    - {col}: {ctype_s}")

            fks = tdef.get("foreign_keys") or tdef.get("fks") or []
            if isinstance(fks, dict):
                fks = [fks]
            if isinstance(fks, list):
                for fk in fks:
                    if not isinstance(fk, dict):
                        continue
                    col = fk.get("column") or fk.get("from")
                    rt = fk.get("ref_table") or fk.get("to_table") or fk.get("table")
                    rc = fk.get("ref_column") or fk.get("to_column") or fk.get("column_ref")
                    if col and rt and rc:
                        rels.append(f"- {table_name}.{col} -> {rt}.{rc}")

        schema_block = "\n".join(lines).strip() or "(no tables found)"
        rel_block = "\n".join(rels).strip() or "(no foreign keys provided; avoid joins)"
        return schema_block, rel_block

    @staticmethod
    def _clean_sql(text: str) -> str:
        s = text.strip()

        # Remove markdown fences
        s = re.sub(r"^```(?:sql)?\s*", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*```$", "", s)

        # Extract first SELECT/WITH query
        match = re.search(
            r"((WITH\b[\s\S]+?SELECT\b[\s\S]+?;)|(SELECT\b[\s\S]+?;))",
            s,
            flags=re.IGNORECASE,
        )

        if match:
            return match.group(1).strip()

        return s.strip()

    @staticmethod
    def _enforce_select_only(sql: str) -> None:
        head = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL).strip()
        if not re.match(r"^(with\b[\s\S]+?\)\s*)?select\b", head, flags=re.IGNORECASE):
            raise ValueError(f"Model did not return a SELECT query: {sql[:120]!r}")
        banned = r"\b(insert|update|delete|merge|create|drop|alter|truncate|grant|revoke)\b"
        if re.search(banned, head, flags=re.IGNORECASE):
            raise ValueError("Non-SELECT keywords detected in generated SQL.")
    

    def repair_sql(
        self,
        user_query: str,
        failed_sql: str,
        error_message: str,
        schema: dict[str, Any] | None = None,
        semantic_context: str | None = None,
    ) -> str:
        """Repair a failed SQL query using the DB error message.

        Required inputs: user_query, failed_sql, error_message.
        Provide `schema` when available to reduce hallucinations.
        """
        semantic_block = (semantic_context or "").strip() or "(none)"

        if schema is not None:
            schema_block, rel_block = self._format_schema_for_prompt(schema)
            schema_rules = "Use ONLY identifiers (tables/columns) that appear in the provided schema block."
        else:
            schema_block, rel_block = "(schema not provided)", "(relationships not provided)"
            schema_rules = (
                "Do NOT invent new tables/columns. Prefer using the same tables/columns as in FAILED_SQL unless required by the error."
            )

        prompt = f"""You are a SQL REPAIR assistant. Return ONLY ONE corrected SQL query.

You are given a user question, a SQL query that failed, and the database error. Fix the SQL so it executes and still answers the question.

HARD RULES (must follow):
- Output SQL only. No markdown. No commentary.
- Must be a single read-only SELECT query (WITH ... SELECT allowed).
- Do NOT use INSERT/UPDATE/DELETE/MERGE/DDL.
- {schema_rules}
- Joins are RESTRICTED:
  - You may join tables ONLY using the foreign-key relationships listed in RELATIONSHIPS.
  - Every JOIN must have an ON clause that matches one of the listed relationships exactly (direction can be reversed).
  - If a requested join path is not supported by RELATIONSHIPS, DO NOT guess; instead return: SELECT 1 WHERE 1=0
- Prefer explicit column lists (avoid SELECT *) unless the user explicitly asks.
- Add a reasonable LIMIT (e.g., 100) unless the user asks for all rows or an aggregate.

SCHEMA (tables + columns):
{schema_block}

RELATIONSHIPS (allowed join edges):
{rel_block}

SEMANTIC CONTEXT (hints; never add identifiers not in SCHEMA):
{semantic_block}

USER QUESTION:
{user_query}

FAILED SQL:
{failed_sql}

DATABASE ERROR:
{error_message}

Self-check before final SQL:
- It is a single SELECT.
- Every table/column exists in SCHEMA.
- Every JOIN uses only an allowed relationship from RELATIONSHIPS.
- It directly addresses the DATABASE ERROR.
"""

        logger.info("llm_repair_request model=%s prompt_len=%s", self.model, len(prompt))
        response = requests.post(
            self.base_url,
            json={
                "model": self.model,
                "prompt": prompt,
                "stream": False,
            },
            timeout=120
        )
        logger.info("llm_repair_response status=%s", response.status_code)
        result = response.json()

        if "response" not in result:
            raise ValueError(f"Ollama error: {result}")

        sql = self._clean_sql(result["response"])
        self._enforce_select_only(sql)
        return sql
