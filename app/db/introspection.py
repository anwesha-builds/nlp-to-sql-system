from sqlalchemy import inspect

# Look inside the database and create a structured summary of it
def get_schema(engine) -> dict:
    inspector = inspect(engine) #Extracts the database schema using SQLAlchemy's inspector."""
                                #Creates an 'Inspector'object to read the database's table of contents (tables, columns, and keys).
                                #This helps the LLM understand the schema so it doesn't have to "guess" the structure.
    schema = {}

    try:
        for table_name in inspector.get_table_names():
            columns = []
            for column in inspector.get_columns(table_name):
                col_name = column["name"]
                col_type = str(column["type"])
                columns.append(f"{col_name} ({col_type})")

            foreign_keys = []
            for fk in inspector.get_foreign_keys(table_name):
                foreign_keys.append({
                    "column": fk["constrained_columns"],
                    "ref_table": fk["referred_table"],
                    "ref_column": fk["referred_columns"]
                })  # {"column": ["user_id"], "ref_table": "users", "ref_column": ["id"]}

            schema[table_name] = {
                "columns": columns,
                "foreign_keys": foreign_keys
            }

        return schema

    except Exception as e:
        raise RuntimeError(f"Schema extraction failed: {e}")