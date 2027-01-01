"""Exercise real nested Drools graphs without saving anything to the demo store."""

import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))
from app.api.knowledge.clinical_lab import Draft, compile_canvas, engine
from app.services.hcm_golden_rules import CLINICAL_PRESET_CASES

templates = json.loads(
    (root / "backend/app/services/condition_templates.json").read_text()
)
assert len(templates) == 15


def test(key, inputs, tree):
    draft = Draft(
        pack="HCM",
        code=key[4:],
        origin=key,
        target="review",
        direction="allow",
        source=key,
        action=key,
        tree=tree,
    )
    return compile_canvas(draft, inputs)


patients = [c["inputs"] for c in CLINICAL_PRESET_CASES]
patients.extend(
    [
        {},
        dict(
            age_years=42,
            confirmed_hcm=True,
            resting_lvotg_mmhg=105,
            hypotension_or_resting_severe_dyspnea=True,
            active_verapamil_order=True,
        ),
    ]
)
import random
from app.services.hcm_golden_rules import CLINICAL_INPUT_FIELDS as fields

client = engine.httpx.Client(trust_env=False, timeout=20)
engine.httpx.post = lambda url, json, **kwargs: client.post(url, json=json)
rng = random.Random(15)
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
    patients.append(patient)
reference = [
    {r["rule_id"]: r["status"] for r in engine.evaluate(x)["results"]} for x in patients
]
from collections import Counter

transitions = Counter()
diffs = []
for key, t in templates.items():
    results = []
    for i, x in enumerate(patients):
        out = test(key, x, t["tree"])
        assert out["drl"] and out["canvas"]
        status = reference[i][key]
        if out["matched"] != (status == "HIT"):
            diffs.append((key, i, status, out["status"]))
        results.append((status, out["status"]))
        transitions[status, out["status"]] += 1
    print(
        key,
        len(results),
        sum(a != b for a, b in results),
        "status differences",
        flush=True,
    )
print("HIT differences", len(diffs), diffs[:10])
print(transitions)
assert not diffs


def yes(field):
    return dict(field=field, operator="==", value=True)


a, b, c, d = (
    "confirmed_hcm",
    "hcm_family_history",
    "scd_family_history",
    "unexplained_syncope",
)
tree = dict(
    gate="and",
    children=[
        yes(a),
        dict(gate="or", children=[yes(b), dict(gate="and", children=[yes(c), yes(d)])]),
    ],
)
import itertools

for values in itertools.product([True, False, None], repeat=4):
    x = dict(zip([a, b, c, d], values))
    result = test("HCM-G01", x, tree)
    assert result["matched"] == bool(x[a] and (x[b] or (x[c] and x[d])))
print("81 combinations passed")
