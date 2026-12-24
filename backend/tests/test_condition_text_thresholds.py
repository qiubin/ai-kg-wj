from app.services.rule_generation_service import format_condition_text


def test_partial_threshold_does_not_claim_all_conditions_are_required():
    leaves = [
        {"lab_name": name, "judgment": {"kind": "direction", "direction": "POS"}}
        for name in ("SAM征", "胸痛", "心悸")
    ]
    condition = {"leaves": leaves, "logic_mode": "k_of_n", "min_hit": 2}
    text = format_condition_text(condition)
    assert "3 项中至少满足 2 项" in text
    assert " 且 " not in text
    assert all(leaf["lab_name"] in text for leaf in leaves)
    assert " 或 " in format_condition_text(condition, {"min_hit": 1})
    assert " 且 " in format_condition_text(condition, {"min_hit": 3})
