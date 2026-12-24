"""Knowledge 本地同义词表（``dict_synonyms``）。

与 Oracle 字典镜像表（``nlp_lexicon_terms``）彻底解耦：
- ``nlp_lexicon_terms`` 仅作为标准词条镜像；
- ``dict_synonyms`` 独立维护 knowledge 本地人工新增与 AI 生成的同义词/简称/缩写，
  不受字典重导覆盖影响，并通过 ``UNIQUE(category, norm_synonym)`` 防止同字典内串码；
- ``DictMatcher``（AC 自动机）与 ``ExamBasisDict``（本地检查所见词典）在构建索引时
  透明叠加本表已启用记录，本表任何增删改立即通过指纹触发缓存失效。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
import uuid
from typing import Any

from app.db.database import utc_now
from app.db.schema import ensure_once
from app.services import dict_sources

logger = logging.getLogger("zoe-cdss")

TABLE = "dict_synonyms"

_NOISE_RE = re.compile(r"[\s\-_·'\"“”‘’]")
_SPLIT_RE = re.compile(r"[,，;；、|\n\r]+")
_VALID_SOURCES = {"manual", "ai", "auto"}
_mutation_seq = 0
# 同义词页 AI 建议的新词候选没有文档出处：来源记在候选 decision_json 的 origin 里，
# 删文档清理候选时据此跳过（knowledge_center/assets.py 的 delete_document_cascade）。
AI_NEW_TERM_ORIGIN = "ai_new_term"


def _bump_seq() -> None:
    global _mutation_seq
    _mutation_seq += 1


def normalize_synonym(text: Any) -> str:
    """与 DictMatcher._norm / ExamBasisDict._norm 完全同口径的归一化键。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    return _NOISE_RE.sub("", s).lower()


def split_synonyms(raw: Any) -> list[str]:
    """将字符串或字符串列表拆分为去重后的干净同义词列表。"""
    items: list[str] = []
    if isinstance(raw, str):
        parts = _SPLIT_RE.split(raw)
    elif isinstance(raw, (list, tuple, set)):
        parts = []
        for entry in raw:
            parts.extend(_SPLIT_RE.split(str(entry or "")))
    else:
        parts = []
    seen: set[str] = set()
    for p in parts:
        cleaned = str(p or "").strip()
        key = normalize_synonym(cleaned)
        if not cleaned or not key or key in seen:
            continue
        seen.add(key)
        items.append(cleaned)
    return items


def ensure_table(db: Any) -> None:
    ensure_once(db.path, "dict-local-synonyms-v1", lambda: _create_table(db))


def _create_table(db: Any) -> None:
    with db.connect() as conn:
        conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE} (
                id            TEXT PRIMARY KEY,
                category      TEXT NOT NULL,
                target_code   TEXT NOT NULL,
                target_term   TEXT NOT NULL,
                synonym       TEXT NOT NULL,
                norm_synonym  TEXT NOT NULL,
                source        TEXT NOT NULL DEFAULT 'manual',
                enabled       INTEGER NOT NULL DEFAULT 1,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                UNIQUE(category, norm_synonym)
            );
            CREATE INDEX IF NOT EXISTS idx_dict_synonyms_cat_code
                ON {TABLE}(category, target_code);
            CREATE INDEX IF NOT EXISTS idx_dict_synonyms_enabled
                ON {TABLE}(enabled, category);
            """
        )


def fingerprint(db: Any) -> tuple[int, int, str, int]:
    """轻量表指纹 (总行数, 启用行数, 最新更新时间, 进程写序号)，确保同秒内修改/启停也立即失效缓存。"""
    try:
        with db.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM(enabled), 0), COALESCE(MAX(updated_at), '') FROM {TABLE}"
            ).fetchone()
            return (int(row[0]), int(row[1]), str(row[2]), _mutation_seq) if row else (0, 0, "", _mutation_seq)
    except sqlite3.OperationalError:
        return (0, 0, "", _mutation_seq)


def load_enabled_rows(db: Any, category: str | None = None) -> list[dict[str, str]]:
    """读取全部（或指定 category）已启用的本地同义词，供匹配引擎构建索引。"""
    try:
        with db.connect() as conn:
            if category:
                rows = conn.execute(
                    f"SELECT category, target_code, target_term, synonym, norm_synonym "
                    f"FROM {TABLE} WHERE enabled = 1 AND category = ?",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT category, target_code, target_term, synonym, norm_synonym "
                    f"FROM {TABLE} WHERE enabled = 1"
                ).fetchall()
        return [
            {
                "category": str(r[0] or "").strip(),
                "target_code": str(r[1] or "").strip(),
                "target_term": str(r[2] or "").strip(),
                "synonym": str(r[3] or "").strip(),
                "norm_synonym": str(r[4] or "").strip(),
            }
            for r in rows
            if str(r[3] or "").strip()
        ]
    except sqlite3.OperationalError:
        return []


def _alt_codes(standard_codes: dict[str, dict[str, str]], code: str, term: str) -> list[dict[str, str]]:
    """同一类别里标准名（归一后）与 ``term`` 相同、编码却不是 ``code`` 的其它编码。"""
    return [
        {"code": alt_code, "term": alt_term}
        for alt_code, alt_term in (standard_codes.get(normalize_synonym(term)) or {}).items()
        if alt_code != code
    ]


def _row_out(
    row: Any,
    cat_labels: dict[str, str],
    standard_codes: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    cat = str(row["category"] or "")
    return {
        "id": str(row["id"]),
        "category": cat,
        "category_label": cat_labels.get(cat, cat),
        "target_code": str(row["target_code"] or ""),
        "target_term": str(row["target_term"] or ""),
        "alt_codes": _alt_codes(standard_codes or {}, str(row["target_code"] or ""), str(row["target_term"] or "")),
        "synonym": str(row["synonym"] or ""),
        "norm_synonym": str(row["norm_synonym"] or ""),
        "source": str(row["source"] or "manual"),
        "enabled": bool(row["enabled"]),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def list_synonyms(
    db: Any,
    *,
    category: str | None = None,
    source: str | None = None,
    enabled: bool | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """分页查询本地同义词列表与分字典统计。"""
    ensure_table(db)
    cat_labels = dict_sources.category_labels()
    clauses: list[str] = []
    params: list[Any] = []
    if category:
        clauses.append("category = ?")
        params.append(category.strip())
    if source:
        clauses.append("source = ?")
        params.append(source.strip())
    if enabled is not None:
        clauses.append("enabled = ?")
        params.append(1 if enabled else 0)
    if q and q.strip():
        kw = f"%{q.strip()}%"
        norm_kw = f"%{normalize_synonym(q)}%"
        clauses.append(
            "(synonym LIKE ? OR norm_synonym LIKE ? OR target_term LIKE ? OR target_code LIKE ?)"
        )
        params.extend([kw, norm_kw, kw, kw])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db.connect() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) FROM {TABLE} {where}", params).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM {TABLE} {where} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, max(1, min(limit, 500)), max(0, offset)],
        ).fetchall()
        # 每行带出目标标准词在同一类别里的其它编码：同一概念挂两套编码时同义词会分散，规则按编码匹配会漏
        standard_codes = {
            cat: _mirror_standard_codes(db, conn, cat) for cat in {str(r["category"]) for r in rows}
        }
        stat_rows = conn.execute(
            f"SELECT category, source, enabled, COUNT(*) AS n FROM {TABLE} "
            f"GROUP BY category, source, enabled"
        ).fetchall()
        # 顺带返回图谱中已有的病种名称，供前端「按病种 AI 生成」下拉点选
        disease_options: list[str] = []
        try:
            has_nodes = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_nodes'"
            ).fetchone()
            if has_nodes:
                drows = conn.execute(
                    "SELECT DISTINCT name FROM kg_nodes "
                    "WHERE lower(label) = 'disease' AND status = 'active' AND TRIM(name) != '' "
                    "ORDER BY LENGTH(name) ASC, name ASC LIMIT 40"
                ).fetchall()
                disease_options = [str(r[0]).strip() for r in drows if str(r[0] or "").strip()]
        except Exception:
            disease_options = []

    total_all = enabled_all = manual_all = ai_all = 0
    by_category: dict[str, int] = {}
    for r in stat_rows:
        n = int(r["n"])
        cat = str(r["category"])
        total_all += n
        by_category[cat] = by_category.get(cat, 0) + n
        if r["enabled"]:
            enabled_all += n
        if r["source"] == "ai":
            ai_all += n
        else:
            manual_all += n

    return {
        "total": total,
        "items": [_row_out(r, cat_labels, standard_codes[str(r["category"])]) for r in rows],
        "stats": {
            "total": total_all,
            "enabled": enabled_all,
            "manual": manual_all,
            "ai": ai_all,
            "by_category": by_category,
        },
        "category_labels": cat_labels,
        "disease_options": disease_options,
    }


_MIRROR_SURFACE_CACHE: dict[tuple, dict[str, tuple[str, str]]] = {}
_MIRROR_CODE_CACHE: dict[tuple, dict[str, dict[str, str]]] = {}


def _mirror_key(db: Any, conn: Any, category: str) -> tuple | None:
    """镜像索引的缓存键 (库路径, 类别, 镜像行数, 镜像最新更新时间)；镜像表还没建时返回 None。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nlp_lexicon_terms'").fetchone():
        return None
    count, latest = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM nlp_lexicon_terms"
    ).fetchone()
    return (str(db.path), category, int(count or 0), str(latest or ""))


def _mirror_surfaces(db: Any, conn: Any, category: str) -> dict[str, tuple[str, str]]:
    """镜像字典里某一类别的全部写法（标准名 + 别名）→ (编码, 标准名)，按镜像指纹缓存。

    新写的同义词如果已经是字典里另一个编码的标准名或别名，不能在本表里把它改指别处：
    匹配时标准名优先，这种行等于白写，表里看到的映射和实际挂码还对不上。
    """
    key = _mirror_key(db, conn, category)
    if key is None:
        return {}
    cached = _MIRROR_SURFACE_CACHE.get(key)
    if cached is not None:
        return cached
    surfaces: dict[str, tuple[str, str]] = {}
    for code, term, synonyms_json in conn.execute(
        "SELECT code, term, synonyms_json FROM nlp_lexicon_terms WHERE category = ?", (category,)
    ):
        try:
            aliases = json.loads(synonyms_json or "[]")
        except (TypeError, ValueError):
            aliases = []
        for surface in (term, *aliases):
            norm = normalize_synonym(surface)
            if len(norm) >= 2:
                surfaces.setdefault(norm, (str(code or ""), str(term or "")))
    _MIRROR_SURFACE_CACHE.clear()  # 只留最新的一份
    _MIRROR_SURFACE_CACHE[key] = surfaces
    return surfaces


def _mirror_standard_codes(db: Any, conn: Any, category: str) -> dict[str, dict[str, str]]:
    """镜像字典某一类别的标准名（归一后）→ {编码: 标准名}，缓存口径同 _mirror_surfaces。

    一个标准名下有多个编码，就是同一概念在字典里挂了两套编码（如 钾 3245 / 血钾 S100733）。
    """
    key = _mirror_key(db, conn, category)
    if key is None:
        return {}
    cached = _MIRROR_CODE_CACHE.get(key)
    if cached is not None:
        return cached
    codes: dict[str, dict[str, str]] = {}
    for code, term in conn.execute(
        "SELECT code, term FROM nlp_lexicon_terms WHERE category = ? AND code != '' AND TRIM(term) != ''",
        (category,),
    ):
        norm = normalize_synonym(term)
        if norm:
            codes.setdefault(norm, {}).setdefault(str(code), str(term).strip())
    _MIRROR_CODE_CACHE.clear()  # 只留最新的一份
    _MIRROR_CODE_CACHE[key] = codes
    return codes


def add_synonyms(
    db: Any,
    *,
    category: str,
    target_code: str,
    target_term: str,
    synonyms: list[str] | str,
    source: str = "manual",
    enabled: bool = True,
) -> dict[str, Any]:
    """批量新增同义词，自动去重、跳过与标准名同形项，并拒绝覆盖指向其他编码的冲突词。"""
    ensure_table(db)
    cat = str(category or "").strip()
    tcode = str(target_code or "").strip()
    tterm = str(target_term or "").strip()
    src = str(source or "manual").strip().lower()
    if src not in _VALID_SOURCES:
        src = "manual"
    if not cat:
        raise ValueError("所属字典类别不能为空")
    if not tcode or not tterm:
        raise ValueError("目标标准编码与标准词名称不能为空")

    candidates = split_synonyms(synonyms)
    if not candidates:
        raise ValueError("请至少输入一个有效同义词")

    term_norm = normalize_synonym(tterm)
    now = utc_now()
    cat_labels = dict_sources.category_labels()

    added_items: list[dict[str, Any]] = []
    skipped: list[str] = []
    conflicts: list[dict[str, str]] = []

    with db.connect() as conn:
        mirror = _mirror_surfaces(db, conn, cat)
        alt_codes = _alt_codes(_mirror_standard_codes(db, conn, cat), tcode, tterm)
        for syn in candidates:
            nsyn = normalize_synonym(syn)
            if not nsyn or nsyn == term_norm:
                skipped.append(syn)
                continue
            # 已经是镜像里别的编码的标准名或别名：不改指，报冲突
            mirror_hit = mirror.get(nsyn)
            if mirror_hit is not None and mirror_hit[0] != tcode:
                conflicts.append({
                    "synonym": syn,
                    "existing_code": mirror_hit[0],
                    "existing_term": mirror_hit[1],
                })
                continue
            existing = conn.execute(
                f"SELECT id, target_code, target_term, synonym FROM {TABLE} "
                f"WHERE category = ? AND norm_synonym = ?",
                (cat, nsyn),
            ).fetchone()
            if existing is not None:
                if str(existing["target_code"]) == tcode:
                    skipped.append(syn)
                else:
                    conflicts.append({
                        "synonym": syn,
                        "existing_code": str(existing["target_code"]),
                        "existing_term": str(existing["target_term"]),
                    })
                continue
            syn_id = f"syn_{uuid.uuid4().hex[:12]}"
            conn.execute(
                f"INSERT INTO {TABLE}("
                f"id, category, target_code, target_term, synonym, norm_synonym, source, enabled, created_at, updated_at"
                f") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (syn_id, cat, tcode, tterm, syn, nsyn, src, 1 if enabled else 0, now, now),
            )
            row = conn.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (syn_id,)).fetchone()
            added_items.append(_row_out(row, cat_labels))

    if added_items:
        _bump_seq()
    return {
        "added": len(added_items),
        "skipped": skipped,
        "conflicts": conflicts,
        "items": [{**item, "alt_codes": alt_codes} for item in added_items],
        # 目标标准词在同一类别里另有编码：同义词会分散到两套编码上，前端据此提示先统一编码
        "alt_codes": alt_codes,
    }


def update_synonym(
    db: Any,
    syn_id: str,
    *,
    synonym: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """修改同义词文本或启停状态。"""
    ensure_table(db)
    cat_labels = dict_sources.category_labels()
    now = utc_now()
    with db.connect() as conn:
        existing = conn.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (syn_id,)).fetchone()
        if existing is None:
            raise KeyError(syn_id)
        new_syn = str(existing["synonym"])
        new_norm = str(existing["norm_synonym"])
        if synonym is not None:
            cleaned = str(synonym).strip()
            nsyn = normalize_synonym(cleaned)
            if not cleaned or not nsyn:
                raise ValueError("同义词不能为空")
            if nsyn == normalize_synonym(existing["target_term"]):
                raise ValueError("同义词不能与标准词完全相同")
            dup = conn.execute(
                f"SELECT id, target_code, target_term FROM {TABLE} "
                f"WHERE category = ? AND norm_synonym = ? AND id != ?",
                (existing["category"], nsyn, syn_id),
            ).fetchone()
            if dup is not None:
                raise ValueError(
                    f"同义词「{cleaned}」在当前字典下已映射到「{dup['target_term']} ({dup['target_code']})」"
                )
            new_syn = cleaned
            new_norm = nsyn
        new_enabled = existing["enabled"] if enabled is None else (1 if enabled else 0)
        conn.execute(
            f"UPDATE {TABLE} SET synonym = ?, norm_synonym = ?, enabled = ?, updated_at = ? WHERE id = ?",
            (new_syn, new_norm, new_enabled, now, syn_id),
        )
        updated = conn.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (syn_id,)).fetchone()
        standard_codes = _mirror_standard_codes(db, conn, str(updated["category"]))
    _bump_seq()
    return _row_out(updated, cat_labels, standard_codes)


def delete_synonym(db: Any, syn_id: str) -> dict[str, str]:
    ensure_table(db)
    with db.connect() as conn:
        deleted = conn.execute(f"DELETE FROM {TABLE} WHERE id = ?", (syn_id,)).rowcount
    if not deleted:
        raise KeyError(syn_id)
    _bump_seq()
    return {"deleted": syn_id}


_AI_DISEASE_SYSTEM = (
    "你是资深临床医学与 CDSS 医学知识工程专家。"
    "给定一个疾病/病种名称，请列出该病种在临床指南、诊断标准与电子病历中最核心的："
    "1) 检验依据指标（lab_items）：仅填纯粹的实验室检验指标标准中文名（如 肌钙蛋白I、肌酸激酶同工酶、N端-B型钠尿肽前体、糖化血红蛋白），"
    "严禁写阈值/升高/降低或疾病名；每个指标列出 2~5 个最常见的英文缩写与临床简称（如 cTnI, 心脏肌钙蛋白I）。"
    "2) 检查依据所见（exam_findings）：仅填心电图/影像/超声/内镜/造影报告中常见的异常阳性或关键阴性所见名"
    "（如 ST段抬高、ST段压低、病理性Q波、左束支传导阻滞、室壁节段性运动异常），严禁写“心电图检查/超声检查”这类检查项目名；"
    "每个所见列出 2~4 个临床报告常见同义写法或缩写（如 LBBB, 新发LBBB, ST段下移）。"
    "严格只返回 JSON 对象："
    "{\"lab_items\": [{\"standard_name\": \"...\", \"synonyms\": [\"...\"]}], "
    "\"exam_findings\": [{\"standard_name\": \"...\", \"synonyms\": [\"...\"]}]}"
)

_AI_ALIGN_SYSTEM = (
    "你是医学术语标准化专家。给你一组临床名称及其从标准字典中召回的候选标准词，请为每一项挑选语义完全等价的唯一标准词编码。"
    "严格纪律："
    "1. code 必须原样取自该条目的 candidates 列表，禁止编造候选外编码。"
    "2. 若所有候选都不是同一医学概念（如上位词、不同亚型、或原词本身是噪音/病名而非该字典概念），返回空字符串 \"\"。"
    "3. 只返回 JSON 对象：{\"matches\": [{\"idx\": 0, \"code\": \"...\"}]}。"
)


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _load_mirror_index(db: Any, category: str) -> list[tuple[str, str, str, set[str]]]:
    """加载单个 category 的本地字典镜像：[(code, term, norm_term, norm_syns)]。"""
    import json as _json

    with db.connect() as conn:
        has_mirror = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'nlp_lexicon_terms'"
        ).fetchone()
        if not has_mirror:
            return []
        rows = conn.execute(
            "SELECT code, term, synonyms_json FROM nlp_lexicon_terms "
            "WHERE category = ? AND code != '' AND TRIM(term) != ''",
            (category,),
        ).fetchall()
    result: list[tuple[str, str, str, set[str]]] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
        code = str(r[0] or "").strip()
        term = str(r[1] or "").strip()
        if not code or not term or (code, term) in seen:
            continue
        seen.add((code, term))
        nt = normalize_synonym(term)
        syns: set[str] = set()
        try:
            for s in _json.loads(r[2] or "[]"):
                ns = normalize_synonym(s)
                if ns:
                    syns.add(ns)
        except (TypeError, ValueError):
            pass
        result.append((code, term, nt, syns))
    return result


def _find_mirror_candidates(
    mirror: list[tuple[str, str, str, set[str]]],
    phrases: list[str],
    top_k: int = 6,
) -> tuple[tuple[str, str] | None, list[tuple[str, str]]]:
    """根据一组写法在字典镜像里定位：(精确命中 (code, term) 或 None, Top-K 模糊候选)。"""
    norm_phrases = [normalize_synonym(p) for p in phrases if normalize_synonym(p)]
    if not norm_phrases or not mirror:
        return None, []

    exact_hits: list[tuple[int, str, str]] = []
    for code, term, nt, syns in mirror:
        for idx, np in enumerate(norm_phrases):
            if np == nt or np in syns:
                # 优先 standard_name (idx==0) 与更短的标准词
                exact_hits.append((idx * 1000 + len(nt), code, term))
                break
    if exact_hits:
        exact_hits.sort(key=lambda x: x[0])
        _, code, term = exact_hits[0]
        return (code, term), [(code, term)]

    scored: list[tuple[float, int, str, str]] = []
    phrase_bgs = [_bigrams(np) for np in norm_phrases]
    phrase_chars = [set(np) for np in norm_phrases]
    for code, term, nt, _syns in mirror:
        if not nt:
            continue
        t_bg = _bigrams(nt)
        t_ch = set(nt)
        best = 0.0
        for np, p_bg, p_ch in zip(norm_phrases, phrase_bgs, phrase_chars):
            if len(np) >= 2 and (np in nt or nt in np):
                ratio = min(len(np), len(nt)) / max(len(np), len(nt))
                score = 60.0 + 30.0 * ratio
            else:
                inter_bg = len(p_bg & t_bg)
                inter_ch = len(p_ch & t_ch)
                dice_bg = (2.0 * inter_bg / (len(p_bg) + len(t_bg))) if (p_bg and t_bg) else 0.0
                dice_ch = (2.0 * inter_ch / (len(p_ch) + len(t_ch))) if (p_ch and t_ch) else 0.0
                score = 40.0 * dice_bg + 25.0 * dice_ch
            if score > best:
                best = score
        if best >= 18.0:
            scored.append((best, -len(nt), code, term))

    scored.sort(reverse=True)
    candidates: list[tuple[str, str]] = []
    seen_codes: set[str] = set()
    for _, _, code, term in scored:
        if code in seen_codes:
            continue
        seen_codes.add(code)
        candidates.append((code, term))
        if len(candidates) >= top_k:
            break
    return None, candidates


def synonym_scope_conflict(source: str, target: str) -> bool:
    """Prevent a suggestion from adding or removing clinical qualifiers."""
    def qualifiers(text: str) -> set[str]:
        text = normalize_synonym(text)
        return set(re.findall(
            r"\d+(?:导联|小时|分钟|天|周|个月)|非梗阻性|梗阻性|病理性|高敏|弓背向上|"
            r"经皮|经食管|经胸|经导管|平扫|增强|常规|首份|全血|血液|估算|深部|全身|"
            r"注射液|胶囊|缓释|肠溶|口服|静脉|片剂|体外|同步|双腔|单腔|儿童|成人|"
            r"三维|二维|经心尖|运动负荷|激发|床旁|心动图|植入|实时|内膜|部分切除|dr胸部", text
        ))

    return qualifiers(source) != qualifiers(target)


async def _llm_align_candidates(
    llm_client: Any,
    category_label: str,
    pending_align: list[dict[str, Any]],
) -> dict[int, tuple[str, str]]:
    """对无法字面精确命中的条目，让 LLM 从召回的 Top-K 真实字典候选中唯一对齐。"""
    if not pending_align:
        return {}
    blocks: list[str] = []
    valid_maps: dict[int, dict[str, str]] = {}
    for entry in pending_align:
        idx = int(entry["idx"])
        cands: list[tuple[str, str]] = entry["candidates"]
        valid_maps[idx] = {code: term for code, term in cands}
        cand_str = "；".join(f"{code}={term}" for code, term in cands)
        hint = "、".join(entry.get("hints") or [])
        blocks.append(f"[{idx}] 原词={entry['name']}{f'（相关写法：{hint}）' if hint else ''}\n    候选：{cand_str}")

    prompt = (
        f"目标字典：{category_label}\n"
        f"请为以下 {len(blocks)} 项从各自候选中选出完全等价的标准词编码（不匹配则填 \"\"）：\n"
        + "\n".join(blocks)
    )
    raw = await llm_client.chat_json(
        prompt,
        system=_AI_ALIGN_SYSTEM,
        temperature=0.0,
        max_tokens=1536,
    )
    matches = raw.get("matches") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    aligned: dict[int, tuple[str, str]] = {}
    for item in matches or []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("idx"))
        except (TypeError, ValueError):
            continue
        code = str(item.get("code") or "").strip()
        if idx in valid_maps and code in valid_maps[idx]:
            term = valid_maps[idx][code]
            source = next(entry["name"] for entry in pending_align if int(entry["idx"]) == idx)
            if not synonym_scope_conflict(source, term):
                aligned[idx] = (code, term)
    return aligned


async def ai_suggest_by_disease(
    db: Any,
    llm_client: Any,
    *,
    disease_name: str,
    include_lab: bool = True,
    include_exam: bool = True,
) -> dict[str, Any]:
    """按病种名称 AI 生成相关的检验指标与检查所见同义词，并严格锚定到本地真实字典码。"""
    ensure_table(db)
    disease = str(disease_name or "").strip()
    if not disease:
        raise ValueError("请输入病种名称（如：急性心肌梗死、心力衰竭、2型糖尿病）")
    if not include_lab and not include_exam:
        raise ValueError("请至少勾选检验依据或检查依据之一")

    cat_labels = dict_sources.category_labels()
    scope_parts = []
    if include_lab:
        scope_parts.append("核心检验依据指标（10~15 项）")
    if include_exam:
        scope_parts.append("核心检查依据所见（8~12 项）")

    user_prompt = (
        f"病种：{disease}\n"
        f"请列出该病种在临床诊断与评估中最常用的{'与'.join(scope_parts)}，以及每项在指南和病历中的常见缩写、简称和同义写法。"
    )
    raw = await llm_client.chat_json(
        user_prompt,
        system=_AI_DISEASE_SYSTEM,
        temperature=0.1,
        max_tokens=2500,
    )
    lab_raw = (raw.get("lab_items") if isinstance(raw, dict) else None) or []
    exam_raw = (raw.get("exam_findings") if isinstance(raw, dict) else None) or []

    # 已有本地同义词集合（按 category 去重与冲突过滤）
    with db.connect() as conn:
        existing_by_cat: dict[str, set[str]] = {}
        for r in conn.execute(f"SELECT category, norm_synonym FROM {TABLE}").fetchall():
            existing_by_cat.setdefault(str(r[0]), set()).add(str(r[1]))

    suggestions: list[dict[str, Any]] = []
    seen_batch: dict[str, set[str]] = {"lab_subitem": set(), "exam_basis": set()}
    unmatched_lab: list[str] = []
    lab_matched_terms = 0
    exam_matched_terms = 0
    new_exam_terms = 0

    # ── 1. 检验依据（lab_subitem）：必须严格锚定到本地 K_LAB_SUBITEM_DICT 镜像 ──
    if include_lab and lab_raw:
        lab_mirror = _load_mirror_index(db, "lab_subitem")
        parsed_labs: list[tuple[str, list[str]]] = []
        exact_map: dict[int, tuple[str, str]] = {}
        need_align: list[dict[str, Any]] = []

        for item in lab_raw:
            if not isinstance(item, dict):
                continue
            std_name = str(item.get("standard_name") or "").strip()
            syns = split_synonyms(item.get("synonyms") or [])
            if not std_name:
                continue
            idx = len(parsed_labs)
            parsed_labs.append((std_name, syns))
            exact, cands = _find_mirror_candidates(lab_mirror, [std_name, *syns], top_k=6)
            if exact is not None:
                exact_map[idx] = exact
            elif cands:
                need_align.append({"idx": idx, "name": std_name, "hints": syns[:3], "candidates": cands})

        if need_align:
            aligned = await _llm_align_candidates(
                llm_client, cat_labels.get("lab_subitem", "检验项目指标"), need_align
            )
            exact_map.update(aligned)

        lab_label = cat_labels.get("lab_subitem", "检验项目指标")
        existing_lab = existing_by_cat.get("lab_subitem", set())
        for idx, (std_name, syns) in enumerate(parsed_labs):
            target = exact_map.get(idx)
            if target is None:
                unmatched_lab.append(std_name)
                continue
            target_code, target_term = target
            lab_matched_terms += 1
            target_norm = normalize_synonym(target_term)
            for cand_syn in split_synonyms([std_name, *syns]):
                ns = normalize_synonym(cand_syn)
                if not ns or ns == target_norm or ns in existing_lab or ns in seen_batch["lab_subitem"]:
                    continue
                seen_batch["lab_subitem"].add(ns)
                suggestions.append({
                    "category": "lab_subitem",
                    "category_label": lab_label,
                    "target_code": target_code,
                    "target_term": target_term,
                    "synonym": cand_syn,
                    "is_new_term": False,
                })

    # ── 2. 检查依据（exam_basis）：优先锚定现有本地所见词，未收录的标为新检查所见 ──
    if include_exam and exam_raw:
        exam_mirror = _load_mirror_index(db, "exam_basis")
        parsed_exams: list[tuple[str, list[str]]] = []
        exact_exam: dict[int, tuple[str, str]] = {}
        need_exam_align: list[dict[str, Any]] = []

        for item in exam_raw:
            if not isinstance(item, dict):
                continue
            std_name = str(item.get("standard_name") or "").strip()
            syns = split_synonyms(item.get("synonyms") or [])
            if not std_name:
                continue
            idx = len(parsed_exams)
            parsed_exams.append((std_name, syns))
            exact, cands = _find_mirror_candidates(exam_mirror, [std_name, *syns], top_k=5)
            if exact is not None:
                exact_exam[idx] = exact
            elif cands:
                need_exam_align.append({"idx": idx, "name": std_name, "hints": syns[:3], "candidates": cands})

        if need_exam_align:
            aligned_exam = await _llm_align_candidates(
                llm_client, cat_labels.get("exam_basis", "检查所见"), need_exam_align
            )
            exact_exam.update(aligned_exam)

        exam_label = cat_labels.get("exam_basis", "检查所见（本地词典）")
        existing_exam = existing_by_cat.get("exam_basis", set())
        for idx, (std_name, syns) in enumerate(parsed_exams):
            target = exact_exam.get(idx)
            is_new = target is None
            if target is not None:
                target_code, target_term = target
                exam_matched_terms += 1
                cand_list = split_synonyms([std_name, *syns])
            else:
                target_code = normalize_synonym(std_name)
                target_term = std_name
                if not target_code:
                    continue
                new_exam_terms += 1
                cand_list = split_synonyms(syns)

            target_norm = normalize_synonym(target_term)
            added_any = False
            for cand_syn in cand_list:
                ns = normalize_synonym(cand_syn)
                if not ns or ns == target_norm or ns in existing_exam or ns in seen_batch["exam_basis"]:
                    continue
                seen_batch["exam_basis"].add(ns)
                added_any = True
                suggestions.append({
                    "category": "exam_basis",
                    "category_label": exam_label,
                    "target_code": target_code,
                    "target_term": target_term,
                    "synonym": cand_syn,
                    "is_new_term": is_new,
                })
            # 全新检查所见即便没给额外别名，也允许勾选同步收录为标准所见词
            if is_new and not added_any and target_norm not in existing_exam and target_norm not in seen_batch["exam_basis"]:
                seen_batch["exam_basis"].add(target_norm)
                suggestions.append({
                    "category": "exam_basis",
                    "category_label": exam_label,
                    "target_code": target_code,
                    "target_term": target_term,
                    "synonym": target_term,
                    "is_new_term": True,
                })

    return {
        "mode": "disease",
        "disease_name": disease,
        "scanned_terms": lab_matched_terms + exam_matched_terms + new_exam_terms,
        "lab_matched_terms": lab_matched_terms,
        "exam_matched_terms": exam_matched_terms,
        "new_exam_terms": new_exam_terms,
        "unmatched_lab": unmatched_lab,
        "suggestions": suggestions,
    }


async def ai_suggest_from_pending(
    db: Any,
    llm_client: Any,
    *,
    category: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """零输入：自动扫描图谱中当前缺码节点，在对应标准字典里用 AI 找准标准码生成同义词建议。"""
    from app.services import dict_bindings

    ensure_table(db)
    bindings = dict_bindings.load_bindings(db)
    cat_labels = dict_sources.category_labels()
    cap = max(1, min(int(limit or 30), 40))

    with db.connect() as conn:
        has_nodes = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_nodes'"
        ).fetchone()
        if not has_nodes:
            return {"mode": "pending", "scanned_terms": 0, "suggestions": []}
        node_rows = conn.execute(
            "SELECT DISTINCT label, name FROM kg_nodes "
            "WHERE status IN ('pending', 'active') "
            "AND (dict_term_code IS NULL OR TRIM(dict_term_code) = '') "
            "AND TRIM(name) != '' ORDER BY status DESC, name ASC"
        ).fetchall()
        existing_by_cat: dict[str, set[str]] = {}
        for r in conn.execute(f"SELECT category, norm_synonym FROM {TABLE}").fetchall():
            existing_by_cat.setdefault(str(r[0]), set()).add(str(r[1]))

    grouped: dict[str, list[str]] = {}
    for r in node_rows:
        lbl = str(r[0] or "").strip()
        name = str(r[1] or "").strip()
        b = bindings.get(lbl)
        if not b or not b.enabled:
            continue
        cat = b.category
        if category and cat != category:
            continue
        ns = normalize_synonym(name)
        if not ns or ns in existing_by_cat.get(cat, set()):
            continue
        bucket = grouped.setdefault(cat, [])
        if name not in bucket and len(bucket) < cap:
            bucket.append(name)

    suggestions: list[dict[str, Any]] = []
    scanned = 0
    for cat, names in grouped.items():
        mirror = _load_mirror_index(db, cat)
        if not mirror:
            continue
        scanned += len(names)
        exact_map: dict[int, tuple[str, str]] = {}
        need_align: list[dict[str, Any]] = []
        for idx, name in enumerate(names):
            exact, cands = _find_mirror_candidates(mirror, [name], top_k=6)
            if exact is not None:
                exact_map[idx] = exact
            elif cands:
                need_align.append({"idx": idx, "name": name, "candidates": cands})
        if need_align:
            aligned = await _llm_align_candidates(llm_client, cat_labels.get(cat, cat), need_align)
            exact_map.update(aligned)

        seen_cat: set[str] = set()
        for idx, name in enumerate(names):
            target = exact_map.get(idx)
            if target is None:
                continue
            target_code, target_term = target
            ns = normalize_synonym(name)
            if ns == normalize_synonym(target_term) or ns in seen_cat:
                continue
            seen_cat.add(ns)
            suggestions.append({
                "category": cat,
                "category_label": cat_labels.get(cat, cat),
                "target_code": target_code,
                "target_term": target_term,
                "synonym": name,
                "is_new_term": False,
            })

    return {
        "mode": "pending",
        "scanned_terms": scanned,
        "suggestions": suggestions,
    }


# ── Layer 1 确定性文档同义词自动注册（零 LLM、零串码） ─────────────────────────
_TRAILING_ACRONYM_PAREN_RE = re.compile(
    r"\s*[（(]\s*[A-Za-z][A-Za-z0-9\-/+]{1,15}\s*[)）]\s*$"
)
_PACKAGING_SUFFIX_RE = re.compile(r"(?:测定|检查|检测)$")
_DOC_ACRONYM_DEF_RE = re.compile(
    r"([\u4e00-\u9fff][\u4e00-\u9fff0-9A-Za-z\-]{1,18}?)\s*"
    r"[（(]\s*(?:[A-Za-z][A-Za-z0-9\-\s]{3,80}[，,]\s*)?"
    r"([A-Z][A-Z0-9\-]{1,11})\s*[)）]"
)
_AUTO_ACRONYM_STOPWORDS = frozenset({
    "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII",
    "NYHA", "AHA", "ACC", "ESC", "WHO", "FDA", "NMPA", "OR", "HR", "CI", "SD", "SE",
    "MM", "CM", "ML", "MG", "KG", "MMHG", "BPM", "MS", "HZ", "MV", "ULN",
    "CLASS", "LEVEL", "GRADE", "TYPE", "STAGE",
})


def _strip_packaging_surface(term: str, category: str) -> list[str]:
    """从标准词条剥离纯格式包装（末尾英文括号缩写、纯“测定/检查”后缀），生成确定性候选键。"""
    raw = unicodedata.normalize("NFKC", str(term or "")).strip()
    if not raw:
        return []
    variants: list[str] = []
    # 1) 仅剥离末尾括号缩写，如「经皮室间隔心肌消融术（PTSMA）」→「经皮室间隔心肌消融术」
    no_paren = _TRAILING_ACRONYM_PAREN_RE.sub("", raw).strip()
    if no_paren and no_paren != raw:
        variants.append(no_paren)
    # 2) 剥离纯包装后缀「测定 / 检查 / 检测」（如「N端-B型钠尿肽前体(NT-ProBNP)测定」→「N端-B型钠尿肽前体」）
    if category in {"lab", "lab_subitem", "exam"}:
        for base in (raw, no_paren):
            if not base:
                continue
            no_tail = _PACKAGING_SUFFIX_RE.sub("", base).strip()
            no_tail = _TRAILING_ACRONYM_PAREN_RE.sub("", no_tail).strip()
            if no_tail and no_tail != raw and no_tail not in variants:
                variants.append(no_tail)
    out: list[str] = []
    seen: set[str] = set()
    raw_norm = normalize_synonym(raw)
    for v in variants:
        nv = normalize_synonym(v)
        if len(nv) >= 3 and nv != raw_norm and nv not in seen:
            seen.add(nv)
            out.append(v)
    return out


def auto_register_document_synonyms(
    db: Any,
    nodes: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    *,
    doc_text: str = "",
    categories: set[str] | None = None,
) -> dict[str, Any]:
    """Layer 1 确定性同义词自动注册（source='auto'）。

    仅注册两类零串码风险的确定性映射：
      1) 纯包装差异唯一命中：节点名与某标准词条剥离末尾英文括号缩写或「测定/检查」包装后缀后
         精确唯一一致，且无临床限定词冲突（synonym_scope_conflict）；
      2) 文档显式缩写定义：正文出现「中文全称（ACRONYM）」且中文全称已唯一命中对应字典标准词，
         将缩写安全注册到该标准码。

    所有冲突、一对多、限定词差异一律跳过，交由 dict/candidates 人工审核。
    """
    from app.services import dict_bindings
    from app.services.dict_matcher import filter_preferred_standard_codes

    ensure_table(db)
    bindings = dict_bindings.category_map(db)

    # 收集本批待检查的 (category, name) 对
    wanted_by_cat: dict[str, set[str]] = {}
    for node in nodes or ():
        if not isinstance(node, dict):
            continue
        label = str(node.get("label") or "").strip()
        name = str(node.get("name") or "").strip()
        if not name or len(normalize_synonym(name)) < 2:
            continue
        cat = str(node.get("candidate_category") or bindings.get(label) or "").strip()
        if not cat or (categories and cat not in categories):
            continue
        wanted_by_cat.setdefault(cat, set()).add(name)

    # 从文档正文抽取显式「中文全称（ACRONYM）」定义
    explicit_acronyms: list[tuple[str, str]] = []
    if doc_text:
        seen_def: set[tuple[str, str]] = set()
        for m in _DOC_ACRONYM_DEF_RE.finditer(unicodedata.normalize("NFKC", doc_text[:200_000])):
            full_name = m.group(1).strip()
            acr = m.group(2).strip()
            if (
                len(full_name) < 3
                or len(acr) < 2
                or acr.upper() in _AUTO_ACRONYM_STOPWORDS
                or not any(ch.isalpha() for ch in acr)
            ):
                continue
            key = (normalize_synonym(full_name), acr.upper())
            if key not in seen_def:
                seen_def.add(key)
                explicit_acronyms.append((full_name, acr))

    if not wanted_by_cat and not explicit_acronyms:
        return {"registered": 0, "items": []}

    target_cats = set(wanted_by_cat.keys())
    if explicit_acronyms:
        for cat in ("disease", "exam", "lab", "lab_subitem", "exam_basis", "procedure", "treatment", "drug"):
            if not categories or cat in categories:
                target_cats.add(cat)

    # 单次只读查询拉取相关类别的镜像词条和已有同义词
    with db.connect() as conn:
        has_mirror = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nlp_lexicon_terms'"
        ).fetchone()
        if not has_mirror:
            return {"registered": 0, "items": []}
        ph = ",".join("?" * len(target_cats))
        mirror_rows = conn.execute(
            f"SELECT category, code, term, synonyms_json FROM nlp_lexicon_terms WHERE category IN ({ph})",
            tuple(sorted(target_cats)),
        ).fetchall()
        existing_syns: dict[str, dict[str, str]] = {}
        for r in conn.execute(
            f"SELECT category, norm_synonym, target_code FROM {TABLE} WHERE category IN ({ph})",
            tuple(sorted(target_cats)),
        ).fetchall():
            existing_syns.setdefault(str(r[0]), {})[str(r[1])] = str(r[2])

    # 按类别构建：精确索引 + 包装剥离索引
    exact_by_cat: dict[str, dict[str, list[tuple[str, str]]]] = {}
    stripped_by_cat: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for r in mirror_rows:
        cat = str(r[0] or "").strip()
        code = str(r[1] or "").strip()
        term = str(r[2] or "").strip()
        if not cat or not code or not term:
            continue
        norm_t = normalize_synonym(term)
        if norm_t:
            exact_by_cat.setdefault(cat, {}).setdefault(norm_t, []).append((code, term))
        try:
            syns = json.loads(r[3] or "[]")
        except (TypeError, ValueError):
            syns = []
        for s in syns:
            ns = normalize_synonym(s)
            if ns and ns != norm_t:
                exact_by_cat.setdefault(cat, {}).setdefault(ns, []).append((code, term))
        for variant in _strip_packaging_surface(term, cat):
            nv = normalize_synonym(variant)
            stripped_by_cat.setdefault(cat, {}).setdefault(nv, []).append((code, term))

    def _unique_target(cat: str, entries: list[tuple[str, str]]) -> tuple[str, str] | None:
        if not entries:
            return None
        dedup = list({(c, t) for c, t in entries})
        filtered = filter_preferred_standard_codes(cat, dedup, lambda item: item[0])
        codes = {c for c, _ in filtered}
        if len(codes) != 1:
            return None
        # 同编码下选最短的标准名作为规范目标
        filtered.sort(key=lambda item: (len(item[1]), item[1]))
        return filtered[0]

    proposals: list[tuple[str, str, str, str]] = []  # (cat, code, term, synonym)
    seen_proposals: set[tuple[str, str]] = set()

    # 1A) 纯包装差异唯一命中
    for cat, names in wanted_by_cat.items():
        exact_idx = exact_by_cat.get(cat) or {}
        strip_idx = stripped_by_cat.get(cat) or {}
        cat_syns = existing_syns.get(cat) or {}
        for raw_name in sorted(names):
            nk = normalize_synonym(raw_name)
            if not nk or nk in exact_idx or nk in cat_syns or (cat, nk) in seen_proposals:
                continue
            target = _unique_target(cat, strip_idx.get(nk) or [])
            if target is None:
                continue
            tcode, tterm = target
            if synonym_scope_conflict(raw_name, tterm):
                continue
            seen_proposals.add((cat, nk))
            proposals.append((cat, tcode, tterm, raw_name))

    # 1B) 文档显式缩写定义（如「肥厚型心肌病（HCM）」「钆对比剂延迟强化（LGE）」）
    # 仅当全称在某单一类别中精确唯一命中，且该缩写尚未被该类别任何词条/同义词占用时注册。
    for full_name, acr in explicit_acronyms:
        full_norm = normalize_synonym(full_name)
        acr_norm = normalize_synonym(acr)
        if not full_norm or not acr_norm:
            continue
        for cat in sorted(target_cats):
            exact_idx = exact_by_cat.get(cat) or {}
            cat_syns = existing_syns.get(cat) or {}
            if acr_norm in exact_idx or acr_norm in cat_syns or (cat, acr_norm) in seen_proposals:
                continue
            target = _unique_target(cat, exact_idx.get(full_norm) or [])
            if target is None:
                continue
            tcode, tterm = target
            seen_proposals.add((cat, acr_norm))
            proposals.append((cat, tcode, tterm, acr))

    registered_items: list[dict[str, Any]] = []
    for cat, tcode, tterm, syn in proposals:
        try:
            res = add_synonyms(
                db,
                category=cat,
                target_code=tcode,
                target_term=tterm,
                synonyms=[syn],
                source="auto",
                enabled=True,
            )
            if res.get("added"):
                registered_items.extend(res.get("items") or [])
        except Exception as exc:
            logger.debug("auto synonym register skipped (%s/%s): %s", cat, syn, exc)

    if registered_items:
        logger.info("auto-registered %d deterministic document synonym(s)", len(registered_items))
    return {"registered": len(registered_items), "items": registered_items}


def defer_new_term_candidate(db: Any, *, term: str) -> dict[str, Any]:
    """AI 建议、镜像里还没有的检查所见新词：不写镜像，改为生成一条字典补充审核的待审候选。

    候选没有文档出处（dict_candidate_sources.doc_id 有外键，不能造假），所以不走
    dict_candidates.add_candidate，直接写表；来源记在 decision_json 的 origin 里，
    否则删文档时会被当成无出处的僵尸候选清掉。人审核通过并发布（create_local）后才进镜像。

    返回 ``deferred=True, created=是否新建``（同词重复采纳不重复建候选）；
    若这个词已经审核发布进了镜像，返回 ``deferred=False`` 和镜像里的真实编码与标准名，
    由调用方把同义词挂上去。
    """
    from app.services import dict_candidates  # 延迟导入：dict_matcher 依赖本模块

    clean_term = str(term or "").strip()
    norm = normalize_synonym(clean_term)
    if len(norm) < 2:
        raise ValueError("新词至少需要两个字符")
    now = utc_now()
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        published = _mirror_standard_codes(db, conn, "exam_basis").get(norm) or {}
        if published:
            target_code, target_term = next(iter(published.items()))
            return {"deferred": False, "target_code": target_code, "target_term": target_term}
        created = conn.execute(
            "INSERT INTO dict_candidates(id, raw, normalized, category, kind, scope, options_json, "
            "review_status, publish_status, decision_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'exam_basis', 'missing', '', '[]', 'pending', 'none', ?, ?, ?) "
            "ON CONFLICT(category, normalized, kind, scope) DO NOTHING RETURNING id",
            (uuid.uuid4().hex, clean_term, norm, json.dumps({"origin": AI_NEW_TERM_ORIGIN}), now, now),
        ).fetchone() is not None
    return {"deferred": True, "created": created}


_AI_SUGGEST_SYSTEM = (
    "你是中文临床医学术语专家，负责为标准医学字典词条补充临床指南和电子病历中高频使用的同义词、简称和英文缩写。"
    "严格纪律："
    "1. 只输出医学界公认、无歧义的同义写法或缩写（如 肌钙蛋白I → cTnI、肌酸激酶同工酶 → CK-MB、ST段压低 → ST段下移）。"
    "2. 禁止编造生僻缩写，禁止输出宽泛上位词或不同概念（如不能把 肌钙蛋白I 写成 心肌酶）。"
    "3. 每个词条最多返回 4 个最常用的同义词；如果该词条没有公认同义词或缩写，返回空数组。"
    "4. 只返回 JSON 对象：{\"items\": [{\"code\": \"原样返回输入的code\", \"synonyms\": [\"同义词1\", \"同义词2\"]}]}。"
)


async def ai_suggest_synonyms(
    db: Any,
    llm_client: Any,
    *,
    category: str,
    query: str | None = None,
    term_codes: list[str] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """按字典类别（可选关键词或指定编码）调 LLM 为真实标准词条生成候选同义词，不直接落库。"""
    ensure_table(db)
    cat = str(category or "").strip()
    if not cat:
        raise ValueError("请选择要生成同义词的字典类别")
    cap = max(1, min(int(limit or 20), 40))

    with db.connect() as conn:
        has_mirror = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'nlp_lexicon_terms'"
        ).fetchone()
        if not has_mirror:
            return {"category": cat, "scanned_terms": 0, "suggestions": []}

        if term_codes:
            clean_codes = [str(c).strip() for c in term_codes if str(c).strip()][:cap]
            if not clean_codes:
                return {"category": cat, "scanned_terms": 0, "suggestions": []}
            ph = ",".join("?" * len(clean_codes))
            rows = conn.execute(
                f"SELECT code, term FROM nlp_lexicon_terms "
                f"WHERE category = ? AND code IN ({ph}) GROUP BY code, term LIMIT ?",
                [cat, *clean_codes, cap],
            ).fetchall()
        elif query and query.strip():
            kw = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT code, term FROM nlp_lexicon_terms "
                "WHERE category = ? AND code != '' AND (term LIKE ? OR code LIKE ?) "
                "ORDER BY LENGTH(term) ASC LIMIT ?",
                (cat, kw, kw, cap),
            ).fetchall()
        else:
            # 默认优先挑选尚未在 dict_synonyms 里建过同义词的简短高频词条
            rows = conn.execute(
                f"SELECT m.code, m.term FROM nlp_lexicon_terms m "
                f"WHERE m.category = ? AND m.code != '' "
                f"AND NOT EXISTS (SELECT 1 FROM {TABLE} s WHERE s.category = m.category AND s.target_code = m.code) "
                f"ORDER BY LENGTH(m.term) ASC, m.term ASC LIMIT ?",
                (cat, cap),
            ).fetchall()

        existing_norms: dict[str, tuple[str, str]] = {
            str(r["norm_synonym"]): (str(r["target_code"]), str(r["target_term"]))
            for r in conn.execute(
                f"SELECT norm_synonym, target_code, target_term FROM {TABLE} WHERE category = ?",
                (cat,),
            ).fetchall()
        }

    term_by_code: dict[str, str] = {}
    for r in rows:
        code = str(r["code"] or "").strip()
        term = str(r["term"] or "").strip()
        if code and term and code not in term_by_code:
            term_by_code[code] = term

    if not term_by_code:
        return {"category": cat, "scanned_terms": 0, "suggestions": []}

    cat_label = dict_sources.category_labels().get(cat, cat)
    lines = [f"- code={code} | term={term}" for code, term in term_by_code.items()]
    user_prompt = (
        f"字典类别：{cat_label}（{cat}）\n"
        f"请为以下 {len(lines)} 条标准词条补充临床常见同义词、简称或英文缩写：\n"
        + "\n".join(lines)
    )

    raw = await llm_client.chat_json(
        user_prompt,
        system=_AI_SUGGEST_SYSTEM,
        temperature=0.0,
        max_tokens=2048,
    )
    items = raw.get("items") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])

    suggestions: list[dict[str, Any]] = []
    seen_batch_norms: set[str] = set()
    for entry in items or []:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code") or "").strip()
        if code not in term_by_code:
            continue  # 严格锚定到输入列表，拒绝幻觉编码
        target_term = term_by_code[code]
        target_norm = normalize_synonym(target_term)
        for syn in split_synonyms(entry.get("synonyms") or []):
            nsyn = normalize_synonym(syn)
            if not nsyn or nsyn == target_norm:
                continue
            if nsyn in existing_norms or nsyn in seen_batch_norms:
                continue  # 已存在或本批内冲突，不重复推荐
            seen_batch_norms.add(nsyn)
            suggestions.append({
                "category": cat,
                "category_label": cat_label,
                "target_code": code,
                "target_term": target_term,
                "synonym": syn,
            })

    return {
        "category": cat,
        "category_label": cat_label,
        "scanned_terms": len(term_by_code),
        "suggestions": suggestions,
    }
