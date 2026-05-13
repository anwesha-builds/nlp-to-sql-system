import re
import logging
from typing import Any

import json
import hashlib
import redis

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.llm.client import OpenAISQLGenerator
from app.rag.context_builder import RetrievalContextBuilder
from app.rag.retriever import Retriever
from app.services.schema_service import SchemaService
from app.validation.schema_check import SQLValidationError, SQLValidator

logger = logging.getLogger(__name__)


class QueryService:
    def __init__(self, engine):
        self.engine = engine
        self.llm = OpenAISQLGenerator()
        self.validator = SQLValidator()

        # RAG components (loaded once, reused)
        self.schema_service = SchemaService()
        self.retriever = Retriever(self.schema_service)
        self.context_builder = RetrievalContextBuilder(self.schema_service, self.retriever)

        # ✅ Redis client initialized once
        self.cache = redis.Redis(host="localhost", port=6379, decode_responses=True)

    def run_query(self, user_query: str) -> dict[str, Any]:
        """Retrieve context -> generate SQL -> validate -> execute.

        Flow:
        - Build retrieval context (schema_subset + semantic_context)
        - Generate SELECT-only SQL with LLM
        - Validate SQL against schema_subset
        - Execute; on failure, repair once using (question + failed SQL + error)

        Notes:
        - Retrieval fallback exists so the service remains available even when the retriever/index
          is missing or unhealthy (e.g., FAISS/Ollama/index files issues). In that case we fall back
          to the full normalized schema and continue without semantic context.
        - Schema subset retrieval typically improves generation by reducing prompt size and limiting
          the model's available identifiers to relevant tables/columns.
        - Validation is still required even with RAG: retrieval can be imperfect and the model can
          still hallucinate identifiers or joins.
        """
        # --- RAG retrieval context (schema subset + semantic context) ---
        retrieval_mode = "rag"
        try:
            ctx = self.context_builder.build_context(user_query, top_k=1)
            schema_subset: dict[str, Any] = ctx.get("schema_subset", {"tables": {}})
            # semantic_context: str = ctx.get("semantic_context", "")
            semantic_context = ""
            retrieved_tables = ctx.get("retrieved_tables", [])
            expanded_tables = ctx.get("expanded_tables", [])
        except Exception as e:
            # Graceful degradation: proceed with full schema so the pipeline still works.
            retrieval_mode = "fallback_full_schema"
            logger.warning(
                "retrieval_failed; activating_fallback mode=%s reason=%s",
                retrieval_mode,
                e,
                exc_info=True,
            )
            try:
                schema_subset = self.schema_service.get_normalized_schema()
            except Exception as schema_e:
                # If even the local SchemaService cannot load metadata, we can't proceed.
                logger.error("schema_load_failed; cannot fallback reason=%s", schema_e, exc_info=True)
                return {"error": "retrieval_failed", "detail": str(e)}

            semantic_context = ""
            retrieved_tables = []
            expanded_tables = []

        subset_tables = schema_subset.get("tables", {}) if isinstance(schema_subset, dict) else {}
        subset_table_count = len(subset_tables) if isinstance(subset_tables, dict) else 0
        subset_col_count = 0
        if isinstance(subset_tables, dict):
            subset_col_count = sum(len(t.get("columns", {})) for t in subset_tables.values() if isinstance(t, dict))

        logger.info(
            "retrieval_context_built mode=%s retrieved_tables=%s expanded_tables=%s schema_tables=%s schema_columns=%s",
            retrieval_mode,
            retrieved_tables,
            expanded_tables,
            subset_table_count,
            subset_col_count,
        )

        # ✅ Generate cache key (user_query + schema_subset signature)
        schema_sig = self._schema_signature(schema_subset)
        cache_key = self._cache_key(user_query, schema_sig)

        base_response = {
            "retrieved_tables": retrieved_tables,
            "expanded_tables": expanded_tables,
        }

        # ✅ CACHE CHECK (skip LLM + DB execution on hit)
        try:
            cached = self.cache.get(cache_key)
            if cached:
                logger.info("cache_hit key=%s", cache_key)
                obj = json.loads(cached)
                # Backfill fields added later so evaluation metrics remain consistent
                if isinstance(obj, dict):
                    attempt = obj.get("attempt")
                    if "repair_attempts" not in obj and isinstance(attempt, int):
                        obj["repair_attempts"] = max(0, attempt - 1)
                    if "repaired_sql" not in obj and isinstance(obj.get("repair_attempts"), int):
                        obj["repaired_sql"] = obj.get("sql") if obj.get("repair_attempts", 0) > 0 else None
                    if "repair_succeeded" not in obj and isinstance(obj.get("repair_attempts"), int):
                        obj["repair_succeeded"] = bool(obj.get("repair_attempts", 0) > 0)
                    if "retrieved_tables" not in obj:
                        obj["retrieved_tables"] = retrieved_tables
                    if "expanded_tables" not in obj:
                        obj["expanded_tables"] = expanded_tables
                return {**base_response, **obj}
            logger.info("cache_miss key=%s", cache_key)
        except Exception as e:
            logger.warning("cache_read_error key=%s reason=%s", cache_key, e, exc_info=True)

        # Track repairs across the whole pipeline
        repair_attempts = 0
        repaired_sql: str | None = None

        # Attempt 1: generate SQL
        try:
            sql = self.llm.generate_sql(
                user_query=user_query,
                schema=schema_subset,
                semantic_context=semantic_context,
            )
        except Exception as e:
            # Common failure mode: model returns non-SELECT / malformed SQL and the client enforces SELECT-only.
            # Try a single repair pass before failing hard.
            logger.warning("sql_generation_failed; attempting_repair reason=%s", e, exc_info=True)
            try:
                repair_attempts += 1
                logger.info(
                    "repair_attempt trigger=generation attempt=%s repair_attempts=%s",
                    repair_attempts,
                    repair_attempts,
                )
                sql = self.llm.repair_sql(
                    user_query=user_query,
                    failed_sql="",
                    error_message=str(e),
                    schema=schema_subset,
                    semantic_context=semantic_context,
                )
                repaired_sql = sql
            except Exception as gen_e:
                return {
                    **base_response,
                    "error": "sql_generation_failed",
                    "detail": str(e),
                    "attempt": 1,
                    "repair_attempts": repair_attempts,
                    "repaired_sql": repaired_sql,
                    "repair_succeeded": False,
                    "repair_error": str(gen_e),
                }

        # Validate + execute, with up to 2 repair attempts total
        while True:
            attempt = repair_attempts + 1
            stripped = sql.strip()

            # Treat multi-statement and non-SELECT as validation failures so they can be repaired
            validation_error_msg = None
            if ";" in stripped.rstrip(";"):
                validation_error_msg = "Multiple statements are not allowed."
            elif not self._is_select_only(sql):
                validation_error_msg = "Only SELECT queries are allowed."

            if validation_error_msg:
                logger.warning(
                    "sql_validation_failed attempt=%s reason=%s sql=%r",
                    attempt,
                    validation_error_msg,
                    sql[:500],
                )

                if repair_attempts >= 2:
                    return {
                        **base_response,
                        "error": "sql_schema_invalid",
                        "detail": validation_error_msg,
                        "sql": sql,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

                # Repair attempt for validation issues
                failed_sql = sql
                logger.info(
                    "repair_attempt trigger=validator attempt=%s repair_attempts=%s",
                    attempt,
                    repair_attempts + 1,
                )
                try:
                    repair_attempts += 1
                    sql = self.llm.repair_sql(
                        user_query=user_query,
                        failed_sql=failed_sql,
                        error_message=validation_error_msg,
                        schema=schema_subset,
                        semantic_context=semantic_context,
                    )
                    repaired_sql = sql
                    continue
                except Exception as gen_e:
                    return {
                        **base_response,
                        "error": "sql_regeneration_failed",
                        "detail": str(gen_e),
                        "failed_sql": failed_sql,
                        "validation_error": validation_error_msg,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

            try:
                self.validator.validate(sql, schema_subset)
            except SQLValidationError as ve:
                error_msg = str(ve)
                logger.warning(
                    "sql_validation_failed attempt=%s reason=%s sql=%r",
                    attempt,
                    error_msg,
                    sql[:500],
                )

                if repair_attempts >= 2:
                    return {
                        **base_response,
                        "error": "sql_schema_invalid",
                        "detail": error_msg,
                        "sql": sql,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

                # Repair attempt
                failed_sql = sql
                logger.info(
                    "repair_attempt trigger=validator attempt=%s repair_attempts=%s",
                    attempt,
                    repair_attempts + 1,
                )
                try:
                    repair_attempts += 1
                    sql = self.llm.repair_sql(
                        user_query=user_query,
                        failed_sql=failed_sql,
                        error_message=error_msg,
                        schema=schema_subset,
                        semantic_context=semantic_context,
                    )
                    repaired_sql = sql
                    continue
                except Exception as gen_e:
                    return {
                        **base_response,
                        "error": "sql_regeneration_failed",
                        "detail": str(gen_e),
                        "failed_sql": failed_sql,
                        "validation_error": error_msg,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

            try:
                with self.engine.connect() as conn:
                    result = conn.execute(text(sql))
                    rows = [dict(r._mapping) for r in result.fetchall()]

                payload = {
                    **base_response,
                    "sql": sql,
                    "rows": rows,
                    "attempt": attempt,
                    "repair_attempts": repair_attempts,
                    "repaired_sql": repaired_sql,
                    "repair_succeeded": bool(repair_attempts > 0),
                }

                # ✅ CACHE STORE (only success)
                try:
                    self.cache.setex(cache_key, 3600, json.dumps(payload))
                except Exception as e:
                    logger.warning("cache_write_error key=%s reason=%s", cache_key, e, exc_info=True)

                return payload

            except SQLAlchemyError as e:
                error_msg = str(e)
                logger.warning(
                    "sql_execution_failed attempt=%s reason=%s sql=%r",
                    attempt,
                    error_msg,
                    sql[:500],
                )

                if repair_attempts >= 2:
                    return {
                        **base_response,
                        "error": "sql_execution_failed",
                        "detail": error_msg,
                        "sql": sql,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

                # Repair on execution failure
                failed_sql = sql
                logger.info(
                    "repair_attempt trigger=execution attempt=%s repair_attempts=%s",
                    attempt,
                    repair_attempts + 1,
                )
                try:
                    repair_attempts += 1
                    sql = self.llm.repair_sql(
                        user_query=user_query,
                        failed_sql=failed_sql,
                        error_message=error_msg,
                        schema=schema_subset,
                        semantic_context=semantic_context,
                    )
                    repaired_sql = sql
                    continue
                except Exception as gen_e:
                    return {
                        **base_response,
                        "error": "sql_regeneration_failed",
                        "detail": str(gen_e),
                        "failed_sql": failed_sql,
                        "db_error": error_msg,
                        "attempt": attempt,
                        "repair_attempts": repair_attempts,
                        "repaired_sql": repaired_sql,
                        "repair_succeeded": False,
                    }

        # Unreachable (loop always returns or continues)

    @staticmethod
    def _schema_signature(schema: dict[str, Any]) -> str:
        schema_str = json.dumps(schema, sort_keys=True)
        return hashlib.md5(schema_str.encode("utf-8")).hexdigest()

    @staticmethod
    def _cache_key(user_query: str, schema_signature: str) -> str:
        key_material = f"{user_query}{schema_signature}"
        return hashlib.md5(key_material.encode("utf-8")).hexdigest()

    @staticmethod
    def _is_select_only(sql: str) -> bool:
        s = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL).strip()

        if not re.match(r"^(with\b[\s\S]+?\)\s*)?select\b", s, flags=re.IGNORECASE):
            return False

        banned = r"\b(insert|update|delete|merge|create|drop|alter|truncate|grant|revoke)\b"
        return re.search(banned, s, flags=re.IGNORECASE) is None