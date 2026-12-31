"""规则分类的「证据来源」配置服务。

一个规则分类（suspected / differential）声明它用疾病的哪些图谱关系当证据。

- **来源注册表 EVIDENCE_SOURCES**（代码内常量）：可出现在配置页的疾病关系。
  其中检验依据 / 检查依据 / 症状已接入规则引擎（Oracle KG_RULE_LEAVES.ITEM_KIND
  只认 lab / exam / symptom）；检验项目 / 检查项目 / 治疗 / 手术 / 用药只为登记配置，
  默认不勾选，勾选后不参与起草（``engine_supported=False``）。
- **rule_category_configs 表**：每个分类存「启用了哪些来源」和起草约束。

入选过滤（只取确诊角色、症状须有引句等）是内置的质量门槛，不再做成开关，
固定值见 ``rule_generation_service.DEFAULT_EVIDENCE_FILTERS``。
"""

from __future__ import annotations

import copy
import json
from typing import Any

from app.db.database import Database, utc_now
from app.db.schema import ensure_once

BUILTIN_CATEGORIES = ("suspected", "differential")

# ── 证据来源注册表 ──────────────────────────────────────────────────
# key = enabled_item_kinds 里存的值；leaf_kind = 规则叶子的 item_kind，
# 也是同步到 Oracle KG_RULE_LEAVES.ITEM_KIND 的值（引擎只认 lab / exam / symptom）。

EVIDENCE_SOURCES: dict[str, dict[str, Any]] = {
    "lab": {
        "label": "检验依据",
        "relation_type": "DISEASE_HAS_LAB_BASIS",
        "target_class": "LabBasis",
        "leaf_kind": "lab",
        "engine_supported": True,
        "standard_required": True,
        "judgment": "按单项标准判定（方向 / 百分位 / 倍数 / 绝对值）",
        "sort_order": 10,
    },
    "exam": {
        "label": "检查依据",
        "relation_type": "DISEASE_HAS_EXAM_BASIS",
        "target_class": "ExamBasis",
        "leaf_kind": "exam",
        "engine_supported": True,
        "standard_required": True,
        "judgment": "按单项标准判定（阳性 / 阴性 / 绝对值）",
        "sort_order": 20,
    },
    "symptom": {
        "label": "症状",
        "relation_type": "HAS_SYMPTOM",
        "target_class": "Symptom",
        "leaf_kind": "symptom",
        "engine_supported": True,
        "standard_required": False,
        "judgment": "有无该症状",
        "sort_order": 30,
    },
    # ── 仅登记配置的来源：可勾选、默认不选，暂不参与起草 ────────────────
    "lab_item": {
        "label": "检验项目",
        "relation_type": "RECOMMEND_LAB_CHECK",
        "target_class": "LabCheck",
        "leaf_kind": None,
        "engine_supported": False,
        "standard_required": False,
        "judgment": "推荐检验项目，无判定口径",
        "unsupported_reason": "推荐类关系，尚未接入规则起草与引擎判定",
        "sort_order": 40,
    },
    "exam_item": {
        "label": "检查项目",
        "relation_type": "RECOMMEND_CHECK",
        "target_class": "Check",
        "leaf_kind": None,
        "engine_supported": False,
        "standard_required": False,
        "judgment": "推荐检查项目，无判定口径",
        "unsupported_reason": "推荐类关系，尚未接入规则起草与引擎判定",
        "sort_order": 50,
    },
    "treatment": {
        "label": "治疗",
        "relation_type": "RECOMMEND_TREATMENT",
        "target_class": "Treatment",
        "leaf_kind": None,
        "engine_supported": False,
        "standard_required": False,
        "judgment": "推荐治疗项目，无判定口径",
        "unsupported_reason": "处置类关系，尚未接入规则起草与引擎判定",
        "sort_order": 60,
    },
    "operation": {
        "label": "手术",
        "relation_type": "RECOMMEND_OPERATION",
        "target_class": "Operation",
        "leaf_kind": None,
        "engine_supported": False,
        "standard_required": False,
        "judgment": "推荐手术项目，无判定口径",
        "unsupported_reason": "处置类关系，尚未接入规则起草与引擎判定",
        "sort_order": 70,
    },
    "medication": {
        "label": "用药",
        "relation_type": "DISEASE_HAS_INDICATED_DRUG",
        "target_class": "Drug",
        "leaf_kind": None,
        "engine_supported": False,
        "standard_required": False,
        "judgment": "推荐药品，无判定口径",
        "unsupported_reason": "处置类关系，尚未接入规则起草与引擎判定",
        "sort_order": 80,
    },
}

SUPPORTED_SOURCES = tuple(EVIDENCE_SOURCES.keys())
_SUPPORTED_RELATIONS = {meta["relation_type"] for meta in EVIDENCE_SOURCES.values()}
SOURCE_BY_RELATION = {meta["relation_type"]: key for key, meta in EVIDENCE_SOURCES.items()}


def evidence_source_meta(key: str, *, available: bool = True) -> dict[str, Any]:
    """来源的对外形态：engine_supported / available 如实反映能力，前端据此标注。"""
    meta = EVIDENCE_SOURCES[key]
    return {
        "kind": key,
        "label": meta["label"],
        "relation_type": meta["relation_type"],
        "target_class": meta["target_class"],
        "leaf_kind": meta["leaf_kind"],
        "engine_supported": bool(meta["engine_supported"]),
        "standard_required": meta["standard_required"],
        "judgment": meta["judgment"],
        "unsupported_reason": meta.get("unsupported_reason", ""),
        "in_template": available,
        "available": available,
    }


def _json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    try:
        loaded = json.loads(raw or "null")
        return loaded if isinstance(loaded, type(default)) else copy.deepcopy(default)
    except (TypeError, ValueError):
        return copy.deepcopy(default)


DEFAULT_CATEGORY_CONFIGS: dict[str, dict[str, Any]] = {
    "suspected": {
        "category": "suspected",
        "display_name": "疑似疾病规则",
        "description": "当患者检验、检查或症状满足指定组合时，在 CDSS 中优先提示对应疑似疾病。",
        "enabled_item_kinds": ["lab", "exam", "symptom"],
        "role_config": {
            "rule_template": "combination",
            "is_builtin": True,
        },
        "constraints": {
            "min_leaves": 2,
            "max_leaves": 4,
            "manual_max_leaves": 6,
            "max_rules_per_disease": 3,
            "allowed_logic_modes": ["k_of_n", "all_groups"],
            "require_objective_leaf": True,
            "allow_inferred_for_specialist_pack": False,
            "default_tiers": {"confirm": 35, "early": 25},
        },
    },
    "differential": {
        "category": "differential",
        "display_name": "鉴别诊断规则",
        "description": "围绕疑似主疾病 A，严格按配置的证据来源（检验依据 / 检查依据 / 症状）评估待鉴别疾病 B。",
        "enabled_item_kinds": ["exam", "lab", "symptom"],
        "role_config": {
            "rule_template": "differential",
            "is_builtin": True,
        },
        "constraints": {
            "min_leaves": 1,
            "max_leaves": 4,
            "manual_max_leaves": 6,
            "max_rules_per_disease": 20,
            "require_human_review_for_must_rule_out": True,
            "filter_empty_or_self_edges": True,
            "include_suggest_tests": False,
        },
    },
}


class RuleCategoryConfigService:
    """内置分类的「启用了哪些证据来源」配置 + 来源统计。"""

    def __init__(self, db: Database):
        self.db = db
        self._ensure_tables()

    # ── 存储 ──────────────────────────────────────────────────────────

    def _ensure_tables(self) -> None:
        ensure_once(self.db.path, "rule-category-configs", self._create_and_seed)

    def _create_and_seed(self) -> None:
        now = utc_now()
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rule_category_configs (
                    category TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    enabled_item_kinds_json TEXT NOT NULL,
                    role_config_json TEXT NOT NULL,
                    constraints_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # 历史库可能带 evidence_filters_json 列（入选开关），已废弃，不再读写。
            for category, cfg in DEFAULT_CATEGORY_CONFIGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO rule_category_configs("
                    "category, display_name, description, enabled_item_kinds_json, "
                    "role_config_json, constraints_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        category,
                        cfg["display_name"],
                        cfg["description"],
                        json.dumps(cfg["enabled_item_kinds"], ensure_ascii=False),
                        json.dumps(cfg["role_config"], ensure_ascii=False),
                        json.dumps(cfg["constraints"], ensure_ascii=False),
                        now,
                    ),
                )

    # ── 证据来源清单 ──────────────────────────────────────────────────

    def _template_available_kinds(self) -> set[str] | None:
        """图谱模板声明、且引擎支持的来源 key；None = 模板表缺失，回落为全部已支持来源。"""
        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relation_templates'"
            ).fetchone()
            if not exists:
                return None
            declared = {
                str(r["relation_code"] or "").upper()
                for r in conn.execute(
                    "SELECT DISTINCT relation_code FROM kg_relation_templates "
                    "WHERE source_class_code = 'Disease'"
                ).fetchall()
                if str(r["relation_code"] or "").strip()
            }
        return {key for key, meta in EVIDENCE_SOURCES.items() if meta["relation_type"] in declared}

    def _hydrate(self, row: Any, *, template_kinds: set[str] | None = None) -> dict[str, Any]:
        cat = str(row["category"])
        default = DEFAULT_CATEGORY_CONFIGS.get(cat, {})
        raw_enabled = _json_loads(row["enabled_item_kinds_json"], [])
        raw_enabled_lower = [str(k).lower() for k in raw_enabled]
        if template_kinds is None:
            template_kinds = self._template_available_kinds()
        if template_kinds is None:
            template_kinds = set(SUPPORTED_SOURCES)
        avail_set = set(template_kinds)
        default_order = list(default.get("enabled_item_kinds") or SUPPORTED_SOURCES)
        avail = [k for k in default_order if k in avail_set]
        for kind in SUPPORTED_SOURCES:
            if kind in avail_set and kind not in avail:
                avail.append(kind)
        enabled = [k for k in raw_enabled_lower if k in avail_set]
        if not enabled:
            enabled = [k for k in (default.get("enabled_item_kinds") or []) if k in avail_set]
        if not enabled:
            enabled = list(avail)
        role_config = _json_loads(row["role_config_json"], {})
        constraints = _json_loads(row["constraints_json"], {})
        if cat == "differential":
            # 证据来源仅含检验依据/检查依据/症状，不再绕过配置往规则条件塞检查/检验项目
            constraints["include_suggest_tests"] = False
            if int(constraints.get("max_rules_per_disease") or 0) <= 10:
                constraints["max_rules_per_disease"] = 20
            if int(constraints.get("max_leaves") or 0) > 4:
                constraints["max_leaves"] = 4
        default_template = "differential" if cat == "differential" else "combination"
        rule_template = str(
            (default.get("role_config") or {}).get("rule_template")
            or role_config.get("rule_template")
            or default_template
        ).lower()
        if rule_template not in ("combination", "differential"):
            rule_template = default_template
        desc = row["description"] if row["description"] is not None else default.get("description", "")
        if cat == "differential" and "区分检查" in str(desc):
            desc = default.get("description", "")
        return {
            "category": cat,
            "display_name": row["display_name"] or default.get("display_name", cat),
            "description": desc,
            "is_builtin": cat in BUILTIN_CATEGORIES,
            "rule_template": rule_template,
            "enabled_item_kinds": enabled,
            "available_item_kinds": avail,
            "unavailable_item_kinds": [
                k for k in raw_enabled_lower if k in EVIDENCE_SOURCES and k not in avail_set
            ],
            "item_kind_labels": {key: meta["label"] for key, meta in EVIDENCE_SOURCES.items()},
            "item_kind_meta": {
                key: evidence_source_meta(key, available=key in avail_set) for key in EVIDENCE_SOURCES
            },
            "role_config": role_config,
            "constraints": {**(default.get("constraints") or {}), **constraints},
            "updated_at": row["updated_at"],
        }

    def list_sources(self) -> list[dict[str, Any]]:
        """配置页的候选来源（含未接入引擎/模板未声明的，按 sort_order 排序）。"""
        available = self._template_available_kinds()
        allowed = set(SUPPORTED_SOURCES) if available is None else available
        return [
            evidence_source_meta(key, available=key in allowed)
            for key in sorted(EVIDENCE_SOURCES, key=lambda k: EVIDENCE_SOURCES[k]["sort_order"])
        ]

    def list_configs(self) -> list[dict[str, Any]]:
        self._ensure_tables()
        template_kinds = self._template_available_kinds()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rule_category_configs WHERE category IN ('suspected', 'differential')"
            ).fetchall()
        by_cat = {
            str(r["category"]): self._hydrate(r, template_kinds=template_kinds)
            for r in rows
        }
        return [by_cat[c] for c in BUILTIN_CATEGORIES if c in by_cat]

    def get_config(self, category: str) -> dict[str, Any]:
        cat = str(category or "").strip().lower()
        if not cat:
            raise ValueError("规则分类不能为空")
        self._ensure_tables()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM rule_category_configs WHERE category = ?",
                (cat,),
            ).fetchone()
        if row is not None:
            return self._hydrate(row, template_kinds=self._template_available_kinds())
        if cat in DEFAULT_CATEGORY_CONFIGS:
            base = copy.deepcopy(DEFAULT_CATEGORY_CONFIGS[cat])
            base["available_item_kinds"] = list(SUPPORTED_SOURCES)
            base["unavailable_item_kinds"] = []
            base["item_kind_labels"] = {key: meta["label"] for key, meta in EVIDENCE_SOURCES.items()}
            base["item_kind_meta"] = {key: evidence_source_meta(key) for key in EVIDENCE_SOURCES}
            return base
        raise ValueError(f"不支持的规则分类: {category}")

    def update_config(self, category: str, payload: dict[str, Any]) -> dict[str, Any]:
        """页面唯一可改的配置：启用哪些证据来源。"""
        current = self.get_config(category)
        cat = current["category"]
        allowed_kinds = set(current.get("available_item_kinds") or []) or set(SUPPORTED_SOURCES)

        raw_kinds = payload.get("enabled_item_kinds")
        if raw_kinds is None:
            return current
        if not isinstance(raw_kinds, list):
            raise ValueError("enabled_item_kinds 必须是数组")
        seen: list[str] = []
        for item in raw_kinds:
            k = str(item or "").strip().lower()
            if k not in allowed_kinds:
                raise ValueError(f"分类 {cat} 不支持的依据类型: {k}")
            if k not in seen:
                seen.append(k)
        if not seen:
            raise ValueError("每个规则分类至少需要启用一种证据来源")
        if cat == "suspected" and not any(k in ("lab", "exam") for k in seen):
            raise ValueError("疑似疾病规则至少需要启用「检验依据」或「检查依据」之一")

        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE rule_category_configs "
                "SET enabled_item_kinds_json = ?, updated_at = ? WHERE category = ?",
                (json.dumps(seen, ensure_ascii=False), now, cat),
            )
        return self.get_config(cat)

    def reset_config(self, category: str) -> dict[str, Any]:
        """恢复该分类「启用的证据来源」为系统默认。"""
        current = self.get_config(category)
        cat = current["category"]
        cfg = DEFAULT_CATEGORY_CONFIGS[cat]
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE rule_category_configs "
                "SET display_name = ?, description = ?, enabled_item_kinds_json = ?, "
                "role_config_json = ?, constraints_json = ?, updated_at = ? "
                "WHERE category = ?",
                (
                    cfg["display_name"],
                    cfg["description"],
                    json.dumps(cfg["enabled_item_kinds"], ensure_ascii=False),
                    json.dumps(cfg["role_config"], ensure_ascii=False),
                    json.dumps(cfg["constraints"], ensure_ascii=False),
                    now,
                    cat,
                ),
            )
        return self.get_config(cat)

    # ── 统计（供页面展示「图谱 N → 已入图 N → 可用 N → 已用于规则 N」）───────

    def _edge_counts(self, relation_types: set[str]) -> dict[str, dict[str, int]]:
        """每条疾病关系的边数（总数 / 已入图）。"""
        if not relation_types:
            return {}
        with self.db.connect() as conn:
            has = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
            ).fetchone()
            if not has:
                return {}
            rows = conn.execute(
                "SELECT relation_type, status, COUNT(*) AS c FROM kg_relationships "
                f"WHERE relation_type IN ({','.join('?' * len(relation_types))}) "
                "GROUP BY relation_type, status",
                sorted(relation_types),
            ).fetchall()
        counts: dict[str, dict[str, int]] = {}
        for r in rows:
            bucket = counts.setdefault(str(r["relation_type"]), {"total": 0, "active": 0})
            bucket["total"] += int(r["c"] or 0)
            if str(r["status"] or "") == "active":
                bucket["active"] += int(r["c"] or 0)
        return counts

    def _leaf_usage(self, rule_category: str | None = None) -> dict[str, int]:
        """每种叶子类型当前被多少条非拒绝规则引用（支持按分类隔离统计）。"""
        with self.db.connect() as conn:
            has = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_rules'"
            ).fetchone()
            if not has:
                return {}
            if rule_category:
                rows = conn.execute(
                    "SELECT condition_json FROM generated_rules "
                    "WHERE status != 'rejected' "
                    "AND COALESCE(NULLIF(rule_category, ''), 'suspected') = ?",
                    (str(rule_category).strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT condition_json FROM generated_rules WHERE status != 'rejected'"
                ).fetchall()
        usage: dict[str, int] = {}
        for r in rows:
            cond = _json_loads(r["condition_json"], {})
            for leaf in (cond or {}).get("leaves") or []:
                kind = str(leaf.get("item_kind") or "").lower()
                usage[kind] = usage.get(kind, 0) + 1
        return usage

    def source_stats(
        self,
        eligible: dict[str, int] | None = None,
        *,
        rule_category: str | None = None,
    ) -> dict[str, dict[str, int]]:
        """每个来源的实时统计。eligible 由起草服务按固定入选规则现算后传入（可不传）。"""
        edges = self._edge_counts(set(_SUPPORTED_RELATIONS))
        usage = self._leaf_usage(rule_category=rule_category)
        return {
            key: {
                "edges_total": edges.get(meta["relation_type"], {"total": 0, "active": 0})["total"],
                "edges_active": edges.get(meta["relation_type"], {"total": 0, "active": 0})["active"],
                "eligible": int((eligible or {}).get(key, 0)),
                "used_in_rules": usage.get(meta["leaf_kind"], 0) if meta["leaf_kind"] else 0,
            }
            for key, meta in EVIDENCE_SOURCES.items()
        }
