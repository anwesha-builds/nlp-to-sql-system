from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# Allow running as: python tests\\evaluate_system.py
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.engine import engine  # noqa: E402
from app.rag.context_builder import RetrievalContextBuilder  # noqa: E402
from app.rag.retriever import Retriever  # noqa: E402
from app.services.query_service import QueryService  # noqa: E402
from app.services.schema_service import SchemaService  # noqa: E402


@dataclass
class StepResult:
    ok: bool
    latency_s: float
    detail: str | None = None


def _now() -> float:
    return time.perf_counter()


def _extract_json_from_output(stdout: str) -> dict[str, Any]:
    """Best-effort extraction of the result JSON from noisy stdout.

    Production code prints debug output (and SQLAlchemy echo may print SQL). This helper
    scans from the end and returns the last line that parses as JSON.
    """
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {"error": "parse_failed", "detail": "Could not parse JSON result from QueryService subprocess."}


def _run_queryservice_subprocess(user_query: str, timeout_s: float = 45.0) -> tuple[dict[str, Any], StepResult]:
    """Run QueryService.run_query in a separate Python process with a timeout.

    This keeps evaluation stable when the LLM endpoint is slow/unreachable (requests timeouts
    can otherwise stall the whole evaluation run).
    """
    code = r"""
import json
import logging
import sys

from app.db.engine import engine
from app.services.query_service import QueryService

# Reduce noisy output so stdout is easier to parse.
engine.echo = False
logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)

res = QueryService(engine).run_query(sys.argv[1])
print(json.dumps(res, ensure_ascii=False))
"""

    t0 = _now()
    try:
        p = subprocess.run(
            [sys.executable, "-c", code, user_query],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=float(timeout_s),
        )
        latency = _now() - t0
        result = _extract_json_from_output(p.stdout)
        ok = bool(result) and not result.get("error")
        detail = None
        if not ok:
            detail = (result.get("detail") or result.get("error") or "unknown")
        return result, StepResult(ok=ok, latency_s=latency, detail=detail)
    except subprocess.TimeoutExpired:
        latency = _now() - t0
        result = {"error": "queryservice_timeout", "detail": f"Timed out after {timeout_s}s"}
        return result, StepResult(ok=False, latency_s=latency, detail=result["detail"])
    except Exception as e:
        latency = _now() - t0
        result = {"error": "queryservice_subprocess_failed", "detail": str(e)}
        return result, StepResult(ok=False, latency_s=latency, detail=result["detail"])


def _safe_list(x: Any) -> list[str]:
    if isinstance(x, list):
        return [str(i) for i in x]
    return []


def _read_eval_queries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Missing eval file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("tests/eval_queries.json must be a JSON array")
    return [d for d in data if isinstance(d, dict)]


def _compare_tables(retrieved: list[str], expected: list[str]) -> dict[str, Any]:
    rset = set(retrieved)
    eset = set(expected)
    if not expected:
        return {"expected": expected, "retrieved": retrieved, "recall": 1.0, "exact_match": True}

    hit = len(rset & eset)
    recall = hit / max(1, len(eset))
    exact = rset == eset
    return {
        "expected": expected,
        "retrieved": retrieved,
        "hit": hit,
        "recall": recall,
        "exact_match": exact,
        "missing": sorted(eset - rset),
        "extra": sorted(rset - eset),
    }


def _infer_validation_success(result: dict[str, Any]) -> bool | None:
    """Infer validation success from QueryService output without modifying production code."""
    err = result.get("error")
    if not err:
        return True
    if err in {"sql_validation_failed", "sql_schema_invalid"}:
        return False
    # Generation errors or DB execution errors are not a validation verdict.
    return None


def _infer_execution_success(result: dict[str, Any]) -> bool:
    return bool(result and not result.get("error") and "rows" in result and "sql" in result)


def _infer_repair_attempts(result: dict[str, Any]) -> int:
    # Prefer explicit counter if present.
    ra = result.get("repair_attempts")
    if isinstance(ra, int):
        return max(0, ra)

    # Back-compat: attempt=N implies N-1 repairs on success.
    attempt = result.get("attempt")
    if isinstance(attempt, int) and attempt >= 1:
        return max(0, attempt - 1)

    # When regeneration itself fails, assume at least one repair was attempted.
    if result.get("error") == "sql_regeneration_failed":
        return 1

    return 0


def evaluate(eval_path: Path, out_path: Path) -> dict[str, Any]:
    schema_service = SchemaService()
    retriever = Retriever(schema_service)
    context_builder = RetrievalContextBuilder(schema_service, retriever)

    queries = _read_eval_queries(eval_path)

    per_query: list[dict[str, Any]] = []

    for idx, item in enumerate(queries, start=1):
        qid = str(item.get("id") or f"q{idx}")
        user_query = str(item.get("query") or "").strip()
        expected_tables = _safe_list(item.get("expected_tables"))

        if not user_query:
            per_query.append(
                {
                    "id": qid,
                    "query": user_query,
                    "error": "empty_query",
                }
            )
            continue

        # --- Step 1: Retriever.retrieve ---
        t0 = _now()
        retrieved_tables: list[str] = []
        expanded_tables: list[str] = []
        retrieve_results: list[dict[str, Any]] = []
        retrieve_ok = True
        retrieve_detail = None

        try:
            r = retriever.retrieve(user_query, top_k=int(item.get("top_k") or 3))
            retrieved_tables = _safe_list(r.get("tables"))
            expanded_tables = _safe_list(r.get("expanded_tables"))
            rr = r.get("results")
            retrieve_results = rr if isinstance(rr, list) else []
        except Exception as e:
            retrieve_ok = False
            retrieve_detail = str(e)

        retrieve_latency = _now() - t0
        step_retrieve = StepResult(ok=retrieve_ok, latency_s=retrieve_latency, detail=retrieve_detail)

        # --- Step 2: RetrievalContextBuilder.build_context ---
        t1 = _now()
        context_ok = True
        context_detail = None
        schema_subset: dict[str, Any] = {"tables": {}}
        semantic_context = ""

        try:
            ctx = context_builder.build_context(user_query, top_k=int(item.get("top_k") or 3))
            schema_subset = ctx.get("schema_subset") if isinstance(ctx.get("schema_subset"), dict) else {"tables": {}}
            semantic_context = str(ctx.get("semantic_context") or "")
        except Exception as e:
            context_ok = False
            context_detail = str(e)

        context_latency = _now() - t1
        step_context = StepResult(ok=context_ok, latency_s=context_latency, detail=context_detail)

        # --- Step 3: QueryService.run_query ---
        # Run in a subprocess with a per-query timeout for stability.
        # Default timeout must exceed the LLM client's request timeout (and possible repairs)
        # or evaluation will record queryservice_timeout instead of a real QueryService error/result.
        timeout_s = float(item.get("queryservice_timeout_s") or 180.0)
        qs_result, step_qs = _run_queryservice_subprocess(user_query, timeout_s=timeout_s)

        generated_sql = qs_result.get("sql") or qs_result.get("failed_sql")

        per_query.append(
            {
                "id": qid,
                "query": user_query,
                "expected_tables": expected_tables,
                "tables": {
                    "retrieved": retrieved_tables,
                    "expanded": expanded_tables,
                    "comparison": _compare_tables(retrieved_tables, expected_tables),
                },
                "retriever": {
                    "ok": step_retrieve.ok,
                    "latency_s": step_retrieve.latency_s,
                    "detail": step_retrieve.detail,
                    "results": retrieve_results,
                },
                "context_builder": {
                    "ok": step_context.ok,
                    "latency_s": step_context.latency_s,
                    "detail": step_context.detail,
                    "schema_subset_tables": list((schema_subset.get("tables") or {}).keys())
                    if isinstance(schema_subset.get("tables"), dict)
                    else [],
                    "semantic_context_len": len(semantic_context),
                },
                "query_service": {
                    "ok": step_qs.ok,
                    "latency_s": step_qs.latency_s,
                    "detail": step_qs.detail,
                    "timeout_s": timeout_s,
                    "generated_sql": generated_sql,
                    "validation_success": _infer_validation_success(qs_result),
                    "execution_success": _infer_execution_success(qs_result),
                    "repair_attempts": _infer_repair_attempts(qs_result),
                    "result": qs_result,
                },
            }
        )

    # Summary
    recall_vals = [
        float((q.get("tables") or {}).get("comparison", {}).get("recall", 0.0))
        for q in per_query
        if isinstance((q.get("tables") or {}).get("comparison"), dict)
    ]
    exact_vals = [
        bool((q.get("tables") or {}).get("comparison", {}).get("exact_match", False))
        for q in per_query
        if isinstance((q.get("tables") or {}).get("comparison"), dict)
    ]

    exec_success_vals = [bool((q.get("query_service") or {}).get("execution_success")) for q in per_query]
    repair_attempt_vals = [int((q.get("query_service") or {}).get("repair_attempts") or 0) for q in per_query]
    qs_lat_vals = [float((q.get("query_service") or {}).get("latency_s") or 0.0) for q in per_query]

    summary = {
        "total": len(per_query),
        "retrieval": {
            "avg_recall": statistics.mean(recall_vals) if recall_vals else 0.0,
            "exact_match_rate": (sum(1 for x in exact_vals if x) / len(exact_vals)) if exact_vals else 0.0,
        },
        "sql": {
            "success_rate": (sum(1 for x in exec_success_vals if x) / len(exec_success_vals))
            if exec_success_vals
            else 0.0,
            "repair_frequency": (sum(1 for n in repair_attempt_vals if n > 0) / len(repair_attempt_vals))
            if repair_attempt_vals
            else 0.0,
            "avg_repair_attempts": statistics.mean(repair_attempt_vals) if repair_attempt_vals else 0.0,
        },
        "latency": {
            "avg_queryservice_s": statistics.mean(qs_lat_vals) if qs_lat_vals else 0.0,
            "p50_queryservice_s": statistics.median(qs_lat_vals) if qs_lat_vals else 0.0,
            "p95_queryservice_s": (sorted(qs_lat_vals)[max(0, int(0.95 * len(qs_lat_vals)) - 1)])
            if qs_lat_vals
            else 0.0,
        },
    }

    out = {"summary": summary, "results": per_query}
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    return out


def _print_summary(summary: dict[str, Any]) -> None:
    total = summary.get("total", 0)
    retrieval = summary.get("retrieval", {})
    sql = summary.get("sql", {})
    lat = summary.get("latency", {})

    print("\n=== Evaluation Summary ===")
    print(f"Total queries: {total}")
    print(
        "Retrieval accuracy: avg_recall={:.3f} exact_match_rate={:.3f}".format(
            float(retrieval.get("avg_recall", 0.0)),
            float(retrieval.get("exact_match_rate", 0.0)),
        )
    )
    print(
        "SQL success rate: {:.3f} | repair frequency: {:.3f} | avg repair attempts: {:.3f}".format(
            float(sql.get("success_rate", 0.0)),
            float(sql.get("repair_frequency", 0.0)),
            float(sql.get("avg_repair_attempts", 0.0)),
        )
    )
    print(
        "Avg latency (QueryService): {:.3f}s | p50: {:.3f}s | p95: {:.3f}s".format(
            float(lat.get("avg_queryservice_s", 0.0)),
            float(lat.get("p50_queryservice_s", 0.0)),
            float(lat.get("p95_queryservice_s", 0.0)),
        )
    )


if __name__ == "__main__":
    eval_path = ROOT / "tests" / "eval_queries.json"
    out_path = ROOT / "tests" / "eval_results.json"

    results = evaluate(eval_path, out_path)
    _print_summary(results.get("summary", {}))
    print(f"\nWrote: {out_path}")
