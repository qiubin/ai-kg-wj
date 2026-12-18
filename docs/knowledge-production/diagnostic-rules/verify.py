"""Offline acceptance examples. No patient input, inference service, writes or publication."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

SPEC = json.loads(Path(__file__).with_name("hcm.json").read_text(encoding="utf-8"))
RULES = {r["id"]: r for r in SPEC["drafts"]}


def check_source(db):
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        for key, (chunk, page, start, stop, digest) in SPEC["evidence"].items():
            rows = conn.execute(
                "SELECT content FROM extraction_chunks WHERE doc_id=? AND page_no=? AND chunk_index=?",
                (SPEC["source"]["document"], page, chunk),
            ).fetchall()
            if len(rows) != 1:
                raise ValueError(f"{key}: missing or ambiguous source")
            text = "".join(rows[0][0].split())
            if not 0 <= start < stop <= len(text) or hashlib.sha256(text.encode()).hexdigest()[:16] != digest:
                raise ValueError(f"{key}: source changed, needs human review")
            print(key, page, chunk, text[start:stop])


def combine(values, decisive):
    if decisive in values:
        return decisive
    if not values or None in values:
        return None
    return not decisive


def evaluate(expr, facts):
    if isinstance(expr, str):
        value = facts.get(expr)
        return value if type(value) is bool else None
    if set(expr) == {"exists", "where"}:
        rows = facts.get(expr["exists"]) or []
        return combine([evaluate(expr["where"], row) for row in rows], True)
    if len(expr) != 1 or not set(expr) <= {"all", "any"}:
        raise ValueError("Unsupported expression")
    op, children = next(iter(expr.items()))
    return combine([evaluate(child, facts) for child in children], op == "any")


def trial(rule, case):
    """One synthetic patient and evaluation episode. Each ECG row is one recording and lead."""
    if case.get("population") is None:
        return "UNKNOWN"
    if case["population"] != SPEC["population"]:
        return "OUT"
    gate = case.get(rule["policy_gate"])
    if gate is not True:
        return "OUT" if gate is False else "UNKNOWN"
    result = evaluate(rule["when"], case)
    return {True: "MATCH", False: "NO_MATCH", None: "UNKNOWN"}[result]


def verify():
    if SPEC["mode"] != "review_only" or len(RULES) != len(SPEC["drafts"]):
        raise ValueError("Only unique review examples are accepted")
    used = set()
    for item in SPEC["drafts"] + SPEC["review_queue"]:
        used.update(item["source"] + item.get("caveats", []))
    if used != set(SPEC["evidence"]):
        raise ValueError("Broken citation or unclassified evidence")
    if RULES["D02"]["effect"] != "consider_group" or len(RULES["D02"]["target"]) != 2:
        raise ValueError("Ambiguous differential must stay grouped")
    base = dict(population="adult", cardiomyopathy_assessment=True, hcm_differential_open=True)
    tests = [
        ("S01", "MATCH", dict(hcm_family_history=True)),
        ("S01", "MATCH", dict(ejection_systolic_murmur=True)),
        ("S01", "MATCH", dict(unexplained_relevant_symptom=True)),
        ("S01", "MATCH", dict(abnormal_ecg=True)),
        ("S01", "OUT", dict(abnormal_ecg=True, cardiomyopathy_assessment=False)),
        ("S01", "OUT", dict(population="child", hcm_family_history=True)),
        ("S01", "UNKNOWN", dict(population=None, hcm_family_history=True)),
        ("S01", "UNKNOWN", dict(chest_pain=True, echo_order=True, troponin_high=True)),
        ("S01", "NO_MATCH", dict(hcm_family_history=False, ejection_systolic_murmur=False,
                                 unexplained_relevant_symptom=False, abnormal_ecg=False)),
        ("S02", "MATCH", dict(ecg_leads=[dict(q_wave=True, upright_t=True)])),
        ("S02", "MATCH", dict(ecg_leads=[dict(anterolateral=True, giant_inverted_t=True)])),
        ("S02", "UNKNOWN", dict(ecg_leads=[dict(q_wave=True), dict(upright_t=True)])),
        ("S02", "UNKNOWN", dict(ecg_leads=[dict(giant_inverted_t=True)])),
        ("S02", "UNKNOWN", dict(deep_t_inversion=True)),
        ("S02", "NO_MATCH", dict(ecg_leads=[dict(q_wave=False, anterolateral=False)])),
        ("D01", "MATCH", dict(lv_wall_thickening=True, limb_lead_low_voltage=True)),
        ("D01", "UNKNOWN", dict(lv_wall_thickening=True, generic_low_voltage=True)),
        ("D01", "UNKNOWN", dict(limb_lead_low_voltage=True)),
        ("D01", "UNKNOWN", dict(lv_wall_thickening=True, limb_lead_low_voltage="conflicting")),
        ("D01", "NO_MATCH", dict(lv_wall_thickening=True, limb_lead_low_voltage=False)),
        ("D01", "OUT", dict(lv_wall_thickening=True, limb_lead_low_voltage=True, hcm_differential_open=False)),
        ("D02", "MATCH", dict(short_pr=True)),
        ("D02", "MATCH", dict(ventricular_preexcitation_wave=True)),
        ("D02", "MATCH", dict(short_pr=True, ventricular_preexcitation_wave=True)),
        ("D02", "UNKNOWN", dict(short_pr=False)),
        ("D02", "NO_MATCH", dict(short_pr=False, ventricular_preexcitation_wave=False)),
    ]
    for rid, expected, changes in tests:
        actual = trial(RULES[rid], {**base, **changes})
        if actual != expected:
            raise ValueError(f"{rid} {changes}: expected {expected} got {actual}")
    print(f"{len(tests)} cases passed / {len(RULES)} review drafts / no clinical release")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, help="Optional read-only source integrity check")
    args = parser.parse_args()
    if args.db:
        check_source(args.db)
    verify()
