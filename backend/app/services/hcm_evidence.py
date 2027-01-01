"""HCM claim-level evidence. Source hits are review leads, never executable evidence."""
import json
import re
import unicodedata


def normalize(value):
    text = unicodedata.normalize("NFKC", value or "").lower()
    return re.sub(r"\s+", "", text).replace("法布里", "法布雷").replace("～", "~").replace("∶", ":")


# Each claim must have its own approved edge. Match the target independently of the quote.
CLAIMS = {
    1: [("家族史入口", "家族史|初筛|心电图异常", "hcm家族史.{0,80}心电图异常"),
        ("症状入口", "初筛|症状|晕厥|心电图异常", "不明原因.{0,35}晕厥.{0,35}心电图异常"),
        ("杂音入口", "初筛|喷射性.*杂音|心电图异常", "收缩期喷射性杂音和心电图异常"),
        ("心电图及后续评估", "初筛|心电图异常", "心电图异常.{0,35}进一步行超声心动图")],
    2: [("成人壁厚", "室壁厚度|室壁增厚", "室壁厚度≥15mm"),
        ("家系分支", "室壁厚度", "13[~–-]14mm.{0,30}家族史|遗传受累家系.{0,25}≥13mm"),
        ("儿童标准", "室壁|儿童|z值", "z值>2(?![0-9.]).{0,12}(除外|排除)"),
        ("基因分支", "室壁厚度", "13[~–-]14mm.{0,40}基因检测阳性|致病基因检测阳性.{0,45}≥13mm"),
        ("排除其他病因", "室壁厚度|室壁增厚", "≥15mm.{0,18}无其他.{0,18}病因")],
    3: [("静息梗阻", "lvotg|梗阻", "静息.{0,10}lvotg.{0,3}≥30mmhg"),
        ("隐匿梗阻", "lvotg|梗阻", "静息.{0,10}lvotg.{0,3}<30mmhg.{0,60}≥30mmhg"),
        ("激发检查", "激发|负荷超声", "lvotg<50mmhg.{0,15}药物治疗效果不佳.{0,25}推荐.{0,10}激发"),
        ("Valsalva激发", "valsalva|激发检查", "推荐所有静息状态lvotg<50mmhg.{0,18}valsalva激发"),
        ("有症状运动负荷", "运动负荷|运动超声", "对于有症状.{0,30}valsalva激发试验后lvotg仍<50mmhg.{0,12}运动负荷"),
        ("重度梗阻界值", "lvotg|梗阻", "lvotg≥50mmhg.{0,15}重度梗阻")],
    4: [("淀粉样变鉴别", "淀粉样", "肢体导联低电压.{0,20}淀粉样变")],
    5: [("法布雷病鉴别", "法布雷", "pr间期缩短.{0,35}法布雷|短pr间期不伴预激")],
    6: [("糖原贮积病", "糖原贮积", "心室预激波.{0,20}糖原贮积"),
        ("Danon表现", "danon", "danon病.{0,90}骨骼肌病")],
    7: [("高血压鉴别", "^高血压$", "长期的?高血压病史.{0,20}对称性")],
    8: [("二级预防", "二级预防|除颤器|icd", "心脏骤停.{0,55}持续性室速.{0,50}植入icd")],
    9: [("主要危险因素", "室壁最大厚度|室壁厚度|危险因素|scd", "左心室壁最大厚度≥30mm|严重的左心室壁肥厚.{0,3}≥30mm"),
        ("风险修饰", "lge|危险因素|scd", "广泛lge的患者,可以考虑植入icd|lge定量≥左心室质量的15%|nsvt.{0,20}广泛lge")],
    10: [("模型适用范围", "risk[-‐]?scd", "hcmrisk[-‐]?scd.{0,45}5年"),
         ("模型系数", "预后指数|risk[-‐]?scd", "0[.]15939858.{0,220}0[.]01799934")],
    11: [("梗阻用药风险", "转换酶抑制剂|转化酶抑制剂|受体拮抗剂|二氢吡啶|地高辛|利尿剂", "梗阻性hcm患者.{0,240}地高辛或大剂量利尿剂可能有害")],
    12: [("维拉帕米风险", "维拉帕米", "lvotg>100mmhg.{0,55}维拉帕米可能有害")],
    13: [("临床房颤抗凝", "抗凝", "合并临床房颤.{0,20}无论cha2ds2-vasc评分.{0,25}建议抗凝")],
    14: [("普罗帕酮风险", "普罗帕酮|心律平", "心律平禁用.{0,24}房扑")],
    15: [("初始期监测", "初始治疗", "初始治疗阶段.{0,20}每4周"),
         ("维持期监测", "维持阶段", "维持阶段.{0,14}每12周"),
         ("启动与暂停", "玛伐凯泰|cmi", "lvef<55%.{0,90}lvef<50%"),
         ("相互作用", "玛伐凯泰|cmi", "cyp2c19.{0,60}cyp3a4")],
}

# Do not silently turn extrapolations into guideline thresholds.
# G04-G07 have been aligned to guideline-attested criteria without unattested 12/13/15 mm cutoffs.
CLAIMS[9].append(("ICD主要因素与等级", "icd|除颤器|scd", "植入icd是合理的.{0,18}≤50岁的一级亲属.{0,100}心律失常所致.{0,95}lvef<50%.{0,5}iia"))
CLAIMS[9].append(("ICD修饰因素与等级", "icd|除颤器|scd|lge", "广泛lge的患者.{0,10}考虑植入icd.{0,14}iib"))
CLAIMS[11].append(("梗阻时硝酸酯限制", "硝酸|扩血管", "利尿剂.{0,4}硝酸甘油.{0,20}加重左心室流出道梗阻|梗阻.{0,60}(避免|禁用|有害).{0,25}硝酸"))
CLAIMS[11].append(("用药限制的射血分数条件", "血管紧张素|扩血管|地高辛|利尿剂|acei", "lvef<50%.{0,35}可以合并使用.{0,25}acei|lvef≥50%.{0,100}(地高辛|扩血管|利尿剂)"))


def audit(number, edges, sources):
    claims = []
    selected = {}
    for name, target, pattern in CLAIMS[number]:
        candidates = []
        for row in edges:
            if not re.search(target, normalize(row["end_node_name"])):
                continue
            if number in (11, 12, 14) and row["relation_type"] != "DISEASE_HAS_CONTRAINDICATED_DRUG":
                continue
            if number in (4, 5, 6, 7) and row["relation_type"] != "DISEASE_HAS_DIFFERENTIAL":
                continue
            ev = row["ev"]
            quote = ev.get("quote")
            if not isinstance(quote, str) or not re.search(pattern, normalize(quote)):
                continue
            reason = ("关系或端点未生效" if not row["live"] else
                      "未人工审核" if row["reviewed_by"] != "human" else
                      "证据检查未通过" if not row["supported"] or ev.get("unreviewed_claims") else "已核验")
            candidates.append(dict(edge_id=row["id"], target=row["end_node_name"], reason=reason,
                                   doc_id=row["doc_id"], page=ev.get("page_no"), quote=quote))
            if reason == "已核验":
                selected[row["id"]] = row
        passages = []
        for doc, page, text, eligible in sources:
            match = re.search(pattern, text)
            if match:
                passages.append(dict(doc_id=doc, page=page, eligible=eligible,
                                     excerpt=text[max(0,match.start()-25):match.end()+40]))
        claims.append(dict(name=name, candidates=candidates, passages=passages[:5],
                           passed=any(c["reason"]=="已核验" for c in candidates)))
    return claims, list(selected.values())


def source_index(conn):
    rows = conn.execute("""SELECT c.doc_id,c.page_no,c.content,c.metadata_json FROM chunks c
        JOIN documents d ON d.id=c.doc_id WHERE d.filename LIKE '%肥厚%心肌病%'
        OR d.title LIKE '%肥厚%心肌病%' ORDER BY c.doc_id,c.page_no,c.chunk_index""")
    return [(doc,page,normalize(text),json.loads(meta or "{}").get("extraction_eligible",True))
            for doc,page,text,meta in rows]


# Capture missing subclaims as separate review candidates without changing existing edges.
SUPPLEMENT = {
    (1, 0): ("HCM初筛线索评估", "TREATMENT_MANAGEMENT", "DISEASE_HAS_TREATMENT_MANAGEMENT"),
    (3, 3): ("Valsalva激发检查", "Check", "RECOMMEND_CHECK"),
    (3, 4): ("运动负荷超声心动图检查", "Check", "RECOMMEND_CHECK"),
    (2, 2): ("儿童室壁厚度Z值>2", "Imageology", "DISEASE_HAS_IMAGEOLOGY"),
    (3, 1): ("隐匿梗阻性LVOTG分型", "Imageology", "DISEASE_HAS_IMAGEOLOGY"),
    (3, 2): ("激发负荷超声心动图检查", "Check", "RECOMMEND_CHECK"),
    (9, 1): ("SCD风险修饰因素广泛LGE", "Imageology", "DISEASE_HAS_IMAGEOLOGY"),
    (9, 2): ("ICD一级预防主要因素评估", "TREATMENT_MANAGEMENT", "DISEASE_HAS_TREATMENT_MANAGEMENT"),
    (9, 3): ("广泛LGE的ICD评估", "TREATMENT_MANAGEMENT", "DISEASE_HAS_TREATMENT_MANAGEMENT"),
    (10, 1): ("HCM Risk-SCD预后指数", "AssessmentScale", "DISEASE_HAS_EVALUATION_FORM"),
    (11, 1): ("硝酸甘油", "Drug", "DISEASE_HAS_CONTRAINDICATED_DRUG"),
}


def supplement_graph(nodes, relationships, chunks, labels, types, title):
    disease = next((n["name"] for n in nodes if n["label"] == "Disease"
                    and n["name"] in {"肥厚型心肌病", "肥厚性心肌病"}), None)
    if not disease or not re.search("肥厚[型性]心肌病|HCM", title or "", re.I):
        return
    names = {n["name"] for n in nodes}
    for chunk in chunks:
        meta = chunk.get("metadata") or chunk.get("metadata_json") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                continue
        raw = chunk.get("content") or ""
        is_eligible = isinstance(meta, dict) and meta.get("extraction_eligible", True) and chunk.get("extraction_eligible", True)
        # Special-case: Figure 3 footnote formula is linear prose even when the
        # flowchart above it is marked unresolved_figure. Extract ONLY the formula
        # sentence after "注：" as a pending review candidate; never touch arrows.
        if not is_eligible or "待复核" in raw:
            if "预后指数=" in normalize(raw) and "HCM Risk-SCD预后指数" not in names:
                name, label, kind = SUPPLEMENT[(10, 1)]
                if label in labels and kind in types:
                    note_part = raw.split("注：", 1)[-1] if "注：" in raw else raw
                    for sentence in re.split(r"(?<=[。；;])", note_part):
                        if re.search(CLAIMS[10][1][2], normalize(sentence)):
                            nodes.append(dict(label=label, name=name, properties={}, confidence=0.6))
                            relationships.append(dict(start=disease, end=name, type=kind, evidence=sentence.strip(),
                                                      properties={"evidence_text": sentence.strip()}, confidence=0.6))
                            names.add(name)
                            break
            continue
        # A recommendation table stores its grade in the last columns of each row.
        for sentence in re.split(r"(?<=[。！？])|(?<=\t[A-C])\n", raw):
            text = normalize(sentence)
            for (number, idx), (name, label, kind) in SUPPLEMENT.items():
                if name in names or label not in labels or kind not in types:
                    continue
                if number == 2 and "儿童" not in title + sentence:
                    continue
                if not re.search(CLAIMS[number][idx][2], text):
                    continue
                if number == 3 and idx == 2 and not re.search("推荐|建议|应行", text):
                    continue
                nodes.append(dict(label=label, name=name, properties={}, confidence=0.6))
                relationships.append(dict(start=disease, end=name, type=kind, evidence=sentence.strip(),
                                          properties={"evidence_text":sentence.strip()}, confidence=0.6))
                names.add(name)
