"""AI multi-document attribute conflict arbitration & auto-confirmation.

When multiple guidelines extract different scalar values for the same canonical
KG node property (most commonly `diagnosticCriteria`), naive "newest year wins"
rules fail whenever a newer document is a narrow topic consensus (e.g., 2024
thrombolysis guideline with only a single ECG sentence) or contains a noisy /
incomplete extraction compared to a slightly older comprehensive guideline.

This module uses the configured LLM to evaluate all candidate values by:
1. Clinical reasonableness & extraction accuracy (highest priority);
2. Completeness & authoritative guideline scope (comprehensive vs narrow);
3. Guideline recency & retirement of obsolete criteria;
4. Strict grounding in the provided candidates (no fabricated thresholds).

Outcomes per conflicted property:
- `select`     : adopt one accurate & complete candidate verbatim and clear conflict.
- `merge`      : synthesize non-conflicting complementary details from valid
                 candidates (dropping obsolete/noisy ones) and clear conflict.
- `unresolved` : retain conflict for human review when valid authoritative
                 sources genuinely contradict or all candidates are unreliable,
                 storing the AI rationale alongside the conflict for review UI.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.clients.llm_client import LLMClient
from app.db.database import Database, utc_now
from app.services.ai_review_service import _COMMON_PROP_LABELS
from app.services.knowledge_center.graph_consolidation import (
    _has_conflict_resolutions_col,
    _is_published,
    conflict_signature,
    ensure_source_tables_exist,
)
from app.services.prompt_service import (
    DEFAULT_GRAPH_CONFLICT_RESOLVE_SYSTEM,
    PromptService,
)

logger = logging.getLogger("zoe-cdss")


class _ConflictPropertyDecision(BaseModel):
    prop_key: str
    decision: Literal["select", "merge", "unresolved"] = "unresolved"
    selected_doc_id: str = ""
    adopted_doc_ids: list[str] = Field(default_factory=list)
    recommended_doc_id: str = ""
    final_value: str = ""
    reason: str = ""


class _ModelConflictResolution(BaseModel):
    resolutions: list[_ConflictPropertyDecision] = Field(default_factory=list)


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if parsed is not None else default
    except (TypeError, ValueError):
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load_field_labels(conn: Any, node_label: str) -> dict[str, str]:
    labels: dict[str, str] = dict(_COMMON_PROP_LABELS)
    try:
        has_tpl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_templates'"
        ).fetchone()
        if not has_tpl:
            return labels
        want = str(node_label or "").strip().lower()
        rows = conn.execute(
            "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph' ORDER BY id"
        ).fetchall()
        for row in rows:
            payload = _json_loads(row["payload_json"], {}) or {}
            classes = payload.get("node_classes") or payload.get("nodeClasses") or []
            if not isinstance(classes, list):
                continue
            for nc in classes:
                if not isinstance(nc, dict):
                    continue
                code = str(nc.get("classCode") or nc.get("class_code") or nc.get("code") or "").strip().lower()
                if want and code and code != want:
                    continue
                for prop in nc.get("properties") or []:
                    if not isinstance(prop, dict):
                        continue
                    pkey = str(prop.get("code") or prop.get("id") or prop.get("key") or "").strip()
                    pname = str(prop.get("name") or prop.get("label") or "").strip()
                    if pkey and pname:
                        labels[pkey] = pname
    except Exception:
        pass
    return labels


def _load_node_conflict_context(
    conn: Any,
    node_id: str,
    *,
    force: bool = False,
    allow_locked: bool = False,
) -> dict[str, Any] | None:
    """Gather conflicted properties & source provenance for a single node."""
    row = conn.execute(
        "SELECT * FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending') "
        "AND COALESCE(merged_into, '') = ''",
        (node_id,),
    ).fetchone()
    if row is None:
        return None
    node = dict(row)
    locked = (
        str(node.get("reviewed_by") or "").strip().lower() == "human"
        or _is_published(conn, "kg_node", node_id)
    )
    if locked and not allow_locked:
        return None

    conflicts = _json_loads(node.get("conflicts_json"), {})
    if not isinstance(conflicts, dict) or not conflicts:
        return None

    has_res_col = _has_conflict_resolutions_col(conn)
    existing_resolutions = (
        _json_loads(node.get("conflict_resolutions_json"), {}) if has_res_col else {}
    )
    if not isinstance(existing_resolutions, dict):
        existing_resolutions = {}

    # Load per-doc source snapshots so LLM can inspect original quotes & sections.
    source_by_doc: dict[str, dict[str, Any]] = {}
    if ensure_source_tables_exist(conn):
        for sr in conn.execute(
            "SELECT doc_id, evidence_json, source_section, quality_score, doc_year "
            "FROM kg_node_sources WHERE node_id = ? AND status IN ('active', 'pending')",
            (node_id,),
        ).fetchall():
            source_by_doc[str(sr["doc_id"] or "").strip()] = dict(sr)

    field_labels = _load_field_labels(conn, str(node.get("label") or ""))
    target_props: dict[str, dict[str, Any]] = {}

    for prop_key, raw_opts in conflicts.items():
        if not isinstance(raw_opts, list) or len(raw_opts) < 2:
            continue
        clean_opts = [
            opt for opt in raw_opts
            if isinstance(opt, dict) and str(opt.get("value") or "").strip()
        ]
        if len(clean_opts) < 2:
            continue
        sig = conflict_signature(clean_opts)
        prev_res = existing_resolutions.get(prop_key)
        if (
            not force
            and isinstance(prev_res, dict)
            and str(prev_res.get("signature") or "") == sig
            and str(prev_res.get("decision") or "").strip().lower() in ("select", "merge", "human", "unresolved")
        ):
            continue

        enriched_candidates: list[dict[str, Any]] = []
        for opt in clean_opts:
            did = str(opt.get("doc_id") or "").strip()
            snap = source_by_doc.get(did) or {}
            ev = _json_loads(snap.get("evidence_json"), {})
            quote = ""
            section = str(snap.get("source_section") or "").strip()
            if isinstance(ev, dict):
                prop_spans = ev.get("properties")
                if isinstance(prop_spans, dict) and isinstance(prop_spans.get(prop_key), dict):
                    span = prop_spans[prop_key]
                    quote = str(span.get("quote") or "").strip()[:240]
                    section = str(span.get("section_title") or section or "").strip()[:100]
                if not quote and isinstance(ev.get("mention"), dict):
                    quote = str(ev["mention"].get("quote") or "").strip()[:200]
            enriched_candidates.append({
                "doc_id": did,
                "doc_title": str(opt.get("doc_title") or did).strip(),
                "doc_year": int(opt.get("doc_year") or snap.get("doc_year") or 0),
                "value": str(opt.get("value") or "").strip(),
                "evidence_quote": quote,
                "source_section": section,
                "quality_score": round(float(snap.get("quality_score") or 0.0), 2),
            })

        target_props[prop_key] = {
            "prop_key": prop_key,
            "prop_label": field_labels.get(prop_key, prop_key),
            "signature": sig,
            "candidates": enriched_candidates,
            "raw_options": clean_opts,
        }

    if not target_props:
        return None

    return {
        "node_id": node_id,
        "name": str(node.get("name") or "").strip(),
        "label": str(node.get("label") or "").strip(),
        "dict_term_code": str(node.get("dict_term_code") or node.get("code") or "").strip(),
        "properties": target_props,
    }


def _validate_and_normalize_decisions(
    ctx: dict[str, Any],
    parsed: _ModelConflictResolution,
    now: str,
) -> dict[str, dict[str, Any]]:
    """Sanitize LLM output strictly against input candidates (anti-hallucination)."""
    target_props: dict[str, dict[str, Any]] = ctx["properties"]
    out: dict[str, dict[str, Any]] = {}

    for item in parsed.resolutions:
        pkey = str(item.prop_key or "").strip()
        if not pkey or pkey not in target_props or pkey in out:
            continue
        prop_ctx = target_props[pkey]
        candidates: list[dict[str, Any]] = prop_ctx["candidates"]
        raw_options: list[dict[str, Any]] = prop_ctx["raw_options"]
        by_doc_id = {
            str(c.get("doc_id") or "").strip(): c
            for c in candidates
            if str(c.get("doc_id") or "").strip()
        }
        sig = prop_ctx["signature"]
        reason = str(item.reason or "").strip()[:400]
        decision = item.decision

        if decision == "select":
            sel_id = str(item.selected_doc_id or "").strip()
            if sel_id not in by_doc_id:
                sel_id = next(
                    (str(d).strip() for d in item.adopted_doc_ids if str(d).strip() in by_doc_id),
                    "",
                )
            if sel_id not in by_doc_id:
                out[pkey] = {
                    "signature": sig,
                    "decision": "unresolved",
                    "resolved_by": "ai",
                    "value": "",
                    "primary_doc_id": "",
                    "adopted_doc_ids": [],
                    "recommended_doc_id": "",
                    "reason": reason or "模型返回的文档标识不在候选范围内，已保留供人工确认。",
                    "candidates": raw_options,
                    "resolved_at": now,
                }
                continue
            chosen = by_doc_id[sel_id]
            out[pkey] = {
                "signature": sig,
                "decision": "select",
                "resolved_by": "ai",
                "value": chosen["value"],
                "primary_doc_id": sel_id,
                "adopted_doc_ids": [sel_id],
                "recommended_doc_id": sel_id,
                "reason": reason or f"综合内容合理性与完整性，采纳「{chosen['doc_title']}」的表述。",
                "candidates": raw_options,
                "resolved_at": now,
            }
        elif decision == "merge":
            final_val = str(item.final_value or "").strip()
            adopted = list(
                dict.fromkeys(
                    str(d).strip() for d in item.adopted_doc_ids if str(d).strip() in by_doc_id
                )
            )
            sel_id = str(item.selected_doc_id or "").strip()
            if not adopted and sel_id in by_doc_id:
                adopted = [sel_id]
            if not adopted and candidates:
                first_id = str(candidates[0].get("doc_id") or "").strip()
                if first_id:
                    adopted = [first_id]
            if not final_val:
                if len(adopted) == 1 and adopted[0] in by_doc_id:
                    chosen = by_doc_id[adopted[0]]
                    out[pkey] = {
                        "signature": sig,
                        "decision": "select",
                        "resolved_by": "ai",
                        "value": chosen["value"],
                        "primary_doc_id": adopted[0],
                        "adopted_doc_ids": adopted,
                        "recommended_doc_id": adopted[0],
                        "reason": reason or f"采纳「{chosen['doc_title']}」的表述。",
                        "candidates": raw_options,
                        "resolved_at": now,
                    }
                else:
                    out[pkey] = {
                        "signature": sig,
                        "decision": "unresolved",
                        "resolved_by": "ai",
                        "value": "",
                        "primary_doc_id": "",
                        "adopted_doc_ids": [],
                        "recommended_doc_id": adopted[0] if adopted else "",
                        "reason": reason or "模型未给出完整融合文本，已保留供人工确认。",
                        "candidates": raw_options,
                        "resolved_at": now,
                    }
                continue
            out[pkey] = {
                "signature": sig,
                "decision": "merge",
                "resolved_by": "ai",
                "value": final_val,
                "primary_doc_id": adopted[0] if adopted else "",
                "adopted_doc_ids": adopted,
                "recommended_doc_id": adopted[0] if adopted else "",
                "reason": reason or "综合多篇合理指南互补融合并淘汰不合理或过时表述。",
                "candidates": raw_options,
                "resolved_at": now,
            }
        else:
            rec_id = str(item.recommended_doc_id or item.selected_doc_id or "").strip()
            if rec_id not in by_doc_id:
                rec_id = ""
            out[pkey] = {
                "signature": sig,
                "decision": "unresolved",
                "resolved_by": "ai",
                "value": "",
                "primary_doc_id": "",
                "adopted_doc_ids": [],
                "recommended_doc_id": rec_id,
                "reason": reason or "多篇文档存在实质性医学分歧或均缺乏充分合理性，建议人工核对确认。",
                "candidates": raw_options,
                "resolved_at": now,
            }
    return out


def _apply_node_decisions(
    conn: Any,
    node_id: str,
    decisions: dict[str, dict[str, Any]],
    *,
    allow_locked: bool = False,
    now: str,
) -> dict[str, int]:
    """Apply validated decisions to kg_nodes with optimistic signature check."""
    stats = {"selected": 0, "merged": 0, "unresolved": 0, "skipped_stale": 0}
    if not decisions:
        return stats

    row = conn.execute(
        "SELECT * FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending') "
        "AND COALESCE(merged_into, '') = ''",
        (node_id,),
    ).fetchone()
    if row is None:
        return stats
    node = dict(row)
    locked = (
        str(node.get("reviewed_by") or "").strip().lower() == "human"
        or _is_published(conn, "kg_node", node_id)
    )
    if locked and not allow_locked:
        return stats

    live_conflicts = _json_loads(node.get("conflicts_json"), {})
    if not isinstance(live_conflicts, dict):
        live_conflicts = {}
    props = _json_loads(node.get("properties_json"), {})
    if not isinstance(props, dict):
        props = {}
    evidence_doc = _json_loads(node.get("evidence_json"), {})
    if not isinstance(evidence_doc, dict):
        evidence_doc = {}
    prop_spans = evidence_doc.get("properties")
    if not isinstance(prop_spans, dict):
        prop_spans = {}
    quality_flags = _json_loads(node.get("quality_flags"), [])
    if not isinstance(quality_flags, list):
        quality_flags = []

    has_res_col = _has_conflict_resolutions_col(conn)
    resolutions = (
        _json_loads(node.get("conflict_resolutions_json"), {}) if has_res_col else {}
    )
    if not isinstance(resolutions, dict):
        resolutions = {}

    has_sources = ensure_source_tables_exist(conn)
    changed = False

    for prop_key, dec in decisions.items():
        live_opts = live_conflicts.get(prop_key)
        if not isinstance(live_opts, list) or len(live_opts) < 2:
            stats["skipped_stale"] += 1
            continue
        live_sig = conflict_signature(live_opts)
        if live_sig != dec.get("signature"):
            # Concurrent document extraction modified this property's candidates; skip safely.
            stats["skipped_stale"] += 1
            continue

        decision = str(dec.get("decision") or "unresolved")
        resolutions[prop_key] = dec
        changed = True

        if decision in ("select", "merge"):
            final_val = str(dec.get("value") or "").strip()
            if final_val:
                props[prop_key] = final_val
            live_conflicts.pop(prop_key, None)
            primary_doc = str(dec.get("primary_doc_id") or "").strip()
            if primary_doc and has_sources:
                src_row = conn.execute(
                    "SELECT evidence_json FROM kg_node_sources WHERE node_id = ? AND doc_id = ? LIMIT 1",
                    (node_id, primary_doc),
                ).fetchone()
                if src_row:
                    src_ev = _json_loads(src_row["evidence_json"], {})
                    src_spans = src_ev.get("properties") if isinstance(src_ev, dict) else None
                    if isinstance(src_spans, dict) and isinstance(src_spans.get(prop_key), dict):
                        adopted_span = dict(src_spans[prop_key])
                        adopted_span.setdefault("doc_id", primary_doc)
                        prop_spans[prop_key] = adopted_span
            if decision == "select":
                stats["selected"] += 1
            else:
                stats["merged"] += 1
        else:
            stats["unresolved"] += 1

    if not changed:
        return stats

    if prop_spans:
        evidence_doc["properties"] = prop_spans
    has_remaining_conflicts = any(
        isinstance(opts, list) and len(opts) >= 2 for opts in live_conflicts.values()
    )
    if has_remaining_conflicts and "multi_doc_conflict" not in quality_flags:
        quality_flags = [*quality_flags, "multi_doc_conflict"]
    elif not has_remaining_conflicts and "multi_doc_conflict" in quality_flags:
        quality_flags = [f for f in quality_flags if f != "multi_doc_conflict"]

    if has_res_col:
        conn.execute(
            "UPDATE kg_nodes SET properties_json = ?, evidence_json = ?, quality_flags = ?, "
            "conflicts_json = ?, conflict_resolutions_json = ?, updated_at = ? WHERE id = ?",
            (
                _json_dumps(props),
                _json_dumps(evidence_doc) if evidence_doc else "",
                _json_dumps(quality_flags),
                _json_dumps(live_conflicts),
                _json_dumps(resolutions),
                now,
                node_id,
            ),
        )
    else:
        conn.execute(
            "UPDATE kg_nodes SET properties_json = ?, evidence_json = ?, quality_flags = ?, "
            "conflicts_json = ?, updated_at = ? WHERE id = ?",
            (
                _json_dumps(props),
                _json_dumps(evidence_doc) if evidence_doc else "",
                _json_dumps(quality_flags),
                _json_dumps(live_conflicts),
                now,
                node_id,
            ),
        )
    return stats


async def resolve_node_conflicts_with_llm(
    db: Database,
    llm: LLMClient,
    prompt_service: PromptService | None = None,
    *,
    node_ids: list[str] | None = None,
    force: bool = False,
    allow_locked: bool = False,
    max_concurrency: int = 3,
    llm_gate: Any = None,
) -> dict[str, Any]:
    """Arbitrate and auto-confirm multi-doc property conflicts across KG nodes.

    Safe by design:
    - Zero LLM calls if no candidate nodes have unresolved conflicts.
    - Degrades gracefully without failing extraction if LLM is unconfigured or errors.
    - Never overwrites human-reviewed / published nodes unless `allow_locked=True`
      (used only when a user explicitly invokes AI resolution on specific node(s)).
    """
    summary: dict[str, Any] = {
        "processed_nodes": 0,
        "resolved_properties": 0,
        "selected_properties": 0,
        "merged_properties": 0,
        "unresolved_properties": 0,
        "failed_nodes": 0,
        "details": [],
    }

    with db.connect() as conn:
        if node_ids is not None:
            clean_ids = list(dict.fromkeys(str(nid).strip() for nid in node_ids if str(nid or "").strip()))
            if not clean_ids:
                return summary
            ph = ",".join("?" * len(clean_ids))
            rows = conn.execute(
                f"SELECT id FROM kg_nodes WHERE id IN ({ph}) "
                "AND status IN ('active', 'pending') AND COALESCE(merged_into, '') = '' "
                "AND COALESCE(conflicts_json, '') NOT IN ('', '{}')",
                tuple(clean_ids),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id FROM kg_nodes WHERE status IN ('active', 'pending') "
                "AND COALESCE(merged_into, '') = '' "
                "AND COALESCE(conflicts_json, '') NOT IN ('', '{}')"
            ).fetchall()
        candidate_ids = [str(r["id"]) for r in rows]
        contexts: list[dict[str, Any]] = []
        for nid in candidate_ids:
            ctx = _load_node_conflict_context(
                conn, nid, force=force, allow_locked=allow_locked,
            )
            if ctx is not None:
                contexts.append(ctx)

    if not contexts:
        return summary

    try:
        llm.api_url()
        model = llm.model_for()
    except Exception as exc:
        logger.info("graph conflict auto-resolve skipped (LLM unavailable): %s", exc)
        summary["skipped_reason"] = str(exc)
        return summary

    system_prompt = (
        (prompt_service.get_config("graph_conflict_resolve_system") if prompt_service else None)
        or DEFAULT_GRAPH_CONFLICT_RESOLVE_SYSTEM
    )

    sem = asyncio.Semaphore(max(1, int(max_concurrency)))

    async def _resolve_one(ctx: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "entity": {
                "name": ctx["name"],
                "label": ctx["label"],
                "dict_term_code": ctx["dict_term_code"],
            },
            "conflicts": [
                {
                    "prop_key": p["prop_key"],
                    "prop_label": p["prop_label"],
                    "candidates": p["candidates"],
                }
                for p in ctx["properties"].values()
            ],
        }
        user_msg = _json_dumps(payload)
        async with sem:
            if llm_gate is not None:
                async with llm_gate:
                    raw = await llm._chat(
                        user_msg,
                        system=system_prompt,
                        model=model,
                        temperature=0.1,
                        max_tokens=2048,
                        json_mode=True,
                    )
            else:
                raw = await llm._chat(
                    user_msg,
                    system=system_prompt,
                    model=model,
                    temperature=0.1,
                    max_tokens=2048,
                    json_mode=True,
                )
        parsed = _ModelConflictResolution.model_validate_json(llm._extract_json(raw))
        now = utc_now()
        decisions = _validate_and_normalize_decisions(ctx, parsed, now)
        with db.connect() as conn:
            applied = _apply_node_decisions(
                conn, ctx["node_id"], decisions, allow_locked=allow_locked, now=now,
            )
        return {
            "node_id": ctx["node_id"],
            "name": ctx["name"],
            "applied": applied,
            "decisions": {
                k: {
                    "decision": v["decision"],
                    "reason": v.get("reason") or "",
                    "adopted_doc_ids": v.get("adopted_doc_ids") or [],
                }
                for k, v in decisions.items()
            },
        }

    results = await asyncio.gather(
        *(_resolve_one(ctx) for ctx in contexts),
        return_exceptions=True,
    )
    for ctx, res in zip(contexts, results):
        if isinstance(res, BaseException):
            logger.warning(
                "graph conflict auto-resolve failed for node=%s (%s): %s",
                ctx["node_id"], ctx["name"], res,
            )
            summary["failed_nodes"] += 1
            continue
        applied = res["applied"]
        summary["processed_nodes"] += 1
        summary["selected_properties"] += applied["selected"]
        summary["merged_properties"] += applied["merged"]
        summary["resolved_properties"] += applied["selected"] + applied["merged"]
        summary["unresolved_properties"] += applied["unresolved"]
        summary["details"].append({
            "node_id": res["node_id"],
            "name": res["name"],
            "selected": applied["selected"],
            "merged": applied["merged"],
            "unresolved": applied["unresolved"],
            "decisions": res["decisions"],
        })

    if summary["processed_nodes"]:
        logger.info(
            "graph conflict auto-resolve: nodes=%d resolved=%d (select=%d merge=%d) unresolved=%d failed=%d",
            summary["processed_nodes"],
            summary["resolved_properties"],
            summary["selected_properties"],
            summary["merged_properties"],
            summary["unresolved_properties"],
            summary["failed_nodes"],
        )
    return summary
