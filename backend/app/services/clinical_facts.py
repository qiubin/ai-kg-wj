"""Candidate extraction only. Explicit review is required before applying any value."""

import re


FAMILY = r"父亲|母亲|父母|兄弟|姐妹|哥哥|姐姐|弟弟|妹妹|儿子|女儿|子女|一级亲属"
SUBJECT = (
    FAMILY + r"|祖父|祖母|爷爷|奶奶|叔叔|舅舅|配偶|丈夫|妻子|家属|亲属|家族|患者|本人"
)
DEFAULTS = {
    "confirmed_hcm": ["肥厚型心肌病", "HCM"],
    "hcm_family_history": ["肥厚型心肌病", "HCM"],
    "unexplained_syncope": ["晕厥"],
    "clinical_atrial_fibrillation": ["心房颤动", "房颤"],
    "holter_nsvt": ["非持续性室性心动过速", "非持续性室速", "NSVT"],
    "lv_apical_aneurysm": ["左室心尖瘤", "左室心尖部室壁瘤"],
    "secondary_hypertrophy_excluded": ["已排除其他心肌肥厚病因", "已排除其他肥厚病因"],
    "long_standing_hypertension": ["长期高血压", "多年高血压"],
    "active_verapamil_order": ["维拉帕米"],
    "active_propafenone_order": ["普罗帕酮"],
}
NUMBERS = {
    "max_lv_wall_thickness_mm": r"(?:最大室壁厚度|室壁最厚|最大壁厚)\s*[为约:=：]?\s*(\d+(?:\.\d+)?)\s*mm(?!Hg)",
    "lvef_percent": r"(?:LVEF|左室射血分数)\s*[为约:=：]?\s*(\d+(?:\.\d+)?)\s*%",
    **{
        key: name
        + r"(?:左室流出道)?(?:压差|LVOTG)\s*[为约:=：]?\s*(\d+(?:\.\d+)?)\s*mmHg"
        for key, name in [
            ("resting_lvotg_mmhg", "静息"),
            ("exercise_lvotg_mmhg", "运动后"),
            ("valsalva_lvotg_mmhg", "Valsalva"),
            ("provoked_lvotg_mmhg", "激发后"),
        ]
    },
}


def templates():
    return {k: dict(terms=v, section="", version=1) for k, v in DEFAULTS.items()}


def candidate(text, start, end, key, value, subject, section, version, method):
    return dict(
        field=key,
        value=value,
        subject=subject,
        section=section,
        start=start,
        end=end,
        quote=text[start:end],
        version=version,
        method=method,
    )


def extract(text, configs):
    rows = []
    section = "病历"
    subject = "患者"
    for m in re.finditer(r"[^，。！？；;\n]+|[，。！？；;\n]", text):
        clause = m.group()
        if len(clause) > 3000:
            raise ValueError("单句过长，请按章节或句号分段")
        if clause in "，。！？；;\n":
            if clause != "，":
                subject = "未注明" if "家族" in section else "患者"
            continue
        header = re.match(r"\s*([^：:\n]{1,16})[：:]", clause)
        if header:
            section = header[1]
            subject = "未注明" if "家族" in section else "患者"
        actor = re.search(SUBJECT, clause)
        if actor:
            subject = actor[0]
            relative = re.search(FAMILY, clause)
            if relative and actor[0] in ("患者", "本人", "家族"):
                subject = relative[0]
        uncertain = bool(
            re.search(
                "疑似|待排|待查|考虑|可能|不详|不明确|未记录|不能排除|无法排除|未排除|误记|待核实|不除外|拟用|停用",
                clause,
            )
        )
        for key, cfg in configs.items():
            if cfg["section"] and cfg["section"] not in section:
                continue
            if not any(t.lower() in clause.lower() for t in cfg["terms"]):
                continue
            family = key == "hcm_family_history"
            if family:
                if (
                    "一级亲属" not in clause
                    and "家族史" in clause
                    and not re.fullmatch(FAMILY, subject)
                ):
                    value = None
                    rows.append(
                        candidate(
                            text,
                            m.start(),
                            m.end(),
                            key,
                            value,
                            subject,
                            section,
                            cfg["version"],
                            "关系待核实",
                        )
                    )
                    continue
                if not re.fullmatch(FAMILY, subject) and "家族史" not in clause:
                    continue
            elif subject not in ("本人", "患者") or "家族史" in clause:
                continue
            value = not bool(
                re.search("否认|未见|无(?!法)|未患|未确诊|没有|已排除", clause)
            )
            if key == "secondary_hypertrophy_excluded":
                value = (
                    True
                    if clause.strip().endswith(tuple(DEFAULTS[key]))
                    and "未" not in clause
                    else None
                )
            if (
                family
                and value is False
                and "家族史" not in clause
                and "一级亲属" not in clause
            ):
                value = None
            if (
                key == "unexplained_syncope"
                and value
                and not re.search("不明原因|原因不明", clause)
            ):
                value = None
            if (
                key == "confirmed_hcm"
                and value
                and not re.search("确诊|明确诊断", clause)
            ):
                value = None
            if uncertain or (key.startswith("active_") and "医嘱" not in clause):
                value = None
            rows.append(
                candidate(
                    text,
                    m.start(),
                    m.end(),
                    key,
                    value,
                    subject,
                    section,
                    cfg["version"],
                    "词典",
                )
            )
        if subject in ("本人", "患者"):
            for key, pattern in NUMBERS.items():
                for hit in re.finditer(pattern, clause, re.I):
                    rows.append(
                        candidate(
                            text,
                            m.start(),
                            m.end(),
                            key,
                            None if uncertain else float(hit[1]),
                            subject,
                            section,
                            1,
                            "数值与单位",
                        )
                    )
        if len(rows) > 300:
            raise ValueError("候选过多，请按文书分段复核")
    return rows


def group(rows, inputs):
    output = {}
    for row in rows:
        output.setdefault(row["field"], dict(evidence=[]))["evidence"].append(row)
    for key, item in output.items():
        vals = {r["value"] for r in item["evidence"] if r["value"] is not None}
        if (
            inputs.get(key) is not None
            and vals
            and inputs[key] not in vals
            or len(vals) > 1
        ):
            item["state"] = "CONFLICT"
        elif not vals or any(r["value"] is None for r in item["evidence"]):
            item["state"] = "UNKNOWN"
        else:
            item["state"] = "PENDING"
            item["suggestion"] = next(iter(vals))
    return output


def guideline_conditions(quote, allowed):
    """Offline, conservative concept matching for a draft, never an executable release."""
    text = re.sub(r"\s+", "", quote)
    aliases = {
        "clinical_atrial_fibrillation": r"房颤|心房颤动",
        "active_propafenone_order": r"普罗帕酮|心律平",
        "active_verapamil_order": r"维拉帕米",
        "hypotension_or_resting_severe_dyspnea": r"低血压|静息状态严重的呼吸困难",
        "active_vasodilator_or_digoxin_order": r"血管扩张|扩血管|地高辛",
        "confirmed_hcm": r"确诊HCM",
    }
    items = []
    for key in allowed:
        if key in aliases and re.search(aliases[key], text):
            items.append(dict(field=key, operator="==", value=True))
    match = re.search(
        r"静息(?:时)?(?:压差|LVOTG)(≥|>|≤|<)(\d+(?:\.\d+)?)mmHg", text, re.I
    )
    if match and "resting_lvotg_mmhg" in allowed:
        items.append(
            dict(
                field="resting_lvotg_mmhg",
                operator={"≥": ">=", "≤": "<="}.get(match[1], match[1]),
                value=float(match[2]),
            )
        )
    return items
