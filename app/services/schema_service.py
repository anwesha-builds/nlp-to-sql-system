from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Iterable


class SchemaServiceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Relationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    relationship_type: str | None = None
    description: str | None = None

    def as_foreign_key(self) -> dict[str, str]:
        return {"column": self.from_column, "ref_table": self.to_table, "ref_column": self.to_column}


class SchemaService:
    """Production-style schema metadata service for NLP-to-SQL.

    Loads metadata from app/data/schema_metadata.json and exposes:
    - normalized schema format compatible with SQLValidator
    - relationships for join reasoning / retrieval
    - helper methods for table lookup and semantic table documents

    No embeddings/vector index are implemented here (retriever will consume this service later).
    """

    def __init__(self, metadata_path: str | os.PathLike[str] | None = None):
        self._path = Path(metadata_path) if metadata_path else self._default_metadata_path()
        self._lock = RLock()
        self._loaded = False
        self._mtime_ns: int | None = None

        self._raw: dict[str, Any] = {}
        self._tables_by_name: dict[str, dict[str, Any]] = {}
        self._relationships: list[Relationship] = []
        self._normalized_schema: dict[str, Any] = {"tables": {}}

    @staticmethod
    def _default_metadata_path() -> Path:
        # app/services/schema_service.py -> app/data/schema_metadata.json
        return Path(__file__).resolve().parents[1] / "data" / "schema_metadata.json"

    def get_normalized_schema(self) -> dict[str, Any]:
        """Return normalized schema compatible with the existing SQLValidator."""
        self._ensure_loaded()
        # return a shallow copy to prevent accidental mutation
        return {"tables": dict(self._normalized_schema.get("tables", {}))}

    def get_table(self, table_name: str) -> dict[str, Any] | None:
        """Return raw table metadata for a given table_name (or None if missing)."""
        self._ensure_loaded()
        return self._tables_by_name.get(table_name)

    def get_relationships(self) -> list[dict[str, Any]]:
        """Return relationships as list of dicts (stable, JSON-friendly)."""
        self._ensure_loaded()
        return [
            {
                "from_table": r.from_table,
                "from_column": r.from_column,
                "to_table": r.to_table,
                "to_column": r.to_column,
                "relationship_type": r.relationship_type,
                "description": r.description,
            }
            for r in self._relationships
        ]

    def get_related_tables(self, table_names: Iterable[str]) -> set[str]:
        """Return one-hop related tables based on relationships (includes input tables)."""
        self._ensure_loaded()
        seeds = {t for t in table_names if t}
        related = set(seeds)

        for r in self._relationships:
            if r.from_table in seeds:
                related.add(r.to_table)
            if r.to_table in seeds:
                related.add(r.from_table)

        return related

    def build_table_document(self, table_name: str) -> str:
        """Build semantic retrieval text for a single table.

        Includes: description, aliases, columns, relationships, business purpose,
        and common metrics if available.
        """
        self._ensure_loaded()
        tbl = self._tables_by_name.get(table_name)
        if not tbl:
            raise SchemaServiceError(f"Unknown table '{table_name}'")

        lines: list[str] = []
        lines.append(f"Table: {table_name}")

        desc = tbl.get("description")
        if desc:
            lines.append(f"Description: {desc}")

        bp = tbl.get("business_purpose")
        if bp:
            lines.append(f"Business purpose: {bp}")

        aliases = tbl.get("aliases")
        if isinstance(aliases, list) and aliases:
            lines.append("Aliases: " + ", ".join(str(a) for a in aliases if a))

        # Columns
        cols = tbl.get("columns")
        if isinstance(cols, list) and cols:
            lines.append("Columns:")
            for c in cols:
                if not isinstance(c, dict):
                    continue
                name = c.get("name")
                ctype = c.get("type")
                cdesc = c.get("description")
                if name and ctype:
                    if cdesc:
                        lines.append(f"- {name} ({ctype}) — {cdesc}")
                    else:
                        lines.append(f"- {name} ({ctype})")

        # Relationships (both incoming + outgoing)
        rels_out = [r for r in self._relationships if r.from_table == table_name]
        rels_in = [r for r in self._relationships if r.to_table == table_name]
        if rels_out or rels_in:
            lines.append("Relationships:")
            for r in rels_out:
                extra = f" ({r.relationship_type})" if r.relationship_type else ""
                d = f" — {r.description}" if r.description else ""
                lines.append(f"- {r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}{extra}{d}")
            for r in rels_in:
                extra = f" ({r.relationship_type})" if r.relationship_type else ""
                d = f" — {r.description}" if r.description else ""
                lines.append(f"- {r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}{extra}{d}")

        # Business rules: include rules that mention this table if possible
        rules = self._raw.get("business_rules")
        if isinstance(rules, list):
            matched = [str(x) for x in rules if isinstance(x, str) and table_name in x]
            if matched:
                lines.append("Business rules:")
                for r in matched:
                    lines.append(f"- {r}")

        # Common metrics: prefer per-table if present, otherwise include global list
        metrics = tbl.get("common_metrics")
        if not (isinstance(metrics, list) and metrics):
            nlp = self._raw.get("nlp_metadata")
            metrics = nlp.get("common_metrics") if isinstance(nlp, dict) else None
        if isinstance(metrics, list) and metrics:
            lines.append("Common metrics:")
            for m in metrics:
                if m:
                    lines.append(f"- {m}")

        return "\n".join(lines).strip() + "\n"

    # -----------------
    # Internal loading
    # -----------------

    def _ensure_loaded(self) -> None:
        with self._lock:
            try:
                stat = self._path.stat()
            except FileNotFoundError as e:
                raise SchemaServiceError(f"Schema metadata file not found: {self._path}") from e

            if self._loaded and self._mtime_ns == stat.st_mtime_ns:
                return

            self._raw = self._load_json(self._path)
            self._tables_by_name = self._index_tables(self._raw)
            self._relationships = self._parse_relationships(self._raw, self._tables_by_name)
            self._normalized_schema = self._build_normalized_schema(self._tables_by_name, self._relationships)

            self._loaded = True
            self._mtime_ns = stat.st_mtime_ns

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
        except Exception as e:
            raise SchemaServiceError(f"Failed to load schema metadata JSON: {path}. {e}") from e
        if not isinstance(data, dict):
            raise SchemaServiceError(f"Schema metadata must be a JSON object at top level: {path}")
        return data

    @staticmethod
    def _index_tables(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
        tables = raw.get("tables")
        if not isinstance(tables, list):
            return {}

        out: dict[str, dict[str, Any]] = {}
        for t in tables:
            if not isinstance(t, dict):
                continue
            name = t.get("table_name") or t.get("name")
            if isinstance(name, str) and name:
                out[name] = t
        return out

    @staticmethod
    def _parse_relationships(raw: dict[str, Any], tables_by_name: dict[str, dict[str, Any]]) -> list[Relationship]:
        rels: list[Relationship] = []

        # 1) Top-level relationships (preferred)
        raw_rels = raw.get("relationships")
        if isinstance(raw_rels, list):
            for r in raw_rels:
                if not isinstance(r, dict):
                    continue
                ft = r.get("from_table")
                fc = r.get("from_column")
                tt = r.get("to_table")
                tc = r.get("to_column")
                if all(isinstance(x, str) and x for x in (ft, fc, tt, tc)):
                    rels.append(
                        Relationship(
                            from_table=ft,
                            from_column=fc,
                            to_table=tt,
                            to_column=tc,
                            relationship_type=r.get("relationship_type") if isinstance(r.get("relationship_type"), str) else None,
                            description=r.get("description") if isinstance(r.get("description"), str) else None,
                        )
                    )

        # 2) Column-level foreign_key fields (merge in if missing)
        existing = {(r.from_table, r.from_column, r.to_table, r.to_column) for r in rels}
        for tname, tdef in tables_by_name.items():
            cols = tdef.get("columns")
            if not isinstance(cols, list):
                continue
            for c in cols:
                if not isinstance(c, dict):
                    continue
                fk = c.get("foreign_key")
                col_name = c.get("name")
                if not (isinstance(fk, str) and isinstance(col_name, str) and fk and col_name):
                    continue
                # format: "restaurants.restaurant_id"
                if "." not in fk:
                    continue
                ref_table, ref_col = fk.split(".", 1)
                key = (tname, col_name, ref_table, ref_col)
                if key in existing:
                    continue
                rels.append(Relationship(from_table=tname, from_column=col_name, to_table=ref_table, to_column=ref_col))
                existing.add(key)

        return rels

    @staticmethod
    def _build_normalized_schema(
        tables_by_name: dict[str, dict[str, Any]], relationships: list[Relationship]
    ) -> dict[str, Any]:
        tables_out: dict[str, Any] = {}

        fks_by_table: dict[str, list[dict[str, str]]] = {}
        for r in relationships:
            fks_by_table.setdefault(r.from_table, []).append(r.as_foreign_key())

        for tname, tdef in tables_by_name.items():
            cols_out: dict[str, str] = {}
            cols = tdef.get("columns")
            if isinstance(cols, list):
                for c in cols:
                    if not isinstance(c, dict):
                        continue
                    cname = c.get("name")
                    ctype = c.get("type")
                    if isinstance(cname, str) and cname and isinstance(ctype, str) and ctype:
                        cols_out[cname] = ctype

            tables_out[tname] = {
                "columns": cols_out,
                "foreign_keys": fks_by_table.get(tname, []),
            }

        return {"tables": tables_out}
