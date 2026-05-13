import re
from dataclasses import dataclass
from typing import Any, Iterable


class SQLValidationError(ValueError):
    """Raised when SQL references unknown/invalid schema identifiers."""


_IDENT = r'(?:[A-Za-z_][\w$]*|"[^"]+"|`[^`]+`|\[[^\]]+\])'
_QUAL_IDENT = rf'{_IDENT}(?:\s*\.\s*{_IDENT})*'

_SQL_KEYWORDS = {
    "select",
    "from",
    "where",
    "join",
    "inner",
    "left",
    "right",
    "full",
    "cross",
    "on",
    "group",
    "by",
    "having",
    "order",
    "limit",
    "offset",
    "union",
    "all",
    "distinct",
    "as",
    "and",
    "or",
    "not",
    "null",
    "is",
    "in",
    "exists",
    "case",
    "when",
    "then",
    "else",
    "end",
    "asc",
    "desc",
    "with",
}


@dataclass(frozen=True)
class ColumnRef:
    qualifier: str | None  # table name or alias
    name: str


class SQLValidator:
    """Best-effort SQL schema validator.

    It validates:
    - table identifiers in FROM/JOIN
    - qualified column references (t.col)
    - unqualified SELECT-list columns (col) if resolvable

    It raises SQLValidationError on unknown or ambiguous identifiers.
    """

    def extract_table_names(self, sql: str) -> set[str]:
        cleaned = self._strip_comments(sql)

        tables: set[str] = set()
        alias_map: dict[str, str] = {}

        pattern = re.compile(
            r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w]*)\s*(?:AS\s+)?([A-Za-z_][\w]*)?",
            re.IGNORECASE,
        )

        for match in pattern.finditer(cleaned):
            table = match.group(1)
            alias = match.group(2)

            if table:
                tables.add(table)

            if alias and alias.upper() not in {
                "WHERE", "GROUP", "ORDER", "LIMIT", "JOIN", "ON"
            }:
                alias_map[alias] = table

        self._last_alias_map = alias_map
        self._last_tables = tables
        self._last_ctes = set()

        return tables

    def extract_column_refs(self, sql: str) -> set[ColumnRef]:
        cleaned = self._strip_comments(sql)
        refs: set[ColumnRef] = set()

        # Qualified refs anywhere: a.b or schema.a.b -> qualifier=a, col=b
        qual_pat = re.compile(rf'({_IDENT}(?:\s*\.\s*{_IDENT})+)', re.IGNORECASE)
        for m in qual_pat.finditer(cleaned):
            raw = m.group(1)
            parts = [self._normalize_identifier(p) for p in re.split(r"\s*\.\s*", raw)]
            parts = [p for p in parts if p]
            if len(parts) < 2:
                continue
            qualifier = parts[-2]
            col = parts[-1]
            if col == "*":
                continue
            refs.add(ColumnRef(qualifier=qualifier, name=col))

        # Unqualified refs from the top-level SELECT list (best-effort)
        select_list = self._extract_top_level_select_list(cleaned)
        if select_list:
            for expr in self._split_top_level_commas(select_list):
                expr = expr.strip()
                if not expr or expr == "*":
                    continue

                # Remove trailing alias
                expr_wo_alias = re.sub(r"\s+as\s+" + _IDENT + r"\s*$", "", expr, flags=re.IGNORECASE)
                expr_wo_alias = re.sub(r"\s+" + _IDENT + r"\s*$", "", expr_wo_alias, flags=re.IGNORECASE)

                # Skip expressions that already contain qualified refs like users.age
                if "." in expr_wo_alias:
                    continue
                for tok in re.findall(_IDENT, expr_wo_alias):
                    norm = self._normalize_identifier(tok)

                    if not norm or norm.lower() in _SQL_KEYWORDS:
                        continue

                    # Skip function names
                    if re.search(rf'\b{re.escape(tok)}\b\s*\(', expr_wo_alias):
                        continue

                    refs.add(ColumnRef(qualifier=None, name=norm))

        return refs

    def validate(self, sql: str, schema: dict[str, Any]) -> None:
        tables_in_schema, cols_in_schema = self._schema_sets(schema)

        tables_used = self.extract_table_names(sql)

        alias_map: dict[str, str] = getattr(self, "_last_alias_map", {})

        ctes: set[str] = getattr(self, "_last_ctes", set())

        unknown_tables = sorted(t for t in tables_used if t not in tables_in_schema)
        if unknown_tables:
            raise SQLValidationError(f"Unknown table(s): {', '.join(unknown_tables)}")

        col_refs = self.extract_column_refs(sql)

        for ref in col_refs:
            col = ref.name
            if col == "*":
                continue

            if ref.qualifier:
                q = ref.qualifier
                table = alias_map.get(q) or q
                if table in ctes:
                    continue  # can't validate CTE columns without deeper parsing
                if table not in tables_in_schema:
                    raise SQLValidationError(f"Unknown table/alias qualifier '{q}' in '{q}.{col}'")
                if col not in cols_in_schema.get(table, set()):
                    raise SQLValidationError(f"Unknown column '{col}' on table '{table}'")
            else:
                candidates = [t for t in tables_used if col in cols_in_schema.get(t, set())]
                if len(candidates) == 0:
                    raise SQLValidationError(f"Unknown unqualified column '{col}'")
                if len(candidates) > 1:
                    raise SQLValidationError(
                        f"Ambiguous unqualified column '{col}' (could be: {', '.join(sorted(candidates))})"
                    )

    @staticmethod
    def _schema_sets(schema: dict[str, Any]) -> tuple[set[str], dict[str, set[str]]]:
        tables_obj = schema.get("tables") if isinstance(schema, dict) else None
        tables = tables_obj if isinstance(tables_obj, dict) else schema
        if not isinstance(tables, dict):
            return set(), {}

        table_names: set[str] = set()
        cols_by_table: dict[str, set[str]] = {}

        for tname, tdef in tables.items():
            if not isinstance(tname, str):
                continue
            tn = SQLValidator._normalize_identifier(tname)
            if not tn:
                continue

            table_names.add(tn)
            cols: set[str] = set()

            if isinstance(tdef, dict):
                c = tdef.get("columns")
                if isinstance(c, dict):
                    cols.update(SQLValidator._normalize_identifier(k) for k in c.keys())
                elif isinstance(c, list):
                    for item in c:
                        if not isinstance(item, str):
                            continue
                        m = re.match(r"^\s*([^()]+?)\s*\(([^()]+)\)\s*$", item)
                        cols.add(SQLValidator._normalize_identifier(m.group(1) if m else item))

            cols_by_table[tn] = {x for x in cols if x}

        return table_names, cols_by_table

    @staticmethod
    def _strip_comments(sql: str) -> str:
        sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        sql = re.sub(r"--.*?$", " ", sql, flags=re.MULTILINE)
        return sql

    @staticmethod
    def _normalize_identifier(token: str) -> str:
        t = token.strip()
        if not t:
            return ""

        if t[0] == "[" and t.endswith("]"):
            t = t[1:-1]
        elif t[0] in ('"', "`") and t.endswith(t[0]):
            t = t[1:-1]

        return t.strip()

    @staticmethod
    def _extract_cte_names(sql: str) -> set[str]:
        if not re.match(r"\s*with\b", sql, flags=re.IGNORECASE):
            return set()

        ctes: set[str] = set()
        pat = re.compile(rf"\bwith\b\s+({_IDENT})\s+\bas\b|,\s*({_IDENT})\s+\bas\b", re.IGNORECASE)
        for mm in pat.finditer(sql):
            name = mm.group(1) or mm.group(2)
            if name:
                ctes.add(SQLValidator._normalize_identifier(name))
        return ctes

    @staticmethod
    def _extract_from_segment(sql: str) -> str:
        m = re.search(r"\bfrom\b", sql, flags=re.IGNORECASE)
        if not m:
            return ""
        start = m.end()
        tail = sql[start:]
        end_m = re.search(r"\b(where|group\s+by|having|order\s+by|limit|union|offset)\b", tail, flags=re.IGNORECASE)
        return tail[: end_m.start()] if end_m else tail

    @staticmethod
    def _extract_top_level_select_list(sql: str) -> str:
        m = re.search(r"\bselect\b", sql, flags=re.IGNORECASE)
        if not m:
            return ""

        i = m.end()
        depth = 0
        in_sq = False
        in_dq = False

        def from_at(pos: int) -> bool:
            return re.match(r"\bfrom\b", sql[pos:], flags=re.IGNORECASE) is not None

        while i < len(sql):
            ch = sql[i]
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq and not in_dq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth = max(0, depth - 1)
                elif depth == 0 and from_at(i):
                    return sql[m.end() : i].strip()
            i += 1

        return ""

    @staticmethod
    def _split_top_level_commas(s: str) -> Iterable[str]:
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        in_sq = False
        in_dq = False

        for ch in s:
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq and not in_dq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth = max(0, depth - 1)
                elif ch == "," and depth == 0:
                    parts.append("".join(buf))
                    buf = []
                    continue
            buf.append(ch)

        if buf:
            parts.append("".join(buf))

        return parts
