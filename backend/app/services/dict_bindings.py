"""类 → 字典绑定表（``dict_bindings``）。

迁移前这套绑定写死在代码里，散在三处、口径还互相打架：

- :data:`app.services.dict_matcher.DictMatcher.LABEL_TO_CATEGORY`（19 条）：
  抽取期码域——某个类的节点只去哪个 ``category`` 的词条里找码；
- ``dict_matcher._load_terms`` 里的 ``category_to_label``（9 条）+
  :mod:`app.services.dict_identity`：词条该盖哪个 ``dict_code`` 戳
  （写 ``kg_nodes.dict_code``）；
- ``business_sync_service._DICT_ID_TABLES``（2 条）：同步 Oracle 时按哪张
  业务表查 ``DICT_ID``（**本次未动**，仍是该模块的常量，见文末说明）。

现在统一到一张表：**加一个类只加一行数据，不改代码**。行为口径与迁移前
逐项等价，可用 ``python scripts/check_dict_bindings.py`` 对比。

三条语义（列与代码口径一一对应）：

- ``category``：码域。节点只在这个 category 的词条里挂码，跨字典同名词条
  不串类（"低血压"同时在 ICD10 和症状表，靠这一列分清）。
- ``dict_code``：该 category 词条的 ``TableNameEnum`` 戳记，落
  ``kg_nodes.dict_code``。**空串表示这个 category 不参与匹配**：
  ``exam_basis`` 走本地所见字典（``ExamBasisDict``），``tcm`` 字典尚未接入。
- ``dict_table`` / ``dict_name`` / ``dict_seq``：字典身份四元组的其余三列，
  展示与对账用。

同步回业务库的 ``DICT_ID`` 查表仍由
``business_sync_service._DICT_ID_TABLES`` 决定（只有 Disease / LabBasis），
把它也并进本表是下一步，属于同步链路改动，本表先不宣称。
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

logger = logging.getLogger("zoe-cdss")

TABLE = "dict_bindings"

_ensure_lock = threading.Lock()

# 字典身份四元组（TableNameEnum 口径）：dict_code / dict_table / dict_name / dict_seq
_ICD10 = ("ICD10_DICT", "K_ICD10_DICT", "ICD-10疾病标准字典", "7")
_SYMPTOM = ("KNOWLEDGE_SYMPTOM", "K_SYMPTOM_DICT", "症状字典", "6")
_DRUG = ("KNOWLEDGE_DRUG", "K_DRUG_DICT", "药品通用字典", "3")
_LAB = ("KNOWLEDGE_LAB_ITEM", "K_LAB_ITEM_DICT", "检验字典", "4")
_LAB_SUBITEM = ("KNOWLEDGE_LAB_SUBITEM", "K_LAB_SUBITEM_DICT", "检验项目指标", "14")
_EXAM = ("KNOWLEDGE_EXAM", "K_EXAM_ITEM_DICT", "检查字典", "5")
_TREATMENT = ("KNOWLEDGE_TREATMENT", "K_TREATMENT_DICT", "治疗字典", "12")
_OPERATION = ("KNOWLEDGE_OPERATION", "K_OPERATION_HANDLE_DICT", "ICD-9手术标准字典", "11")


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


# 内置默认绑定 = 迁移前 dict_matcher.LABEL_TO_CATEGORY 19 条的逐项等价物。
# 其中 dict_code 取"迁移前词条实际盖到节点上的那个戳"（category 反查口径），
# 而不是 dict_identity.DICT_IDENTITIES 里的登记值——两处对 Disease 不一致，
# 以生效值为准：
#   disease  → StandardDiagnosis → ICD10_DICT（Disease 节点实际带的码）
#   exam_basis → 无身份 → ''（词条不进自动机，码由本地 ExamBasisDict 给）
#   tcm      → 无身份 → ''（业务库中医字典尚未导入镜像表）
BUILTIN_BINDINGS: tuple[dict[str, Any], ...] = (
    # 疾病域
    _row("Disease", "disease", _ICD10),
    _row("StandardDiagnosis", "disease", _ICD10),   # 历史别名：诊断ICD-10 / ICD10
    _row("Complication", "disease", _ICD10),
    # 症状 / 药品
    _row("Symptom", "symptom", _SYMPTOM),
    _row("Drug", "drug", _DRUG),
    _row("Medication", "drug", _DRUG),              # 历史别名
    # 检验（项目 / 子项）
    _row("LabCheck", "lab", _LAB),
    _row("LabItem", "lab", _LAB),                   # 历史别名
    _row("LabBasis", "lab_subitem", _LAB_SUBITEM),
    _row("LabSubitem", "lab_subitem", _LAB_SUBITEM),  # 历史别名：检验细项
    # 检查（项目 / 所见）
    _row("Check", "exam", _EXAM),
    _row("ExamItem", "exam", _EXAM),                # 历史别名
    _row("ExamBasis", "exam_basis", None),          # 本地所见字典，不挂业务码
    _row("ExamObservation", "exam_basis", None),    # 历史别名：检查发现
    # 治疗 / 手术
    _row("Treatment", "treatment", _TREATMENT),
    _row("TreatmentItem", "treatment", _TREATMENT),  # 历史别名
    _row("Operation", "procedure", _OPERATION),
    _row("Procedure", "procedure", _OPERATION),     # 历史别名
    # 中医（字典未接入，先占 category 位；dict_code 为空 = 暂不参与匹配）
    _row("TcmPrescription", "tcm", None),
)

# 内置默认值的只读投影（迁移前 LABEL_TO_CATEGORY 的等价物），
# 供测试与"表读失败"时的兜底使用；运行时一律以表为准。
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
        """该类的词条是否参与 AC 匹配（dict_code 为空即不参与）。"""
        return bool(self.enabled and self.dict_code)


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
        # INSERT OR IGNORE：已有行（可能被页面改过）永不覆盖，
        # 种子只负责把缺的补齐——升级既有库时不打乱人工配置。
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


def ensure_table(db: Any) -> None:
    """建表 + 补种子（幂等；每个 db 实例只跑一次）。

    用实例标记而不是 ``ensure_once(db.path)``：测试里的轻量 db stub 没有
    ``path``，按 path 做键会让所有 stub 共用一次初始化、后面的库缺表。
    """
    if getattr(db, "_dict_bindings_ready", False):
        return
    with _ensure_lock:
        if getattr(db, "_dict_bindings_ready", False):
            return
        _create_and_seed(db)
        try:
            setattr(db, "_dict_bindings_ready", True)
        except AttributeError:  # __slots__ 之类的只读对象：下次再查不影响正确性
            pass


def signature(db: Any) -> tuple[int, str]:
    """表内容指纹（行数 + 最近更新时间）：变了就重载缓存。

    补绑定是 UPDATE，行数不变；只按行数判断会让常驻进程永远用旧配置
    （同 ``DictMatcher`` 对词表的处理）。
    """
    try:
        with db.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM {TABLE}"
            ).fetchone()
    except sqlite3.OperationalError:
        return (-1, "")
    return (int(row[0]), str(row[1] or ""))


# 表指纹节流：每次查表要新开一条 sqlite 连接（实测约 2ms）。绑定查询在
# 「逐节点判断缺码算不算缺陷」里是热路径，不节流会把成本放大到每文档
# 几百毫秒。2 秒的窗口既能感知外部直接改库，又不拖慢抽取；
# 进程内写入方调 invalidate_cache() 可立即生效。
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
    """单个类的绑定；未配置返回 None（= 这个类不挂码）。"""
    code = str(class_code or "").strip()
    if not code:
        return None
    binding = load_bindings(db).get(code)
    if binding is not None and not binding.enabled:
        return None
    return binding


def category_map(db: Any) -> dict[str, str]:
    """class_code → category（码域约束用）。"""
    return {
        code: binding.category
        for code, binding in load_bindings(db).items()
        if binding.enabled
    }


def category_dict_code(db: Any) -> dict[str, str]:
    """category → dict_code（词条戳记用）。空串 = 该 category 不参与匹配。

    同一 category 下多个类应指向同一个 dict_code；先收非空值，再用空值补齐
    只出现空值的 category。
    """
    bindings = [b for b in load_bindings(db).values() if b.enabled]
    mapping: dict[str, str] = {}
    for binding in bindings:
        if binding.dict_code:
            mapping.setdefault(binding.category, binding.dict_code)
    for binding in bindings:
        mapping.setdefault(binding.category, "")
    return mapping


def invalidate_cache() -> None:
    """清进程内缓存（测试与运维脚本用；正常路径靠表指纹自失效）。"""
    with _cache_lock:
        _cache.clear()
        _sig_cache.clear()


# ─────────────────────────────── 写操作（页面编辑器用） ───────────────────

_CLASS_CODE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CATEGORY_RE = re.compile(r"[a-z0-9_]{1,32}")


def identity_options() -> list[dict[str, str]]:
    """可选字典身份（内置绑定里去重后的四元组），供页面下拉。"""
    seen: dict[str, dict[str, str]] = {}
    for row in BUILTIN_BINDINGS:
        code = row["dict_code"]
        if not code or code in seen:
            continue
        seen[code] = {
            "dict_code": code,
            "dict_table": row["dict_table"],
            "dict_name": row["dict_name"],
            "dict_seq": row["dict_seq"],
        }
    return list(seen.values())


def category_options(db: Any) -> list[str]:
    """可选 category：字典源注册的 + 表里已用的 + 本地/未接的两个。"""
    from app.services.dict_sources import DICT_TABLE_SOURCES, KNOWLEDGE_TABLE_SOURCES

    values = {source.category for source in (*DICT_TABLE_SOURCES.values(), *KNOWLEDGE_TABLE_SOURCES.values())}
    values.update(binding.category for binding in load_bindings(db).values())
    values.update({"exam_basis", "tcm"})
    return sorted(v for v in values if v)


def upsert_binding(
    db: Any,
    class_code: str,
    *,
    category: str,
    dict_code: str = "",
    dict_table: str = "",
    dict_name: str = "",
    dict_seq: str = "",
    enabled: bool = True,
) -> tuple[DictBinding, int]:
    """新增或修改一个类的绑定，返回 (该行, 同类别被一起改写的兄弟行数)。

    同一 category 下所有类共用一本字典（``category_dict_code`` 的取数口径），
    所以改 dict_code 会同步写到该 category 的所有行，避免出现"同一类别两个
    字典、谁生效看行序"的歧义。
    """
    code = str(class_code or "").strip()
    if not _CLASS_CODE_RE.fullmatch(code):
        raise ValueError("类编码需为字母/下划线开头的英文标识（如 Component）")
    category = str(category or "").strip()
    if not _CATEGORY_RE.fullmatch(category):
        raise ValueError("字典类别需为小写字母/数字/下划线（与词表 category 一致）")

    fields = (
        category,
        str(dict_code or "").strip(),
        str(dict_table or "").strip(),
        str(dict_name or "").strip(),
        str(dict_seq or "").strip(),
        1 if enabled else 0,
    )
    ensure_table(db)
    now = utc_now()
    affected = 0
    with db.connect() as conn:
        existing = conn.execute(
            f"SELECT source FROM {TABLE} WHERE class_code = ?", (code,)
        ).fetchone()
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
        # 同类别兄弟行同步字典身份（dict_code/table/name/seq），enabled 各自独立。
        affected = conn.execute(
            f"UPDATE {TABLE} SET dict_code = ?, dict_table = ?, dict_name = ?, dict_seq = ?, "
            "updated_at = ? WHERE category = ? AND class_code <> ? "
            "AND (dict_code <> ? OR dict_table <> ? OR dict_name <> ? OR dict_seq <> ?)",
            (
                fields[1], fields[2], fields[3], fields[4], now, category, code,
                fields[1], fields[2], fields[3], fields[4],
            ),
        ).rowcount
    invalidate_cache()
    # 用 load_bindings 而不是 binding_for：停用的行也要能读回来（页面要显示它）。
    binding = load_bindings(db).get(code)
    if binding is None:  # 刚写入又查不到，只可能是并发删除
        raise KeyError(f"绑定未落库：{code}")
    return binding, max(0, int(affected or 0))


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
