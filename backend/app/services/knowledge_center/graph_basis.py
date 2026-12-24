"""GraphBasisMixin：依据节点处理（归位/归名/归属）与同码归并、改名对账。"""

import logging
import re
from datetime import datetime, timezone
from typing import Any

from app.db.database import utc_now

logger = logging.getLogger("zoe-cdss")


class GraphBasisMixin:
    # 依据类 → 依据边类型
    BASIS_EDGE_TYPES = {
        "LabBasis": "DISEASE_HAS_LAB_BASIS",
        "ExamBasis": "DISEASE_HAS_EXAM_BASIS",
    }

    # 依据名称的形态判据：检查所见 vs 检验指标。只在该名字已被模型判进
    # "检查/检验"家族（Basis/Check/LabCheck/Imageology）时用来纠偏，
    # 绝不改 Disease/Operation 等其它类，避免把"ST段抬高型心肌梗死"误判成依据。
    _EXAM_BASIS_NAME_RE = re.compile(
        r"(ST\s*[-－]?\s*T|ST\s*段|PR\s*段|T\s*波|Q\s*波|R\s*波|QRS|导联)", re.IGNORECASE
    )
    _LAB_BASIS_NAME_RE = re.compile(
        r"(肌钙蛋白|cTn|CK|肌酸激酶|肌红蛋白|肌酐|eGFR|LDL|低密度脂蛋白|HbA1c|糖化血红蛋白|"
        r"血糖|血小板|ACT|SaO2|PaO2|BNP|钠尿肽|D-二聚体)",
        re.IGNORECASE,
    )

    # 依据名称归并：**只合并纯书写变体**，不做语义合并。
    # 明确不合并（会丢临床鉴别信息）：ST段抬高 ↔ ST段抬高(弓背向上)、
    # 广泛ST段抬高 ↔ 弓背向上、ST段斜直型升高 ↔ 弓背向上。
    BASIS_NAME_ALIASES: dict[str, str] = {
        "急性期PR段压低": "PR段压低",
        "异常Q波": "病理性Q波",
        "Q波": "病理性Q波",
        "镜像性ST段压低": "ST段压低",
        "ST段弓背向下抬高": "ST段呈弓背向下型抬高",
        "抬高的ST段回落": "ST段回落",
    }

    # 依据边 role：区分诊断依据 / 支持性依据 / 治疗监测指标。
    # 业务侧 recommendBasis 按 role 区分用法，演示批已有 DIAGNOSTIC/SUPPORT 两档。
    _BASIS_MONITOR_RE = re.compile(
        r"(回落|峰值提前|目标值|监测|eGFR|糖化血红蛋白|HbA1c|LVEF|射血分数|血糖|血压|"
        r"血小板|ACT|SaO2|PaO2|心指数|楔压|肌酐|胆红素)",
        re.IGNORECASE,
    )
    _BASIS_DIAGNOSTIC_RE = re.compile(
        r"(ST\s*段.{0,6}抬高|病理性Q波|异常Q波|肌钙蛋白|cTn|CK-?MB|肌酸激酶同工酶|"
        r"肌红蛋白|R\s*波减低|室壁厚度|室间隔肥厚|室壁增厚|心肌异常肥厚|心肌肥厚|"
        r"SAM征?|左心室流出道梗阻|LVOTG|钆对比剂延迟强化|LGE)",
        re.IGNORECASE,
    )

    # 手术/消融/终末期治疗章节中出现的依据词条（如"消融术前已经存在左束支传导阻滞"、
    # "终末期移植指征：总胆红素升高"）属于手术禁忌或病情评估指标，不是疾病首诊诊断依据。
    _SURGICAL_OR_ENDSTAGE_SECTION_RE = re.compile(
        r"(?:消融术|切除术|减容术|终末期|移植术?|搭桥术?|外科手术|禁忌证?|并发症处理)"
    )
    _BASIS_TREATMENT_CONTEXT_RE = re.compile(
        r"(?:已经存在|既往存在|术前|术后|适应证|手术指征|移植指征|终末期|消融)"
    )
    # DosageRegimen（用药方案）不得接收外科/介入手术及器械/复律操作（如"改良扩大Morrow手术""室间隔减容术""心脏复律""ICD植入""植入双腔起搏器"）。
    _DOSAGE_SURGERY_NAME_RE = re.compile(
        r"(?:手术|术|植入|置入|电?复律|电除颤|导管消融|机械通气)$"
        r"|^(?:植入|置入|安装).{0,12}(?:起搏器|除颤器|支架|瓣膜|装置|器械|ICD|CRT)"
        r"|^(?:PCI|PTCA|CABG|IABP|ICD|CRT|PTSMA|PIMSRA|PESA)$",
        re.IGNORECASE,
    )
    _DOSAGE_NAME_CUE_RE = re.compile(
        r"(?:\d|剂量|负荷|维持|口服|静脉|静注|静滴|皮下|肌注|舌下|吸入|滴注|推注|联合|双联|二联|三联|起始|加量|每日|次/)"
    )
    _DOSAGE_EMPTY_SHELL_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9\-]{2,18}(?:用药方案|给药方案)$")
    _DOSAGE_META_PROP_KEYS = frozenset({
        "evidenceLevel", "证据等级", "versionAuditStatus", "relatedDrug", "clinicalManifestation", "notes", "remark",
    })
    # EXAM_PLAN / TREATMENT_MANAGEMENT 不得接收纯外科/介入手术及急救操作（如"Morrow手术/PTSMA/导管消融/
    # 直接PCI/直接PTCA/肥厚心肌切除/经桡动脉入路/主动脉内球囊反搏/同步直流电复律/人工机械通气"）。
    _EXAM_PLAN_SURGERY_RE = re.compile(
        r"(?:手术|切除术|消融术|移植术|搭桥术|减容术|成形术|置换术|植入术?|置入术?|修补术|疏通术|"
        r"(?:肥厚)?心肌切除|室间隔切除|经(?:桡|股|肱)动脉入路|主动脉内球囊反搏|"
        r"导管消融|电?复律|电除颤|机械通气|直接\s*PCI|直接\s*PTCA|"
        r"^(?:PCI|PTCA|CABG|IABP|ICD|CRT|PTSMA|PIMSRA|PESA)$)",
        re.IGNORECASE,
    )
    _MANAGEMENT_CONDITION_CLAUSE_RE = re.compile(
        r"^经过.{0,16}治疗.{0,20}(?:仍出现|仍有|无效|症状)"
    )
    _ADVERSE_REACTION_CUE_RE = re.compile(
        r"(?:出血|过敏|低血压|休克|损伤|中毒|毒性|反应|障碍|异常|升高|降低|下降|增高|"
        r"减少|衰竭|心律失常|心动过缓|心动过速|传导阻滞|晕厥|头痛|头晕|恶心|呕吐|皮疹|水肿|血栓|栓塞|猝死|死亡|综合征)"
    )
    # ExamBasis 不得接收纯检查设备/项目名称（如"12导联心电图""12导联心电图和超声心动图""心脏磁共振成像"）
    _EXAM_BASIS_DEVICE_ONLY_RE = re.compile(
        r"(?:心电图|超声心动图|心脏超声|多普勒超声|超声|磁共振|MRI|CMR|CT|CTPA|CTA|X线|胸片|"
        r"造影|检查|监测|活检|显像|扫描|测序|筛查|试验|导管)(?:检查|成像|监测)?$",
        re.IGNORECASE,
    )
    _EXAM_BASIS_FINDING_CUE_RE = re.compile(
        r"(?:征|改变|倒置|抬高|压低|延长|缩短|增厚|肥厚|反流|梗阻|狭窄|扩张|增大|扩大|缩小|"
        r"积液|钙化|异常|紊乱|纤维化|高电压|低电压|阻滞|Q波|波|杂音|结构不良|强化|摄取|"
        r"缺失|空泡|颗粒|自噬|病变|缺损|破裂|压迫|移位|肿大|萎缩|渗出|实变|结节|阴影|回声|"
        r"钙化|斑块|血栓|夹层|积气|穿孔|水肿|变性|坏死|充盈|压差|阶差|延迟)",
        re.IGNORECASE,
    )
    # LabBasis 不得接收影像/心电检查项目或监测短语（如"超声心动图LVEF及LVOTG监测"）
    _LAB_BASIS_NON_LAB_RE = re.compile(
        r"(?:超声心动图|心脏超声|心电图|心脏磁共振|CMR|CTPA|CTA|X线|胸片|"
        r"(?:监测|检查|造影|扫描|显像)$)",
        re.IGNORECASE,
    )
    _NON_IMAGEOLOGY_ARRHYTHMIA_RE = re.compile(
        r"^(?:NSVT|VT|VF|AF|SVT|AVB|LBBB|RBBB|PVC|VPB)$", re.IGNORECASE
    )
    _MANAGEMENT_TIMING_CUE_RE = re.compile(
        r"(?:后\d|内|小时|分钟|个月|每年|每\d|时间|随访|咨询|监测|测定|检查|管理|策略|不使用|不宜|避免)"
    )
    _NON_IMAGEOLOGY_HISTORY_RE = re.compile(
        r"(?:家族史|既往史|现病史|个人史|过敏史|吸烟史|饮酒史|用药史|病史)$"
    )
    # 自由文本类（Imageology/EXAM_PLAN/DosageRegimen/TREATMENT_MANAGEMENT）与无码中文疾病中的
    # 多词纯英文幽灵短语（如"hypertrophic cardiomyopathy""cardiopulmonary stress testing"）。
    # 单词缩写（HCM/STEMI/CMR/GRACE/LVEF/PGT/ARB/rt-PA）不受此规则影响。
    _MULTI_WORD_ENGLISH_RE = re.compile(r"^[A-Za-z][A-Za-z0-9\-]*(?:\s+[A-Za-z][A-Za-z0-9\-]*){1,}$")
    # Imageology 合理影像/形态/电生理特征词：含此类词的一律放行；不含且精确命中症状/疾病/药品/手术
    # 标准字典的（如"不明原因的晕厥""非持续性室性心动过速（NSVT）"）则判为跨本体误标。
    _IMAGEOLOGY_CUE_RE = re.compile(
        r"(?:壁厚|肥厚|增厚|增大|扩大|缩小|狭窄|反流|梗阻|显像|强化|LGE|SAM|回声|信号|密度|阴影|影$|"
        r"积液|结节|肿块|纤维化|排列紊乱|室壁瘤|心腔|心室|心房|瓣膜|导联|ST|T波|Q波|电压|压力阶差|"
        r"钙化|斑块|水肿|实变|磨玻璃|渗出|空洞|占位|出血灶|梗死灶|移位|断裂|骨折|积气|增粗|增宽|"
        r"变形|缺损|影像|超声|CT|MRI|X线|造影)",
        re.IGNORECASE,
    )
    _IMAGEOLOGY_LEAD_MOD_RE = re.compile(
        r"^(?:不明原因的?|原因不明的?|非持续性|持续性|阵发性|急性|慢性|重度|中度|轻度|明显|严重|可疑|疑似)"
    )
    _TRAILING_ASCII_PAREN_RE = re.compile(r"[（(]\s*[A-Za-z0-9\s,\-_/·]{2,60}\s*[）)]$")
    _FREE_TEXT_NORM_LABELS = frozenset({"Imageology", "EXAM_PLAN", "DosageRegimen", "TREATMENT_MANAGEMENT"})
    _CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff])|(?<=[\u4e00-\u9fff])\s+(?=[\dA-Za-z])")
    _IMAGEOLOGY_OP_SPACE_RE = re.compile(r"\s*([≥≤><＝=])\s*")
    _IMAGEOLOGY_UNIT_SPACE_RE = re.compile(r"(\d)\s+(mmHg|mm|cm|ml|mL|ms|次/分|%)", re.IGNORECASE)

    # 实体名合法性：把阈值/单位写进名字的不是实体，是一条判断条件
    # （实测出现 LabBasis「血肌酐水平>265 μmol/L」「血钾≤5.0 mmol/L」）。
    _MEASUREMENT_NAME_RE = re.compile(
        r"[>≥<≤]\s*\d.*(mmol/L|μmol/L|umol/L|mg/dl|mg/dL|mmHg|ml·min|ml/min|g/L|%)"
        r"|(mmol/L|μmol/L|umol/L|mg/dl|mg/dL|ml·min|ml/min|g/L)\s*[>≥<≤]",
        re.IGNORECASE,
    )
    # 依据边成立性：句子在讲"干扰/鉴别/禁忌/排除/通常不合并"时，不能当正向诊断依据。
    # 实测：LBBB 与 RBBB 的原文都是"会让心梗诊断变困难"，运动员心脏鉴别写"通常不合并左心房增大"，
    # 却被抽成 polarity=POS 的 DIAGNOSTIC 依据。
    _BASIS_NEGATION_RE = re.compile(
        r"(困难|难以|影响.{0,16}(诊断|判断|识别|改变)|鉴别|排除|禁忌|不推荐|不宜|慎用|"
        r"鉴别诊断|干扰|无法确定|不能确定|(?<!或者)(?<!或)(?:(?:通常|一般|多|常)?不合并|不伴有?))"
    )

    def _looks_like_measurement(self, name: str) -> bool:
        """节点名是否其实是"数值阈值"或"带方向符号"的记录，而不是术语。

        实测两种形态：
        - `血肌酐水平>265 μmol/L`（比较符+单位）
        - `PRA↓` / `PAC↑`（把升降方向写进名字 —— 方向属于边的 direction，不属于实体名）
        """
        text = str(name or "")
        if "↑" in text or "↓" in text:
            return True
        return bool(self._MEASUREMENT_NAME_RE.search(text))

    def _looks_like_invalid_label_entity(
        self,
        label: str,
        name: str,
        *,
        dict_term_code: str = "",
        dict_matcher: Any = None,
        props: dict[str, Any] | None = None,
    ) -> bool:
        """实体标签与形态/本体明显冲突（全病种通用质量闸）。

        - DosageRegimen 不得接收外科手术/复律/植入器械操作，也不得接收无任何剂量属性的裸药名或空壳"XX用药方案"；
        - EXAM_PLAN 不得接收手术/介入操作/电复律/机械通气等治疗项目；
        - TREATMENT_MANAGEMENT 不得接收不带管理/时机语义的纯急诊/手术操作名；
        - 中文图谱中，无标准码的多词纯英文短语（常源自参考文献或未合并的英文译名）不作为 active 实体；
        - Imageology 无影像形态线索且为病史/家族史，或核心名精确命中 Symptom/Disease/Drug/Operation 强字典时拒收。
        """
        lbl = str(label or "").strip()
        nm = str(name or "").strip()
        if not nm:
            return False
        if lbl == "DosageRegimen":
            if self._DOSAGE_SURGERY_NAME_RE.search(nm):
                return True
            has_dosage_props = any(
                str(v or "").strip()
                for k, v in (props or {}).items()
                if k not in self._DOSAGE_META_PROP_KEYS
            )
            if not has_dosage_props and not self._DOSAGE_NAME_CUE_RE.search(nm):
                if self._DOSAGE_EMPTY_SHELL_RE.match(nm):
                    return True
                if dict_matcher is not None:
                    try:
                        res = dict_matcher.match_nodes([{"id": "p_drug", "label": "Drug", "name": nm}], "")
                        if any(m.matched and m.exact for m in res.values()):
                            return True
                    except Exception:
                        pass
        if lbl == "EXAM_PLAN":
            if self._EXAM_PLAN_SURGERY_RE.search(nm):
                return True
        if lbl == "TREATMENT_MANAGEMENT":
            if self._EXAM_PLAN_SURGERY_RE.search(nm) and not self._MANAGEMENT_TIMING_CUE_RE.search(nm):
                return True
            if self._MANAGEMENT_CONDITION_CLAUSE_RE.search(nm):
                return True
            if re.match(r"^(?:指南更新|指南修订|指南制定|推荐意见形成|传播与实施|文献检索|证据分级)$", nm):
                return True
        if lbl == "LabCheck" and not str(dict_term_code or "").strip():
            if re.search(r"(?:变异分级|致病性评估|致病性重新分析|家系共分离分析)$", nm):
                return True
        if lbl == "Complication":
            from app.services.dict_matcher import is_icd10_r_symptom_code

            if is_icd10_r_symptom_code(dict_term_code):
                return True
        if lbl == "AdverseReaction":
            # 拦截把纯药名并列清单（如"多巴胺、多巴酚丁胺、去甲肾上腺素"）错抽成不良反应
            if ("、" in nm or "，" in nm or "," in nm) and not self._ADVERSE_REACTION_CUE_RE.search(nm):
                return True
        if lbl == "ExamBasis" and not str(dict_term_code or "").strip():
            # 拦截把纯检查设备/项目名称（如"12导联心电图""12导联心电图和超声心动图"）错抽成检查依据，
            # 以及过长叙述句（非标准所见术语）。
            if len(nm) < 2 or len(nm) > 20:
                return True
            if self._EXAM_BASIS_DEVICE_ONLY_RE.search(nm) and not self._EXAM_BASIS_FINDING_CUE_RE.search(nm):
                return True
        if lbl == "LabBasis" and not str(dict_term_code or "").strip():
            if len(nm) < 2 or len(nm) > 24:
                return True
            if self._LAB_BASIS_NON_LAB_RE.search(nm):
                return True
        if (
            lbl in {"Disease", "Imageology", "EXAM_PLAN", "TREATMENT_MANAGEMENT"}
            and not str(dict_term_code or "").strip()
            and self._MULTI_WORD_ENGLISH_RE.match(nm)
        ):
            return True
        if lbl == "Imageology" and not self._IMAGEOLOGY_CUE_RE.search(nm):
            if self._NON_IMAGEOLOGY_HISTORY_RE.search(nm) or self._NON_IMAGEOLOGY_ARRHYTHMIA_RE.match(nm):
                return True
            if re.search(r"(?:水平型|下斜型).{0,6}(?:下移|压低)|^较基础状态.{0,12}(?:下移|压低)", nm):
                return True
            if dict_matcher is not None:
                core = self._TRAILING_ASCII_PAREN_RE.sub("", nm).strip()
                core = self._IMAGEOLOGY_LEAD_MOD_RE.sub("", core).strip()
                if core and len(core) >= 2:
                    probe = [
                        {"id": f"p_{pl}", "label": pl, "name": core}
                        for pl in ("Symptom", "Disease", "Drug", "Operation")
                    ]
                    try:
                        res = dict_matcher.match_nodes(probe, "")
                        if any(m.matched and m.exact for m in res.values()):
                            return True
                    except Exception:
                        pass
        return False

    def _normalize_imageology_names(self, parsed_nodes: list[dict[str, Any]], relationships: list[dict[str, Any]]) -> int:
        """折叠自由文本节点（Imageology/EXAM_PLAN/DosageRegimen/TREATMENT_MANAGEMENT）中的多余空格，
        避免「12 导联心电图」与「12导联心电图」、「左室壁厚度 ≥ 15 mm」与「左室壁厚度≥15mm」重复建点。
        """
        renamed: dict[str, str] = {}
        for node in parsed_nodes:
            if str(node.get("label") or "").strip() not in self._FREE_TEXT_NORM_LABELS:
                continue
            raw = str(node.get("name") or "").strip()
            if not raw:
                continue
            cleaned = self._IMAGEOLOGY_OP_SPACE_RE.sub(r"\1", raw)
            cleaned = self._IMAGEOLOGY_UNIT_SPACE_RE.sub(r"\1\2", cleaned)
            # 仅在含中文字符时折叠汉字/数字间的 PDF 残余空格，保留纯英文多词短语词间空格。
            if re.search(r"[\u4e00-\u9fff]", cleaned):
                cleaned = self._CJK_SPACE_RE.sub("", cleaned)
            cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
            if cleaned and cleaned != raw:
                node["name"] = cleaned
                renamed[raw] = cleaned
        if not renamed:
            return 0
        for rel in relationships:
            for endpoint in ("start", "end"):
                target = str(rel.get(endpoint) or "").strip()
                if target in renamed:
                    rel[endpoint] = renamed[target]
        return len(renamed)

    def _classify_basis_role(self, end_name: str) -> str:
        """按依据元数据与形态判定 role：字典元数据(default_role) > MONITOR > DIAGNOSTIC > SUPPORT。

        优先读取 exam_basis 词表自带的 default_role 元数据（全科室可配置，无需往代码堆正则）；
        未配置元数据时回落通用监测/诊断正则。
        """
        name = str(end_name or "")
        db = getattr(self, "db", None)
        if db is not None and name:
            try:
                from app.services.exam_basis_dict import ExamBasisDict

                meta_role = ExamBasisDict.metadata(db, name).get("default_role")
                if meta_role in {"DIAGNOSTIC", "SUPPORT", "MONITOR"}:
                    return meta_role
            except Exception:
                pass
        if self._BASIS_MONITOR_RE.search(name):
            return "MONITOR"
        if self._BASIS_DIAGNOSTIC_RE.search(name):
            return "DIAGNOSTIC"
        return "SUPPORT"

    # "中文全称（英文全称，缩写）" 里提取缩写；只用于**已存在于本次抽取节点**的名称，
    # 所以正则抓到长句也不会误合并（长句永远不是节点名）。
    _ABBREV_DEF_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-]{2,40})[（(]([^）)]{2,90})[）)]")
    _ACRONYM_RE = re.compile(r"\b([A-Z][A-Z0-9\-]{1,9})\b")
    # 全称前面被正则"多吃"的必须是虚词/连接符（"是急性ST段抬高型心肌梗死"）；
    # 否则说明左边界吃掉了限定词（"段抬高型心肌梗死" ← "急性ST段抬高型心肌梗死"），
    # 后缀会误命中泛称（心肌梗死），把父类并进亚型。
    _ABBREV_FILLER = "是为即如和与或在对称又名及：:，,、（）()"
    _ASCII_ONLY_RE = re.compile(r"^[A-Za-z0-9\s\.\-]+$")

    def _merge_abbreviation_aliases(self, data: dict[str, Any], text: str) -> int:
        """按原文自带的「全称（缩写）」定义合并同义节点。

        实测问题：同一份指南里 `STEMI`、`急性ST段抬高型心肌梗死`、`心肌梗死`
        同时作为 Disease 存在，各挂一份 cTn / ST段抬高，同步到 Neo4j 就是
        三个 Disease 节点、三份重复依据。

        做法只用**文档自己的定义**（如"急性ST段抬高型心肌梗死（ST-segment
        elevation myocardial infarction，STEMI）"），不引入外部常识：
        上下位关系（心肌梗死 ⊃ 急性ST段抬高型心肌梗死）**不合并** —— 那是
        亚型与泛称的关系，合并会把亚型知识挂到泛称上，在 CDSS 里是医疗错误。
        """
        if not text:
            return 0
        nodes = data.get("nodes") or []
        label_of: dict[str, str] = {}
        compact_en_nodes: dict[str, list[str]] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name and name not in label_of:
                label_of[name] = str(node.get("label") or "")
                if self._ASCII_ONLY_RE.match(name):
                    compact_en_nodes.setdefault(re.sub(r"\s+", "", name).lower(), []).append(name)

        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        linked = 0
        # PDF 解析在汉字之间插空格（"急性 ST 段抬高型心肌梗死 （ STEMI ）"），
        # 带空格的正文会让字符类正则在中途断开，只截到 "段抬高型心肌梗死"，
        # 后缀匹配于是命中父类"心肌梗死"，把泛称并进了亚型。匹配前压掉空白。
        flat = re.sub(r"\s+", "", text)
        for match in self._ABBREV_DEF_RE.finditer(flat):
            cn = match.group(1).strip()
            inside = match.group(2)
            # 正则左边界是贪婪的，常把前几个字一起吃掉（"是急性ST段抬高型心肌梗死"）。
            # 用**后缀匹配**把真实节点名捞出来，取最长命中。
            candidates = [n for n in label_of if cn == n or cn.endswith(n)]
            if not candidates:
                continue
            term = max(candidates, key=len)
            prefix = cn[: len(cn) - len(term)]
            if prefix and prefix[-1] not in self._ABBREV_FILLER:
                # 被吃掉的部分不是虚词结尾：说明全称被截断（如"段抬高型心肌梗死"），
                # 命中的只是泛称，合并会把父类并进亚型 —— 放弃这一组。
                continue
            for acronym in self._ACRONYM_RE.findall(inside):
                if acronym in label_of and acronym != term and label_of[acronym] == label_of[term]:
                    union(term, acronym)
                    linked += 1
            # 同一括号里的英文全称（如"肥厚型心肌病（hypertrophic cardiomyopathy，HCM）"）：
            # 原文压掉空白后与英文节点去空白小写比对，同标签则一并归入中文主名。
            for part in re.split(r"[,，;；、]", inside):
                compact_part = re.sub(r"\s+", "", part).lower()
                if len(compact_part) < 4:
                    continue
                for en_name in compact_en_nodes.get(compact_part, ()):
                    if en_name != term and label_of.get(en_name) == label_of.get(term):
                        union(term, en_name)
                        linked += 1
        # 兜底：若某个纯英文节点自带的 aliases/aliasSynonym（如 "HCM"）与本篇同标签中文节点
        # 在文档中定义的缩写一致，也并入该中文主名（防止无码英文译名独立建点）。
        if compact_en_nodes:
            cn_by_acronym: dict[tuple[str, str], str] = {}
            for match in self._ABBREV_DEF_RE.finditer(flat):
                cn = match.group(1).strip()
                inside = match.group(2)
                cands = [n for n in label_of if not self._ASCII_ONLY_RE.match(n) and (cn == n or cn.endswith(n))]
                if not cands:
                    continue
                term = max(cands, key=len)
                for acr in self._ACRONYM_RE.findall(inside):
                    cn_by_acronym.setdefault((label_of[term], acr.lower()), term)
            for node in nodes:
                nm = str(node.get("name") or "").strip()
                lbl = str(node.get("label") or "")
                if not nm or not self._ASCII_ONLY_RE.match(nm):
                    continue
                props = node.get("properties") or {}
                raw_als: list[str] = []
                for field in ("aliases", "aliasSynonym"):
                    val = props.get(field)
                    if isinstance(val, list):
                        raw_als.extend(str(v).strip() for v in val if str(v).strip())
                    elif isinstance(val, str) and val.strip():
                        raw_als.extend(p.strip() for p in re.split(r"[,，;；、\n]+", val) if p.strip())
                for al in raw_als:
                    target_cn = cn_by_acronym.get((lbl, al.lower()))
                    if target_cn and target_cn != nm:
                        union(target_cn, nm)
                        linked += 1
                        break
        if not linked:
            return 0

        groups: dict[str, list[str]] = {}
        for name in list(parent):
            groups.setdefault(find(name), []).append(name)
        renamed: dict[str, str] = {}
        for members in groups.values():
            if len(members) < 2:
                continue
            # 主名 = 中文名优先，其次最长；纯 ASCII 缩写永远让位
            # （旧实现只按长度 + Unicode 排序，'S'(83) < '心'，STEMI 反而胜出）。
            canonical = sorted(
                members,
                key=lambda m: (1 if self._ASCII_ONLY_RE.match(m) else 0, -len(m), m),
            )[0]
            for member in members:
                if member != canonical:
                    renamed[member] = canonical
        if not renamed:
            return 0

        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name in renamed:
                node["name"] = renamed[name]
                props = node.get("properties")
                if isinstance(props, dict):
                    aliases = [str(a) for a in (props.get("aliases") or []) if str(a).strip()]
                    props["aliases"] = list(dict.fromkeys([*aliases, name]))
        for rel in data.get("relationships") or []:
            start = str(rel.get("start") or "").strip()
            end = str(rel.get("end") or "").strip()
            if start in renamed:
                rel["start"] = renamed[start]
            if end in renamed:
                rel["end"] = renamed[end]
        return len(renamed)

    # 同名折叠时的类别优先级（值越小越"本体"）
    # LabBasis/ExamBasis（0）高于项目类（Check/LabCheck）：同一名字同时被
    # 识别成 LabCheck+LabBasis 时（实测"肌钙蛋白"常态双标），项目标签吃掉
    # 依据标签会让依据边端点消失（endpoint_missing→purge）。依据是边属性
    # 载体，必须存活；项目语义由 LabCheck 自己的节点承载，不受影响。
    _FOLD_LABEL_RANK = {
        "LabBasis": 0, "ExamBasis": 0,
        "Disease": 0, "Complication": 1, "Symptom": 2, "Drug": 3,
        "Medication": 3, "Treatment": 4, "TreatmentItem": 4,
        "Check": 5, "ExamItem": 5, "LabCheck": 6, "LabItem": 6,
        "Operation": 7, "Procedure": 7, "Alias": 9, "VITAL_SIGNS": 8,
        "VitalSignItem": 8, "TREATMENT_PALN": 8, "TreatmentPlan": 8,
    }

    def _fold_same_name_nodes(self, parsed_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """同名节点折叠：同一实体被分片判成多类别时按类别优先级留一个。

        医学本体强的类别优先（Disease > Complication > Symptom > …），其余
        节点的非空属性并入幸存者；关系端点名不变，自然指向幸存者。
        归名前跑一次消除模型分片产生的重复；归名后再跑一次，收拾
        "AMI(Disease) 与 急性心肌梗死(Complication) 改名后同名"这种局面。
        """
        by_name: dict[str, list[dict[str, Any]]] = {}
        for node in parsed_nodes:
            name = str(node.get("name", "")).strip()
            if name:
                by_name.setdefault(name, []).append(node)
        if not any(len(group) > 1 for group in by_name.values()):
            return parsed_nodes

        folded: list[dict[str, Any]] = []
        merged = 0
        for name, group in by_name.items():
            group.sort(key=lambda n: self._FOLD_LABEL_RANK.get(str(n.get("label", "")), 9))
            survivor = group[0]
            for other in group[1:]:
                survivor_props = survivor.setdefault("properties", {})
                for key, value in (other.get("properties") or {}).items():
                    if str(value or "").strip() and not str(survivor_props.get(key) or "").strip():
                        survivor_props[key] = value
                merged += 1
            folded.append(survivor)
        kept = {id(n) for n in folded}
        if merged:
            logger.info("graph cross-label fold: %d duplicate node(s) merged into survivors", merged)
        return [n for n in parsed_nodes if id(n) in kept]

    def _canonicalize_dict_names(
        self,
        nodes: list[dict[str, Any]],
        dict_matches: dict[str, Any],
        entity_info: dict[tuple[str, str], dict[str, Any]],
        name_redirect: dict[str, str],
        name_label: dict[str, str],
    ) -> list[tuple[str, str]]:
        """把节点名收敛到字典标准名（surface form → standard term）。

        同义词/别名只解决"能不能挂上码"，节点名仍是原文写法（STEMI、
        替格瑞洛、溶栓治疗……），图谱展示和业务按名字查都对不上。这里在
        挂码之后、关系评分之前统一改名：

        - 只对「当前名 ≠ 字典标准名」的节点改名，原名写进 merged_aliases；
        - 同步 dict_matches / entity_info / name_label 的键，否则后续挂码、
          证据查找、关系方向判定会全部落空（它们都以 "label|name" 为键）；
        - 改名后如果与既有节点同名，交由调用方的同名折叠处理；
        - **不同码的上下位不动**（心肌梗死 I21.900x011 ≠ 急性心肌梗死
          I21.900），它们的标准名本来就不同，改名后自然保持独立。

        返回 [(旧名, 新名)]，调用方负责重定向关系端点。
        """
        taken: dict[str, str] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name and name not in name_redirect:
                taken.setdefault(name, str(node.get("label") or ""))

        renamed: list[tuple[str, str]] = []
        for node in nodes:
            name = str(node.get("name") or "").strip()
            label = str(node.get("label") or "")
            if not name or name in name_redirect:
                continue
            match = dict_matches.get(f"{label}|{name}")
            if match is None or not getattr(match, "matched", False):
                continue
            # 只改「字典里有身份的类 + 精确同义命中」：
            # - 依据/别名这类标签没有字典类别，跨字典撞上的码（"ST段抬高" 命中
            #   急性非ST段抬高型心肌梗死）是语义错配，改名会直接变成医疗错误；
            # - tier2 子串命中的标准词只用来挂码，不足以证明"同一个实体"，
            #   改名风险大于收益（如 尿激酶原 → 重组人尿激酶原 是对的，
            #   但 ST段抬高 → NSTEMI 是错的，规则无法区分）。
            if not self._dict_codable_label(label):
                continue
            if not getattr(match, "exact", False):
                continue
            canonical = str(getattr(match, "standard_term", "") or "").strip()
            if not canonical or canonical == name:
                continue
            # 新名字已被**同标签**的另一个节点占用（不同码）：不抢名字，保留原名挂码。
            # 跨标签同名不拦——归名后统一走同名折叠（Disease 优先），
            # 否则 "AMI(Disease)" 会被一个 "急性心肌梗死(Complication)" 挡在门外。
            holder_label = taken.get(canonical)
            if holder_label is not None and holder_label == label:
                logger.info(
                    "dict canonical naming skipped: %r -> %r 已被同标签节点占用",
                    name, canonical,
                )
                continue

            node["name"] = canonical
            name_redirect[name] = canonical
            renamed.append((name, canonical))

            # 原名同时写进模板 aliases 字段：依据边专项闸会拿
            # properties.aliases 去比对原文引句，只记在 evidence_json 里
            # 会让"STEMI 的特征性心电图…"这类引句对不上病名，依据边被判
            # basis_evidence_mismatch 全部降级。
            node_props = node.get("properties")
            if isinstance(node_props, dict):
                aliases = [str(a) for a in (node_props.get("aliases") or []) if str(a).strip()]
                node_props["aliases"] = list(dict.fromkeys([*aliases, name]))

            # 键迁移：后续 pass1 用 "label|name" 找 match、用 (label,name) 找证据。
            dict_matches[f"{label}|{canonical}"] = match
            for key in ((label, name), (label, re.sub(r"\s+", "", name))):
                # 没有识别信息也要建条目：原名必须能落进 aliases 供审核追溯
                info = entity_info.pop(key, None) or {}
                existing = [str(x) for x in (info.get("merged_aliases") or [])]
                info["merged_aliases"] = list(dict.fromkeys([*existing, name]))
                entity_info[(label, canonical)] = info
                entity_info.setdefault((label, re.sub(r"\s+", "", canonical)), info)
            name_label[canonical] = label
            taken[canonical] = label

        return renamed

    @staticmethod
    def _resolve_name_redirect(name: str, name_redirect: dict[str, str]) -> str:
        """沿重定向链解析到最终名。

        同码归并（A→B）与字典归名（B→C）会叠成两级；只解析一跳会让关系
        端点停在中间名（STEMI），入库时端点查不到，整批依据边被判
        endpoint_missing —— 实测一次丢光 5 条检验/检查依据边。
        """
        current, seen = str(name or ""), set()
        while current in name_redirect and current not in seen:
            seen.add(current)
            current = str(name_redirect[current])
        return current

    def _reconcile_renamed_graph(self, doc_id: str, name_redirect: dict[str, str]) -> tuple[int, int]:
        """把本次归并/归名产生的旧名字就地同步到已落库的图谱行。

        重抽取是"按 (label, name) upsert"：节点一旦改名，新名字查不到旧行，
        就会插一条新节点、旧行留在库里 —— 同一疾病在图上变成两个。
        这里在落库前先处理：
        - 目标名还没有行：**原地改名**（保留 id，业务同步映射不断）；
        - 目标名已有行：旧行是重复，连同它的关系一起清掉。
        返回 (改名声数, 清理行数)。
        """
        if not name_redirect:
            return 0, 0

        def _final(target: str) -> str:
            return self._resolve_name_redirect(target, name_redirect)

        renamed = removed = 0
        now = utc_now()
        with self.db.connect() as conn:
            rows = list(conn.execute(
                "SELECT id, name FROM kg_nodes WHERE doc_id = ?", (doc_id,)))
            by_name = {str(r["name"] or ""): r["id"] for r in rows}
            for old, target in name_redirect.items():
                old_id = by_name.get(str(old))
                if not old_id:
                    continue
                new = _final(str(target))
                if not new or new == old:
                    continue
                holder = by_name.get(new)
                if holder is not None and holder != old_id:
                    conn.execute(
                        "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                        (old_id, old_id),
                    )
                    conn.execute("DELETE FROM kg_nodes WHERE id = ?", (old_id,))
                    by_name.pop(str(old), None)
                    removed += 1
                    continue
                conn.execute(
                    "UPDATE kg_nodes SET name = ?, updated_at = ? WHERE id = ?",
                    (new, now, old_id),
                )
                conn.execute(
                    "UPDATE kg_relationships SET start_node_name = ? WHERE start_node_id = ?",
                    (new, old_id),
                )
                conn.execute(
                    "UPDATE kg_relationships SET end_node_name = ? WHERE end_node_id = ?",
                    (new, old_id),
                )
                by_name.pop(str(old), None)
                by_name[new] = old_id
                renamed += 1
        return renamed, removed

    def _canonicalize_basis_names(self, data: dict[str, Any]) -> int:
        """把依据节点的书写变体收敛到同一名称（只做纯书写归并）。"""
        renamed: dict[str, str] = {}
        for node in data.get("nodes") or []:
            if str(node.get("label") or "") not in self.BASIS_EDGE_TYPES:
                continue
            name = str(node.get("name") or "").strip()
            canonical = self.BASIS_NAME_ALIASES.get(name)
            if canonical and canonical != name:
                node["name"] = canonical
                renamed[name] = canonical
        if not renamed:
            return 0
        for rel in data.get("relationships") or []:
            end = str(rel.get("end") or "").strip()
            if end in renamed:
                rel["end"] = renamed[end]
        return len(renamed)

    def _canonicalize_exam_basis_names(self, data: dict[str, Any], doc_id: str = "") -> int:
        """检查依据名 → 所见字典 canonical 名（受控抽取，2026-11）。

        与 ``_canonicalize_basis_names``（7 条硬编码书写别名）互补：这里
        按 ExamBasisDict（CSV 种子 + 人工新增，别名含全半角/长短写法）
        把写法归到 canonical。归一发生在同名折叠之前，多个写法直接并
        成一个节点，code（=canonical_code）天然唯一。

        锚不上的名字不动：由码域闸（basis_no_dict_code）落 pending 等
        人工，不在这里猜。
        """
        try:
            from app.services.exam_basis_dict import ExamBasisDict
        except Exception:
            return 0
        renamed: dict[str, str] = {}
        for node in data.get("nodes") or []:
            if str(node.get("label") or "") != "ExamBasis":
                continue
            name = str(node.get("name") or "").strip()
            if not name:
                continue
            canonical = ExamBasisDict.lookup(self.db, name)
            if canonical and canonical[1] != name:
                node["name"] = canonical[1]
                renamed[name] = canonical[1]
        if not renamed:
            return 0
        # 已落库的旧名字行就地处理（复用 _reconcile_renamed_graph 的原地改名/
        # 重复清理），避免重抽时"canonical 新行 + 旧写法旧行"并存。
        try:
            self._reconcile_renamed_graph(doc_id, renamed)
        except Exception as exc:
            logger.warning("exam basis rename reconcile failed (non-fatal): %s", exc)
        for rel in data.get("relationships") or []:
            for endpoint in ("start", "end"):
                target = str(rel.get(endpoint) or "").strip()
                if target in renamed:
                    rel[endpoint] = renamed[target]
        return len(renamed)

    def _normalize_basis_labels(self, data: dict[str, Any], *, allowed_labels: set | None = None) -> int:
        """按名称形态把依据节点归到 LabBasis / ExamBasis，并对齐关系类型。

        触发场景（实测）：`cTn` 同时被标成 LabCheck+LabBasis、`ST段抬高` 同时被
        标成 LabBasis+ExamBasis。`_persist_graph` 的跨类折叠只留一个标签，
        LabCheck 的类别优先级高于 Basis —— 依据标签被吃掉后，依据边变成
        `endpoint_missing` 直接拒掉，依据节点永久 pending。

        注意：已被 `RECOMMEND_LAB_CHECK` / `DISEASE_HAS_IMAGEOLOGY` 明确引用的
        检验项目/量化影像节点，以及明显带项目后缀（测定/检测/检验/筛查/测序等）的
        LabCheck，绝不强改成 LabBasis/ExamBasis，否则会触发 direction_mismatch
        导致常规血液检验推荐整批被杀。
        """
        nodes = data.get("nodes") or []
        rels = data.get("relationships") or []
        lab_check_targets = {
            str(r.get("end") or "").strip()
            for r in rels
            if str(r.get("type") or "").strip() == "RECOMMEND_LAB_CHECK"
        }
        imageology_targets = {
            str(r.get("end") or "").strip()
            for r in rels
            if str(r.get("type") or "").strip() == "DISEASE_HAS_IMAGEOLOGY"
        }
        basis_targets = {
            str(r.get("end") or "").strip()
            for r in rels
            if str(r.get("type") or "").strip() in self.BASIS_EDGE_TYPES.values()
        }
        lab_test_suffix_re = re.compile(r"(?:测定|检测|检验|检查|筛查|测序|定量|定性|分析)$")
        family = {"LabBasis", "ExamBasis", "LabCheck", "Check", "Imageology"}
        relabeled: dict[str, str] = {}
        for node in nodes:
            label = str(node.get("label") or "").strip()
            name = str(node.get("name") or "").strip()
            if not name or label not in family:
                continue
            if "心肌梗死" in name:  # 疾病名里的 ST 段字样，不是所见
                continue
            if label == "Imageology" and name in imageology_targets and name not in basis_targets:
                continue
            if self._EXAM_BASIS_NAME_RE.search(name):
                # 项目名也可包含导联等字样。保留检查标签，避免在所见校验时误删。
                if (
                    label in {"Check", "Imageology"}
                    and self._EXAM_BASIS_DEVICE_ONLY_RE.search(name)
                    and not self._EXAM_BASIS_FINDING_CUE_RE.search(name)
                ):
                    continue
                target = "ExamBasis"
            elif self._LAB_BASIS_NAME_RE.search(name):
                if label == "LabCheck" and (
                    (name in lab_check_targets and name not in basis_targets)
                    or lab_test_suffix_re.search(name)
                ):
                    continue
                target = "LabBasis"
            else:
                continue
            if allowed_labels and target not in allowed_labels:
                continue
            if label != target:
                relabeled[name] = target
                node["label"] = target
        if not relabeled:
            return 0
        for rel in rels:
            rel_type = str(rel.get("type") or "")
            if rel_type not in self.BASIS_EDGE_TYPES.values():
                continue
            target = relabeled.get(str(rel.get("end") or "").strip())
            if target:
                rel["type"] = self.BASIS_EDGE_TYPES[target]
        return len(relabeled)

    def _repoint_basis_start(self, data: dict[str, Any]) -> int:
        """依据边的起点不是 Disease 时，改挂到本文档的主疾病上。

        触发场景（实测）：指南写"临床评估**溶栓成功的指标**包括…抬高的 ST 段
        回落≥50%"，模型如实产出 `溶栓治疗 -[DISEASE_HAS_LAB_BASIS]-> ST段回落≥50%`。
        语义没错，但模板只允许 `Disease -> Basis`，于是方向判定失败被拒 ——
        7 条依据边连同 7 个依据节点一起消失。这类指标本质是**治疗监测指标**，
        改挂主疾病并标 role=MONITOR，业务侧按 role 区分诊断依据与监测指标。
        """
        nodes = data.get("nodes") or []
        relationships = data.get("relationships") or []
        label_of: dict[str, str] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name:
                label_of.setdefault(name, str(node.get("label") or ""))
        diseases = [n for n, l in label_of.items() if l == "Disease"]
        if not diseases:
            return 0
        # 主疾病 = 作为关系起点次数最多的 Disease；并列时取更长的名字（更具体）
        out_degree: dict[str, int] = {}
        for rel in relationships:
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                out_degree[start] = out_degree.get(start, 0) + 1
        main_disease = max(
            diseases,
            key=lambda d: (out_degree.get(d, 0), len(d)),
        )
        repointed = 0
        for rel in relationships:
            rel_type = str(rel.get("type") or "")
            if rel_type not in self.BASIS_EDGE_TYPES.values():
                continue
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                continue
            props = rel.get("properties")
            if not isinstance(props, dict):
                props = {}
            props.setdefault("role", "MONITOR")
            rel["properties"] = props
            rel["start"] = main_disease
            rel["repointed_from"] = start
            repointed += 1
        return repointed

    async def _rescue_orphan_diseases(
        self,
        merged: dict[str, Any],
        retriever: Any,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        model: str,
        focus_ctx: dict[str, set[str]] | None = None,
        focus_diseases: list[str] | None = None,
    ) -> int:
        """对"一条关系都没有"的疾病单独补抽一次，补到的就留下，补不到才拒。

        为什么需要：批量抽取按 4 个实体一批打包，疾病往往和它的症状/用药/检查
        不在同一批里；批内又没有对方实体，模型就不会产出边。落库阶段这类疾病会
        被判定"根未挂接"直接拒绝 —— 但那等于替模型的打包策略背锅。
        这里单独为它检索证据、单独要一次"该疾病与哪些实体有关"，能把一部分救回来。

        只保留**与该疾病真正相连**的关系；模型返回的无关节点一律丢弃，避免为了
        凑数把垃圾灌进图谱（不将就）。
        """
        from app.services.knowledge_center.normalization import matches_focus_disease

        cap = int(self._get_config("graph_orphan_rescue_max", 15))
        if cap <= 0:
            return 0
        nodes = merged.get("nodes") or []
        relationships = merged.get("relationships") or []
        connected: set[str] = set()
        for rel in relationships:
            connected.add(str(rel.get("start") or ""))
            connected.add(str(rel.get("end") or ""))
        orphans = [
            n for n in nodes
            if str(n.get("label") or "") == "Disease"
            and str(n.get("name") or "").strip()
            and str(n.get("name")) not in connected
        ]
        if focus_ctx and (focus_ctx.get("names") or focus_ctx.get("codes")):
            focused_orphans = [
                n for n in orphans
                if matches_focus_disease(
                    str(n.get("name") or ""),
                    focus_ctx,
                    code=str(
                        n.get("dict_term_code")
                        or n.get("code")
                        or (n.get("properties") or {}).get("icd10")
                        or (n.get("properties") or {}).get("code")
                        or ""
                    ),
                )
            ]
            orphans = focused_orphans
        orphans = orphans[:cap]
        if not orphans:
            return 0

        async def rescue(node: dict[str, Any]) -> dict[str, Any] | None:
            try:
                return await self._extract_graph_entity(
                    retriever, payload, node_classes, relation_templates,
                    {"label": str(node.get("label") or "Disease"), "name": str(node.get("name") or "")},
                    model,
                    focus_diseases=focus_diseases,
                )
            except Exception as exc:
                logger.warning("orphan rescue failed for %s: %s", node.get("name"), str(exc)[:120])
                return None

        results = await self._gather_bounded(
            [rescue(node) for node in orphans],
            self._get_config("llm_extract_max_concurrency", 8),
        )

        existing_nodes = {
            (str(n.get("label") or ""), str(n.get("name") or "")) for n in nodes
        }
        existing_rels = {
            (str(r.get("start") or ""), str(r.get("type") or ""), str(r.get("end") or ""))
            for r in relationships
        }
        recovered = 0
        for node, result in zip(orphans, results):
            if not isinstance(result, dict):
                continue
            name = str(node.get("name") or "")
            fresh_rels = [
                rel for rel in (result.get("relationships") or [])
                if name in (str(rel.get("start") or ""), str(rel.get("end") or ""))
            ]
            if not fresh_rels:
                continue  # 补不到就放弃，不拿无关关系凑数
            # 只并入与该疾病相连的关系，以及这些关系的端点节点
            endpoint_names = set()
            for rel in fresh_rels:
                endpoint_names.add(str(rel.get("start") or ""))
                endpoint_names.add(str(rel.get("end") or ""))
            for new_node in result.get("nodes") or []:
                key = (str(new_node.get("label") or ""), str(new_node.get("name") or ""))
                if key in existing_nodes or key[1] not in endpoint_names:
                    continue
                existing_nodes.add(key)
                nodes.append(new_node)
            accepted = 0
            for rel in fresh_rels:
                key = (str(rel.get("start") or ""), str(rel.get("type") or ""), str(rel.get("end") or ""))
                if key in existing_rels:
                    continue
                existing_rels.add(key)
                relationships.append(rel)
                accepted += 1
            if accepted:
                recovered += 1
        return recovered

    def _attribute_basis_nodes(
        self, merged: dict[str, Any], chunks: list[dict[str, Any]] | None = None
    ) -> int:
        """把没连上疾病的依据节点，按"引句 → 章节窗口"两级判据归属到疾病。

        为什么需要：候选生成器要求两端节点**同片共现**，而依据（ST 段抬高、
        肌钙蛋白…）通常写在"检查/检验"章节或**表格**里，疾病名出现在别处 ——
        实测节点召回 61%、边召回只有 33%，缺口全在这里。

        两级判据（从紧到松）：
        1. **引句归属**：依据节点自己的原文引句里只出现一个病名，且病名在依据名
           之前（防止"某病也可出现 X"这类鉴别句被误挂）。
        2. **章节窗口**：引句里没病名（表格碎片很常见）时，取该依据出现的切片，
           并**继承同章节前两片**的病名（表格片通常紧跟一句带病名的正文）。
           窗口内只命中一个病名才建边。

        只在**恰好命中一个疾病名**时建边，宁可少建也不串病。
        """
        nodes = merged.get("nodes") or []
        relationships = merged.get("relationships") or []
        diseases = [
            str(n.get("name") or "").strip()
            for n in nodes
            if str(n.get("label") or "") == "Disease" and str(n.get("name") or "").strip()
        ]
        if not diseases:
            return 0
        # 长名优先匹配，避免"心肌梗死"抢先吃掉"急性心肌梗死"
        diseases.sort(key=len, reverse=True)

        linked = {
            str(r.get("end", "")).strip()
            for r in relationships
            if str(r.get("type", "")) in self.BASIS_EDGE_TYPES.values()
        }
        existing = {
            (str(r.get("start", "")), str(r.get("type", "")), str(r.get("end", "")))
            for r in relationships
        }

        # 章节窗口：切片 i 的病名集合 = 自己出现的病名 ∪ 同章节前两片出现的病名。
        # 鉴别诊断子树切片（如 4.4.7 淀粉样变、4.4.8 法布雷病、4.4.10 线粒体疾病）排除，
        # 防止把鉴别病种的检查/检验依据误挂到主病种。
        from app.services.knowledge_center.graph_extract import classify_chunk_roles

        diff_chunks = classify_chunk_roles(chunks or [])["differential"]
        norm_disease = {d: re.sub(r"\s+", "", d) for d in diseases}
        chunk_texts: list[str] = []
        chunk_sections: list[str] = []
        for chunk in chunks or []:
            chunk_sections.append(str(chunk.get("section_title") or ""))
            chunk_texts.append(
                re.sub(
                    r"\s+", "",
                    f"{chunk.get('section_title') or ''}{chunk.get('content') or ''}",
                )
            )
        window: list[set[str]] = []
        for index, text in enumerate(chunk_texts):
            if index in diff_chunks:
                window.append(set())
                continue
            hits = {d for d, nd in norm_disease.items() if nd and nd in text}
            for back in range(max(0, index - 2), index):
                if back not in diff_chunks and chunk_sections[back] == chunk_sections[index]:
                    hits |= {d for d in window[back] if d not in hits}
            window.append(hits)

        added_ref = [0]

        def add_edge(disease: str, rel_type: str, name: str, quote: str, confidence: float, via: str) -> None:
            key = (disease, rel_type, name)
            if key in existing:
                return
            relationships.append({
                "start": disease,
                "type": rel_type,
                "end": name,
                "evidence": quote[:200],
                "confidence": confidence,
                "attributed_by": via,
            })
            existing.add(key)
            linked.add(name)
            added_ref[0] += 1

        for node in nodes:
            label = str(node.get("label") or "")
            rel_type = self.BASIS_EDGE_TYPES.get(label)
            if not rel_type:
                continue
            name = str(node.get("name") or "").strip()
            if not name or name in linked:
                continue
            props = node.get("properties") or {}
            quote = str(props.get("evidence_text") or "").strip()
            if not quote:
                info = self._graph_entity_info.get((label, name)) or {}
                quote = str(info.get("evidence") or "").strip()

            # 章节门禁：若依据节点的所有正文出现位置（或引句）均落在鉴别诊断子树内，
            # 属于他病鉴别依据（如淀粉样变尿蛋白、法布雷病 ST 压低），不归属主病种。
            key_check = re.sub(r"\s+", "", name)
            if diff_chunks and chunk_texts and key_check:
                name_locs = {idx for idx, txt in enumerate(chunk_texts) if key_check in txt}
                if name_locs and name_locs <= diff_chunks:
                    continue
            if diff_chunks and quote and chunk_texts:
                q_norm = re.sub(r"\s+", "", quote)
                q_locs = {idx for idx, txt in enumerate(chunk_texts) if q_norm and q_norm in txt}
                if q_locs and q_locs <= diff_chunks:
                    continue

            # 判据 1：引句归属
            if quote:
                hits = [d for d in diseases if d in quote]
                if len(hits) == 1:
                    disease = hits[0]
                    basis_pos = quote.find(name)
                    disease_pos = quote.find(disease)
                    if not (basis_pos >= 0 and disease_pos > basis_pos) and not (
                        basis_pos < 0 and disease_pos > 40
                    ):
                        add_edge(disease, rel_type, name, quote, 0.6, "basis_quote")
                        continue
                elif len(hits) > 1:
                    continue  # 归属不唯一，留给人工

            # 判据 2：章节窗口（表格碎片没有病名时）
            if not window:
                continue
            key = re.sub(r"\s+", "", name)
            if not key:
                continue
            candidates: set[str] = set()
            for index, text in enumerate(chunk_texts):
                if key in text:
                    candidates |= window[index]
            if len(candidates) == 1:
                disease = next(iter(candidates))
                anchor = quote or f"{disease} 相关章节中出现「{name}」"
                add_edge(disease, rel_type, name, anchor, 0.45, "section_context")
                continue

            # 判据 3（带码检验依据兜底）：LabBasis 锚上了 K_LAB_SUBITEM_DICT
            # 标准码（如 肌钙蛋白=S100423）却仍无边——检验指标多出现在
            # "监测/目标值"语境（窗口命中的是泛称或并发症），但**该指标
            # 在诊断语境确实是主疾病的判据**（cTn 对 STEMI 是定义级依据）。
            # 主疾病（出度最多的 Disease）在此文档语境下就是知识载体：
            # 挂上并标 role 待定档，逐字闸仍会把引句对不上的拦成 pending，
            # 不会带病发布。
            if label == "LabBasis":
                try:
                    from app.services.dict_matcher import get_dict_matcher

                    # 共享匹配器：原来每个无边的检验依据节点都新建 DictMatcher，
                    # 一次抽取里自动机（11 万词条，约 2.3 秒）被重建几十次。
                    matcher = get_dict_matcher(self.db)
                    dm = matcher.match_nodes(
                        [{"id": name, "label": "LabBasis", "name": name}], ""
                    ).get(name)
                    if dm is not None and getattr(dm, "matched", False) and dm.term_code:
                        main = self._main_disease_name(nodes, relationships)
                        if main:
                            anchor = quote or f"{main} 文档中出现指标「{name}」"
                            add_edge(main, rel_type, name, anchor, 0.4, "coded_lab_fallback")
                except Exception as exc:
                    logger.warning("coded lab basis fallback failed: %s", exc)
        return added_ref[0]

    @staticmethod
    def _main_disease_name(
        nodes: list[dict[str, Any]], relationships: list[dict[str, Any]]
    ) -> str:
        """主疾病 = 作为关系起点次数最多的 Disease（并列取名字更长者）。"""
        label_of = {
            str(n.get("name") or "").strip(): str(n.get("label") or "")
            for n in nodes
            if str(n.get("name") or "").strip()
        }
        out_degree: dict[str, int] = {}
        for rel in relationships:
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                out_degree[start] = out_degree.get(start, 0) + 1
        diseases = [n for n, lab in label_of.items() if lab == "Disease"]
        if not diseases:
            return ""
        return max(diseases, key=lambda d: (out_degree.get(d, 0), len(d)))

    def _existing_graph_entities(self, doc_id: str) -> set[tuple[str, str]]:
        """(label, name) pairs already persisted as 'active' for this doc.

        Only active nodes are skipped on retry: pending/rejected rows are
        re-extracted so improved gates or templates can upgrade them.
        """
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT label, name FROM kg_nodes WHERE doc_id = ? "
                "AND status = 'active'",
                (doc_id,),
            ).fetchall()
        return {(str(r["label"]), str(r["name"])) for r in rows}
