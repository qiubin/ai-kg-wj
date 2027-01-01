"""Version-locked Drools adapter. No Python fallback on execution failure."""

import hashlib
import os
from pathlib import Path

import httpx
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[3] / "integration"


def artifact_version():
    return "".join(
        hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in ("HCM.drl", "hcm/Decision.java")
    )


def invoke(payload, path="/evaluate"):
    try:
        response = httpx.post(
            os.getenv("CLINICAL_DROOLS_URL", "http://127.0.0.1:5187") + path,
            json=payload,
            timeout=15,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Drools 不可用或编译失败，未生成判定") from exc


def evaluate(patient, enabled=None):
    from app.services.hcm_golden_rules import (
        CLINICAL_INPUT_FIELDS,
        HCM_GOLDEN_RULE_SPECS,
        validate_patient,
    )

    validate_patient(patient)
    specs = {
        s["id"]: s
        for s in HCM_GOLDEN_RULE_SPECS
        if enabled is None or s["id"] in enabled
    }
    ids = list(specs)
    if "HCM-G10" in specs:
        ids.append("SCD")
    version = artifact_version()
    from app.services.hcm_golden_rules import ENGINE_VERSION

    if ENGINE_VERSION != "drools-1." + version:
        raise HTTPException(503, "规则文件已变更，请重启并重新审核")
    rows = {}
    if ids:
        allowed = {k for spec in specs.values() for k in spec["required_inputs"]}
        raw = invoke(
            {
                "facts": {k: v for k, v in patient.items() if k in allowed},
                "enabled": ids,
            }
        )
        rows = {r["rule_id"]: r for r in raw["results"]}
        if (
            raw["version"] != version
            or set(rows) != set(ids)
            or len(rows) != len(raw["results"])
        ):
            raise HTTPException(503, "Drools 版本或返回规则集合不一致")
    counts = dict.fromkeys(
        ("HIT", "NO_MATCH", "INSUFFICIENT_DATA", "NOT_APPLICABLE", "CRITICAL_ALERTS"), 0
    )
    results = []
    for rid, spec in specs.items():
        row = rows[rid]
        counts[row["status"]] += 1
        hit = row["status"] == "HIT"
        if hit and spec["severity"] == "CRITICAL":
            counts["CRITICAL_ALERTS"] += 1
        for key in (
            "title",
            "module",
            "module_label",
            "category",
            "severity",
            "polarity",
            "grade",
        ):
            row[key] = spec[key]
        row["recommended_action"] = spec["action"] if hit else ""
        row["missing_labels"] = [
            CLINICAL_INPUT_FIELDS[k]["label"] for k in row["missing_fields"]
        ]
        row["triggered_factors"] = [
            CLINICAL_INPUT_FIELDS.get(k, {}).get("label", k)
            for k in row["triggered_factors"]
        ]
        results.append(row)
    return dict(
        engine="Drools",
        artifact=version,
        disease_code="I42.200",
        disease_name="肥厚型心肌病",
        counts=counts,
        scd_calculator=rows.get("SCD", {}).get("calculator"),
        results=results,
    )
