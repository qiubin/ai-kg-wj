"""Run against the live engine using synthetic input only."""

import collections
import itertools
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services import clinical_drools as engine
from app.services.hcm_golden_rules import (
    HCM_GOLDEN_RULE_SPECS as specs,
    CLINICAL_INPUT_FIELDS as fields,
    CLINICAL_PRESET_CASES,
    evaluate_hcm_patient_pathway as baseline,
)

rng = random.Random(15)
counts = collections.defaultdict(collections.Counter)
client = engine.httpx.Client(trust_env=False, timeout=20)
engine.httpx.post = lambda url, json, **kwargs: client.post(url, json=json)


def check(patient, only=None):
    expected = baseline(patient, enabled=only)
    actual = engine.evaluate(patient, only)
    assert expected["counts"] == actual["counts"], (
        patient,
        expected["counts"],
        actual["counts"],
    )
    for src, dst in zip(expected["results"], actual["results"], strict=True):
        for key in (
            "rule_id",
            "status",
            "missing_fields",
            "icd_class",
            "inferred_subtype",
            "reaches_srt_gradient_50",
            "peak_lvotg_mmhg",
        ):
            assert src.get(key) == dst.get(key), (
                src["rule_id"],
                key,
                src.get(key),
                dst.get(key),
                patient,
            )
        counts[src["rule_id"]][src["status"]] += 1
    if expected["scd_calculator"]:
        for key in (
            "status",
            "tier",
            "risk_5y_percent",
            "prognostic_index",
            "max_lvotg_used_mmhg",
            "missing_fields",
        ):
            assert expected["scd_calculator"].get(key) == actual["scd_calculator"].get(
                key
            ), (key, patient)


check({})
check({}, [])
for case in CLINICAL_PRESET_CASES:
    check(case["inputs"])
for values in itertools.product((True, False, None), repeat=7):
    check(
        {k: v for k, v in zip(specs[0]["required_inputs"], values) if v is not None},
        ["HCM-G01"],
    )
for i in range(650):
    patient = {}
    for key, meta in fields.items():
        if i % 2 and rng.random() < 0.25:
            continue
        if meta["type"] == "boolean":
            patient[key] = rng.choice([True, False])
        elif meta["type"] == "enum":
            patient[key] = rng.choice(meta["options"])
        else:
            patient[key] = rng.choice(
                {
                    "岁": [15, 16, 17, 18, 42, 70],
                    "mm": [10, 12.9, 13, 14.9, 15, 30, 35, 36],
                    "SD": [1, 2, 2.01],
                    "mmHg": [0, 29, 30, 49, 50, 100, 101],
                    "%": [14, 15, 49, 50, 54, 55, 70],
                    "周": [3, 4, 11, 12],
                }[meta["unit"]]
            )
    if i % 3 != 1:
        patient.update(
            confirmed_hcm=True,
            age_years=42,
            prior_arrest_vf_unstable_sustained_vt=False,
            prior_septal_reduction_therapy=False,
        )
    check(patient)
for rid, counter in counts.items():
    print(rid, dict(counter))
    assert counter["HIT"] and counter["NO_MATCH"] and counter["INSUFFICIENT_DATA"]
for gate in ("and", "or"):
    for age in (17, 18):
        reply = engine.invoke(
            dict(
                items=[
                    dict(field="age_years", operator=">=", value=18),
                    dict(field="confirmed_hcm", operator="==", value=True),
                ],
                facts=dict(age_years=age, confirmed_hcm=True),
                gate=gate,
            ),
            "/canvas",
        )
        assert reply["matched"] == (age >= 18 or gate == "or"), reply
print("OK", sum(map(lambda v: sum(v.values()), counts.values())))
