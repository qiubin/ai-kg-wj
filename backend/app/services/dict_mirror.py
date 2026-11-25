"""Business dictionary rows and contextual references used by extraction."""

import json
from collections import defaultdict
from typing import Any

from app.db.database import utc_now
from app.services.dict_sources import parse_knowledge_aliases, derive_stripped_aliases
from app.services.dict_synonyms import split_synonyms


def ensure_mirror(conn: Any) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms (id TEXT PRIMARY KEY, "
        "code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
        "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(nlp_lexicon_terms)")}
    for name, default in (("business_id", ""), ("metadata_json", "{}")):
        if name not in columns:
            conn.execute(f"ALTER TABLE nlp_lexicon_terms ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_lexicon_business ON nlp_lexicon_terms(category, business_id)")


def read_source(cur: Any, source: Any, limit: int) -> list[dict]:
    from app.services.dict_sources import KnowledgeTableSource

    def query(sql: str, **params: Any) -> list:
        if limit:
            sql = f"SELECT * FROM ({sql}) WHERE ROWNUM <= {int(limit)}"
        return cur.execute(sql, **params).fetchall()

    category = source.category
    if isinstance(source, KnowledgeTableSource):
        return [
            dict(business_id=str(i), code=str(i), term=str(n).strip(),
                 aliases=parse_knowledge_aliases(c) + derive_stripped_aliases(str(n)), metadata={})
            for i, n, c in query(
                f"SELECT ID, {source.name_field}, {source.content_field} FROM {source.table} "
                "WHERE TYPE = :kind AND VALID_FLAG = 1", kind=source.type_filter,
            ) if i is not None and str(n or "").strip()
        ]

    def make_row(business_id, code, name, *extra):
        aliases, metadata = [], {}
        if category == "clinical_term":
            class_id, backup = extra
            aliases = split_synonyms(backup) + term_aliases[str(business_id)]
            metadata = {"class_id": str(class_id or ""), "icd10_ids": term_icd_ids[str(business_id)]}
        elif category == "term_class":
            pid, rule = extra
            metadata = {"parent_id": str(pid or ""), "term_code_rule": str(rule or "")}
        elif category == "lab_subitem":
            alias, english = extra
            aliases = split_synonyms(alias) + ([str(english).strip()] if english else [])
            metadata = {"contexts": lab_context[str(business_id)], "lab_item_ids": lab_items[str(business_id)]}
        return dict(business_id=str(business_id), code=str(code or "").strip(), term=str(name).strip(),
                    aliases=list(dict.fromkeys(aliases)), metadata=metadata)

    term_aliases, term_icd_ids, lab_context, lab_items = (defaultdict(list) for _ in range(4))
    extras = {"clinical_term": ", CLASS_ID, BACK_UP_NAME", "term_class": ", PID, TERM_CODE_RULE",
              "lab_subitem": ", ALIAS, ENG_NAME"}.get(category, "")
    owner = "ZYCDSS." if category in {"clinical_term", "term_class", "lab_sample"} else ""
    sql = (f"SELECT ID, {source.code_col}, {source.name_col}{extras} FROM {owner}{source.table} "
           "WHERE VALID_FLAG = 1")
    rows = query(sql)
    if category == "clinical_term":
        for term_id, alias in cur.execute(
            "SELECT TERM_ID, SYNONYM_NAME FROM ZYCDSS.K_TERM_SYNONYM WHERE VALID_FLAG = 1"
        ).fetchall():
            if alias:
                term_aliases[str(term_id)].append(str(alias).strip())
        for term_id, icd_id in cur.execute(
            "SELECT KNOWLEDGE_ID, DICT_ID FROM ZYCDSS.KR_KNOWLEDGE "
            "WHERE TYPE = '12' AND VALID_FLAG = 1"
        ).fetchall():
            if icd_id:
                term_icd_ids[str(term_id)].append(str(icd_id))
    elif category == "lab_subitem":
        for subitem, lab_id in cur.execute(
            "SELECT LAB_SUBITEM_ID, LAB_ID FROM ZYCDSS.K_LAB_ITEM_GROUP_DICT WHERE VALID_FLAG = 1"
        ).fetchall():
            lab_items[str(subitem)].append(str(lab_id))
        for subitem, sample, method, unit, scope in cur.execute(
            "SELECT LAB_SUBITEM_ID, SAMPLE_CLASS, ASSAY_METHOD, UNIT, REFERENCE_SCOPE "
            "FROM ZYCDSS.K_LAB_SCOPE_DICT WHERE VALID_FLAG = 1"
        ).fetchall():
            lab_context[str(subitem)].append(dict(sample_id=str(sample or ""), method=str(method or ""),
                                                  unit=str(unit or ""), reference=str(scope or "")))
    return [make_row(*row) for row in rows if row[0] is not None and str(row[2] or "").strip()]


def update_mirror(conn: Any, category: str, rows: list[dict], *, partial: bool,
                  keep_existing_aliases: bool = False) -> tuple[int, int, int]:
    ensure_mirror(conn)
    conn.execute("UPDATE nlp_lexicon_terms SET updated_at = updated_at WHERE 0")
    existing = conn.execute("SELECT * FROM nlp_lexicon_terms WHERE category = ?", (category,)).fetchall()
    by_id = {r["business_id"]: r for r in existing if r["business_id"]}
    legacy = {(r["code"], r["term"]): r for r in existing if not r["business_id"]}
    retained: set[str] = set()
    inserted = updated = merged = 0
    now = utc_now()
    for row in rows:
        business_id, code, term = row["business_id"], row["code"], row["term"]
        current = by_id.get(business_id) or legacy.pop((code, term), None)
        row_id = current["id"] if current else f"business:{category}:{business_id}"
        retained.add(row_id)
        old_aliases = json.loads(current["synonyms_json"]) if current and keep_existing_aliases else []
        aliases = list(dict.fromkeys([*old_aliases, *row["aliases"]]))
        merged += bool(aliases)
        if current:
            updated += 1
        else:
            inserted += 1
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, category, business_id, synonyms_json, "
            "metadata_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET code=excluded.code, term=excluded.term, "
            "business_id=excluded.business_id, synonyms_json=excluded.synonyms_json, "
            "metadata_json=excluded.metadata_json, updated_at=excluded.updated_at",
            (row_id, code, term, category, business_id, json.dumps(aliases, ensure_ascii=False),
             json.dumps(row["metadata"], ensure_ascii=False), now, now),
        )
    if not partial:
        conn.executemany("DELETE FROM nlp_lexicon_terms WHERE id = ?",
                         [(row["id"],) for row in existing if row["id"] not in retained])
    return inserted, updated, merged
