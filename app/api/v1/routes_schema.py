from fastapi import APIRouter

from app.services.schema_service import SchemaService

router = APIRouter()


@router.get("/schema")
def get_schema() -> dict[str, object]:
	schema_service = SchemaService()
	schema = schema_service.get_normalized_schema()
	return {"schema": schema}
