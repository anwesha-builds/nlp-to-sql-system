import time

from fastapi import APIRouter
from pydantic import BaseModel

from app.db.engine import engine
from app.services.query_service import QueryService

router = APIRouter()


class QueryRequest(BaseModel):
	query: str


@router.post("/query")
def run_query(payload: QueryRequest) -> dict[str, object]:
	start = time.perf_counter()
	service = QueryService(engine)

	result = service.run_query(payload.query)
	latency_ms = int((time.perf_counter() - start) * 1000)

	sql = result.get("sql") or result.get("failed_sql") or ""
	rows = result.get("rows") if isinstance(result.get("rows"), list) else []
	retrieved_tables = result.get("retrieved_tables") if isinstance(result.get("retrieved_tables"), list) else []
	repair_attempts = int(result.get("repair_attempts") or 0)
	error = result.get("error")
	success = bool(not error and rows is not None)

	return {
		"sql": sql,
		"rows": rows,
		"retrieved_tables": retrieved_tables,
		"latency_ms": latency_ms,
		"repair_attempts": repair_attempts,
		"success": success,
		"error": error,
	}
