"""类 → 字典绑定表（``dict_bindings``）。

统一收口：
1. 抽取期码域（``DictMatcher``）与本地所见词典门控（``ExamBasisDict``）；
2. 节点字典戳记（``kg_nodes.dict_code``）；
3. 业务库同步 ``DICT_ID / DICT_NAME`` 查表目标（``BusinessSyncService`` 消费本表 + ``dict_sources``）。

两层职责清晰分离：
- **类别 → 字典身份**：由 ``dict_sources`` 提供默认注册，支持通过
  ``update_category_identity`` 显式修改整个类别的业务字典；
- **类 → 字典类别**：通过 ``upsert_binding`` 维护。新增/绑定类时若未显式指定
  ``dict_code``，自动继承该 ``category`` 当前的字典身份，**绝不会误清空同类别兄弟行**。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

from app.db.database import utc_now
from app.services import dict_sources

logger = logging.getLogger("zoe-cdss")

TABLE = "dict_bindings"

# 临床强契约类：同步业务库时必须成功锚定到有效 DICT_ID，否则拒推
STRICT_SYNC_ANCHOR_CLASSES: frozenset[str] = frozenset({"Disease", "LabBasis"})

_ensure_lock = threading.Lock()

# 字典身份四元组（派生自 dict_sources，单一权威）
def _id_tuple(code: str) -> tuple[str, str, str, str]:
    info = dict_sources.identity_by_code(code)
    if info is None:
        return ("", "", "", "")
    return (info["dict_code"], info["dict_table"], info["dict_name"], info["dict_seq"])


_ICD10 = _id_tuple("ICD10_DICT")
_SYMPTOM = _id_tuple("KNOWLEDGE_SYMPTOM")
_DRUG = _id_tuple("KNOWLEDGE_DRUG")
_LAB = _id_tuple("KNOWLEDGE_LAB_ITEM")
_LAB_SUBITEM = _id_tuple("KNOWLEDGE_LAB_SUBITEM")
_EXAM = _id_tuple("KNOWLEDGE_EXAM")
_TREATMENT = _id_tuple("KNOWLEDGE_TREATMENT")
_OPERATION = _id_tuple("KNOWLEDGE_OPERATION")
_TCM = _id_tuple("TCM_KNOWLEDGE")


def _row(class_code: str, category: str, identity: tuple[str, str, str, str] | None = None) -> dict[str, Any]:
    dict_code, dict_table, dict_name, dict_seq = identity or ("", "", "", "")
    return {
        "class_code": class_code,
        "category": category,
        "dict_code": dict_code,
        "dict_table": dict_table,
        "dict_name": dict_name,
        "dict_seq": dict_seq,
    }


BUILTIN_BINDINGS: tuple[dict[str, Any], ...] = (
    # 疾病域
    _row("Disease", "disease", _ICD10),
    _row("StandardDiagnosis", "disease", _ICD10),     # 历史别名：诊断ICD-10 / ICD10
    _row("Complication", "disease", _ICD10),
    # 症状 / 药品
    _row("Symptom", "symptom", _SYMPTOM),
    _row("Drug", "drug", _DRUG),
    _row("Medication", "drug", _DRUG),                # 历史别名
    # 检验（项目 / 子项）
    _row("LabCheck", "lab", _LAB),
    _row("LabItem", "lab", _LAB),                     # 历史别名
    _row("LabBasis", "lab_subitem", _LAB_SUBITEM),
    _row("LabSubitem", "lab_subitem", _LAB_SUBITEM),  # 历史别名：检验细项
    # 检查（项目 / 所见）
    _row("Check", "exam", _EXAM),
    _row("ExamItem", "exam", _EXAM),                  # 历史别名
    _row("ExamBasis", "exam_basis", None),            # 本地所见字典（ExamBasisDict），不挂业务码表
    _row("ExamObservation", "exam_basis", None),      # 历史别名：检查发现
    # 治疗 / 手术
    _row("Treatment", "treatment", _TREATMENT),
    _row("TreatmentItem", "treatment", _TREATMENT),   # 历史别名
    _row("Operation", "procedure", _OPERATION),
    _row("Procedure", "procedure", _OPERATION),       # 历史别名
    # 中医（暂时使用业务库 K_KNOWLEDGE TYPE=24 参与 AC 挂码与同步 DICT_ID 查表）
    _row("TcmPrescription", "tcm", _TCM),
)

# 内置默认值的只读投影，供测试与兜底使用；运行时一律以表为准。
BUILTIN_CATEGORIES: dict[str, str] = {row["class_code"]: row["category"] for row in BUILTIN_BINDINGS}


@dataclass(frozen=True)
class DictBinding:
    """一个类的字典绑定。"""

    class_code: str
    category: str
    dict_code: str = ""
    dict_table: str = ""
    dict_name: str = ""
    dict_seq: str = ""
    source: str = "builtin"
    enabled: bool = True

    @property
    def matchable(self) -> bool:
        """该类的词条是否参与 AC 自动机匹配（dict_code 为空即不进自动机）。"""
        return bool(self.enabled and self.dict_code)

    @property
    def source_kind(self) -> str:
        """来源类型：oracle_dict / oracle_knowledge / local_dict / unconfigured。"""
        return dict_sources.source_kind_for(self.category, self.dict_code)

    @property
    def sync_mode(self) -> str:
        """同步回业务库策略：strict / best_effort / local_alias / none。"""
        if not self.enabled:
            return "none"
        if self.category in dict_sources.LOCAL_DICT_SOURCES:
            return "local_alias"
        target = dict_sources.resolve_sync_table(self.dict_code, self.dict_table)
        if target is None:
            return "none"
        if self.class_code in STRICT_SYNC_ANCHOR_CLASSES:
            return "strict"
        return "best_effort"


def _create_and_seed(db: Any) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {TABLE} ("
            "class_code TEXT PRIMARY KEY, "
            "category TEXT NOT NULL, "
            "dict_code TEXT NOT NULL DEFAULT '', "
            "dict_table TEXT NOT NULL DEFAULT '', "
            "dict_name TEXT NOT NULL DEFAULT '', "
            "dict_seq TEXT NOT NULL DEFAULT '', "
            "source TEXT NOT NULL DEFAULT 'builtin', "
            "enabled INTEGER NOT NULL DEFAULT 1, "
            "created_at TEXT NOT NULL DEFAULT '', "
            "updated_at TEXT NOT NULL DEFAULT '')"
        )
        conn.executemany(
            f"INSERT OR IGNORE INTO {TABLE}"
            "(class_code, category, dict_code, dict_table, dict_name, dict_seq, "
            " source, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'builtin', 1, ?, ?)",
            [
                (
                    row["class_code"], row["category"], row["dict_code"],
                    row["dict_table"], row["dict_name"], row["dict_seq"], now, now,
                )
                for row in BUILTIN_BINDINGS
            ],
        )
        # 既有库平滑升级：早期种子里 TcmPrescription 的 dict_code 留空，
        # 仅在仍为 builtin 且未手工配置 dict_code 时补齐为 K_KNOWLEDGE TYPE=24。
        conn.execute(
            f"UPDATE {TABLE} SET dict_code = ?, dict_table = ?, dict_name = ?, dict_seq = ?, updated_at = ? "
            "WHERE class_code = 'TcmPrescription' AND source = 'builtin' AND category = 'tcm' AND dict_code = ''",
            (*_TCM, now),
        )


def ensure_table(db: Any) -> None:
    """建表 + 补种子（幂等；每个 db 实例只跑一次）。"""
    if getattr(db, "_dict_bindings_ready", False):
        return
    with _ensure_lock:
        if getattr(db, "_dict_bindings_ready", False):
            return
        _create_and_seed(db)
        try:
            setattr(db, "_dict_bindings_ready", True)
        except AttributeError:
            pass


def signature(db: Any) -> tuple[int, str]:
    """表内容指纹（行数 + 最近更新时间）：变了就重载缓存。"""
    try:
        with db.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM {TABLE}"
            ).fetchone()
    except sqlite3.OperationalError:
        return (-1, "")
    return (int(row[0]), str(row[1] or ""))


_REFRESH_SECONDS: float = 2.0
_sig_cache: dict[str, tuple[float, tuple[int, str]]] = {}


def _cache_key(db: Any) -> str:
    return str(getattr(db, "path", "") or f"obj-{id(db)}")


def current_signature(db: Any) -> tuple[int, str]:
    """带节流的表指纹（热路径用）。"""
    key = _cache_key(db)
    now = time.monotonic()
    cached = _sig_cache.get(key)
    if cached is not None and now - cached[0] < _REFRESH_SECONDS:
        return cached[1]
    sig = signature(db)
    _sig_cache[key] = (now, sig)
    return sig


_cache: dict[str, tuple[tuple[int, str], dict[str, DictBinding]]] = {}
_cache_lock = threading.Lock()


def load_bindings(db: Any) -> dict[str, DictBinding]:
    """class_code → DictBinding（按表指纹缓存）。"""
    ensure_table(db)
    sig = current_signature(db)
    key = _cache_key(db)
    cached = _cache.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    with db.connect() as conn:
        rows = conn.execute(f"SELECT * FROM {TABLE}").fetchall()
    mapping = {
        str(row["class_code"]): DictBinding(
            class_code=str(row["class_code"]),
            category=str(row["category"] or ""),
            dict_code=str(row["dict_code"] or ""),
            dict_table=str(row["dict_table"] or ""),
            dict_name=str(row["dict_name"] or ""),
            dict_seq=str(row["dict_seq"] or ""),
            source=str(row["source"] or "builtin"),
            enabled=bool(row["enabled"]),
        )
        for row in rows
    }
    with _cache_lock:
        _cache[key] = (sig, mapping)
    return mapping


def binding_for(db: Any, class_code: str) -> DictBinding | None:
    """单个类的绑定；未配置或已停用返回 None（= 这个类不挂码）。"""
    code = str(class_code or "").strip()
    if not code:
        return None
    binding = load_bindings(db).get(code)
    if binding is not None and not binding.enabled:
        return None
    return binding


def category_map(db: Any) -> dict[str, str]:
    """class_code → category（码域约束用，仅含已启用）。"""
    return {
        code: binding.category
        for code, binding in load_bindings(db).items()
        if binding.enabled
    }


def category_dict_code(db: Any) -> dict[str, str]:
    """category → dict_code（词条戳记用，仅含已启用）。空串 = 该 category 不进 AC 自动机。"""
    bindings = [b for b in load_bindings(db).values() if b.enabled]
    mapping: dict[str, str] = {}
    for binding in bindings:
        if binding.dict_code:
            mapping.setdefault(binding.category, binding.dict_code)
    for binding in bindings:
        mapping.setdefault(binding.category, "")
    return mapping


def invalidate_cache() -> None:
    """清进程内缓存（写路径与测试用）。"""
    with _cache_lock:
        _cache.clear()
        _sig_cache.clear()


# ─────────────────────────────── 写操作（页面编辑器用） ───────────────────

_CLASS_CODE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CATEGORY_RE = re.compile(r"[a-z0-9_]{1,32}")


def identity_options() -> list[dict[str, str]]:
    """可选字典身份（派生自 dict_sources 统一目录，含标准码表 + 中医知识源）。"""
    return dict_sources.identity_catalog()


def category_options(db: Any) -> list[str]:
    """可选 category：字典源注册的 + 本地词典 + 表里已用的。"""
    values = {
        source.category
        for source in (*dict_sources.DICT_TABLE_SOURCES.values(), *dict_sources.KNOWLEDGE_TABLE_SOURCES.values())
    }
    values.update(dict_sources.LOCAL_DICT_SOURCES.keys())
    values.update(binding.category for binding in load_bindings(db).values())
    return sorted(v for v in values if v)


def _resolve_identity_tuple(
    dict_code: str,
    dict_table: str = "",
    dict_name: str = "",
    dict_seq: str = "",
) -> tuple[str, str, str, str]:
    """给定 dict_code 时自动从 dict_sources 补齐缺省的四元组字段。"""
    code = str(dict_code or "").strip()
    table = str(dict_table or "").strip()
    name = str(dict_name or "").strip()
    seq = str(dict_seq or "").strip()
    if code:
        known = dict_sources.identity_by_code(code)
        if known is not None:
            table = table or known["dict_table"]
            name = name or known["dict_name"]
            seq = seq or known["dict_seq"]
    return (code, table, name, seq)


def _current_category_identity(conn: Any, category: str) -> tuple[str, str, str, str] | None:
    """读取某 category 当前生效的字典四元组（表内已有行优先，其次 dict_sources 默认）。"""
    row = conn.execute(
        f"SELECT dict_code, dict_table, dict_name, dict_seq FROM {TABLE} "
        "WHERE category = ? AND dict_code <> '' ORDER BY enabled DESC, updated_at DESC LIMIT 1",
        (category,),
    ).fetchone()
    if row is not None:
        return (
            str(row["dict_code"] or ""),
            str(row["dict_table"] or ""),
            str(row["dict_name"] or ""),
            str(row["dict_seq"] or ""),
        )
    default_id = dict_sources.default_identity_for_category(category)
    if default_id is not None:
        return (
            default_id["dict_code"],
            default_id["dict_table"],
            default_id["dict_name"],
            default_id["dict_seq"],
        )
    return None


def upsert_binding(
    db: Any,
    class_code: str,
    *,
    category: str,
    dict_code: str | None = None,
    dict_table: str | None = None,
    dict_name: str | None = None,
    dict_seq: str | None = None,
    enabled: bool = True,
    propagate_category: bool | None = None,
) -> tuple[DictBinding, int]:
    """新增或修改一个类的绑定，返回 (该行, 同类别被一起改写的兄弟行数)。

    核心防呆：
    - 当 ``dict_code is None``（仅绑定类到某个类别、未显式指定字典）时，自动继承该
      ``category`` 当前的字典身份，且**绝不覆盖兄弟行**；
    - 新增行若传入空 ``dict_code=''`` 且该类别已有现存非空字典，默认拒绝清空兄弟行
      （改整个类别的字典请调用 ``update_category_identity``）。
    """
    code = str(class_code or "").strip()
    if not _CLASS_CODE_RE.fullmatch(code):
        raise ValueError("类编码需为字母/下划线开头的英文标识（如 Component）")
    category = str(category or "").strip()
    if not _CATEGORY_RE.fullmatch(category):
        raise ValueError("字典类别需为小写字母/数字/下划线（与词表 category 一致）")

    ensure_table(db)
    now = utc_now()
    affected = 0
    with db.connect() as conn:
        existing = conn.execute(
            f"SELECT source, category, dict_code, dict_table, dict_name, dict_seq FROM {TABLE} WHERE class_code = ?",
            (code,),
        ).fetchone()
        inherited = _current_category_identity(conn, category)

        if dict_code is None:
            # 仅配置类 → 类别归属：继承该类别现有字典身份，不动兄弟行
            d_code, d_table, d_name, d_seq = inherited or ("", "", "", "")
            should_propagate = False
        else:
            d_code, d_table, d_name, d_seq = _resolve_identity_tuple(
                dict_code,
                dict_table or "",
                dict_name or "",
                dict_seq or "",
            )
            if existing is None and not d_code and inherited and inherited[0]:
                # 新增类时误传空 dict_code：继承类别字典而不清空全类别兄弟行
                d_code, d_table, d_name, d_seq = inherited
                should_propagate = False
            else:
                should_propagate = True if propagate_category is None else bool(propagate_category)

        fields = (category, d_code, d_table, d_name, d_seq, 1 if enabled else 0)
        if existing is None:
            conn.execute(
                f"INSERT INTO {TABLE}"
                "(class_code, category, dict_code, dict_table, dict_name, dict_seq, "
                " source, enabled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'user', ?, ?, ?)",
                (code, *fields, now, now),
            )
        else:
            conn.execute(
                f"UPDATE {TABLE} SET category = ?, dict_code = ?, dict_table = ?, "
                "dict_name = ?, dict_seq = ?, enabled = ?, updated_at = ? WHERE class_code = ?",
                (*fields, now, code),
            )
        if should_propagate:
            affected = conn.execute(
                f"UPDATE {TABLE} SET dict_code = ?, dict_table = ?, dict_name = ?, dict_seq = ?, "
                "updated_at = ? WHERE category = ? AND class_code <> ? "
                "AND (dict_code <> ? OR dict_table <> ? OR dict_name <> ? OR dict_seq <> ?)",
                (
                    d_code, d_table, d_name, d_seq, now, category, code,
                    d_code, d_table, d_name, d_seq,
                ),
            ).rowcount
    invalidate_cache()
    binding = load_bindings(db).get(code)
    if binding is None:
        raise KeyError(f"绑定未落库：{code}")
    return binding, max(0, int(affected or 0))


def update_category_identity(
    db: Any,
    category: str,
    *,
    dict_code: str = "",
    dict_table: str = "",
    dict_name: str = "",
    dict_seq: str = "",
) -> dict[str, Any]:
    """显式修改整个字典类别（category）对应的业务字典身份（Layer A 专用入口）。"""
    cat = str(category or "").strip()
    if not _CATEGORY_RE.fullmatch(cat):
        raise ValueError("字典类别需为小写字母/数字/下划线（与词表 category 一致）")
    d_code, d_table, d_name, d_seq = _resolve_identity_tuple(dict_code, dict_table, dict_name, dict_seq)
    ensure_table(db)
    now = utc_now()
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT class_code FROM {TABLE} WHERE category = ? ORDER BY class_code",
            (cat,),
        ).fetchall()
        if not rows:
            raise KeyError(f"字典类别下尚无绑定类：{cat}")
        affected = conn.execute(
            f"UPDATE {TABLE} SET dict_code = ?, dict_table = ?, dict_name = ?, dict_seq = ?, "
            "updated_at = ? WHERE category = ?",
            (d_code, d_table, d_name, d_seq, now, cat),
        ).rowcount
    invalidate_cache()
    return {
        "category": cat,
        "dict_code": d_code,
        "dict_table": d_table,
        "dict_name": d_name,
        "dict_seq": d_seq,
        "affected_classes": [str(r["class_code"]) for r in rows],
        "affected": max(0, int(affected or 0)),
    }


def delete_binding(db: Any, class_code: str) -> None:
    """删除一个类的绑定。内置种子行不允许删除（应改为停用）。"""
    code = str(class_code or "").strip()
    ensure_table(db)
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT source FROM {TABLE} WHERE class_code = ?", (code,)
        ).fetchone()
        if row is None:
            raise KeyError(f"未找到字典绑定：{code}")
        if str(row["source"] or "") == "builtin":
            raise ValueError("内置绑定不能删除，请改为停用（enabled=false）")
        conn.execute(f"DELETE FROM {TABLE} WHERE class_code = ?", (code,))
    invalidate_cache()
