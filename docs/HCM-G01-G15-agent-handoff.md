# HCM-G01 至 G15 黄金规则执行交接书

适用仓库 ai-kg-hj，病种 I42.200，执行引擎基线版本 3。本文可单独发给执行智能体。实际改造需要同一份工作区、依赖及已授权的指南资料。文内阈值和逻辑记录现有实现，未获临床签署。

## 可直接复制的任务指令

> 在 ai-kg-hj 工作区执行本文指定的 HCM 规则任务。若未指定编号，覆盖 G01 至 G15。先核对现有未提交改动，运行只读基线审计。逐条查原文、定位抽取或匹配缺口、修改代码并补回归测试。按末尾命令完成全量测试，提交改动清单、逐条证据差异和剩余阻断。保持审核与发布限制，所有回填和生命周期测试使用独立副本。禁止伪造人工审核、修改正式业务库或自动发布。原文不足时保留阻断并明确所缺资料，继续完成其他规则。不要仅交付方案。

## 基线与分工

- 15 条都有至少一条候选。33 项检查中，19 项有候选边，6 项仅在原文分块命中，8 项没有匹配到指定模式。3 项通过现有关系检查，只有 G12 和 G14 已满足当前程序定义的送审条件。15 条均待审，已发布 0 条。
- 旧版 G01、G03、G13 在文字匹配阶段漏检。其余 9 条曾命中关键词，但仍可能有目标错误、未人工审核、未生效或部分条件缺证。不可将四类问题混为一类。
- 已完成文字归一化、目标和方向约束、逐条件检查、页面展示及 6 类专项补抽。真实分块隔离试验得到 11 条待审关系，含重复导入。正式数据库尚未回填。附表反映回填前快照。
- 建议按 G01–03、G04–07、G08–10、G11–15 分工。并行时各自使用独立工作树和数据库副本，按编号提交补丁与用例。由一个集成者统一合并共享文件、更新引擎版本并重跑全量测试。
- 先核对工作区是否包含未跟踪的 hcm_golden_rules.py、hcm_evidence.py、clinical_scope.py、GoldenRules.tsx 及测试。单独检出旧提交可能缺少这些文件。不要覆盖已有改动。

## 来源与证据判定


- A 为[《中国成人肥厚型心肌病诊断与治疗指南2023》](https://heart-valve-1311769631.cos.ap-beijing.myqcloud.com/f9c4c043bb7c9c8d78694de6c77cf7be6ead68c4.pdf)。核对本地 PDF 正文、第 14 页图 3 及第 21 页推荐表。数据库中的 951cb7、116aa0 是同一指南的两次导入。
- B 为[《肥厚型心肌病激发/负荷超声心动图临床应用指南（2024版）》](https://www.hbusqcc.com/attachment/20240920/0e/f6f0fceede41b580205e0a52cd5fd5.pdf)。使用本地 007095 原文分块，未逐页核验整份原版 PDF。
- C 为[《中国儿童肥厚型心肌病诊断的专家共识》](https://medi-guide.meditool.cn/ymtpdf/F0E9D9E8-1B8B-2730-FF30-2EA74425B9B1.pdf)。使用本地 323a2c 分块及公开版第 3 页的诊断标准。
- 下表为 PDF 页序或分块页码。跨页段落可能记在前一页。检查范围限定于这些资料，未命中不能推出其他指南或药品说明书中也不存在依据。具体边 ID、页码和阻断原因见本文末尾。


每个条件记录文档版本、页码、章节或表格行、原句、适用人群、否定词、单位、推荐等级、图谱边与审核状态。先检查原文，再查分块是否允许抽取、关系及端点状态、目标与引文是否同义、人工审核与支持度。未命中正则时需回看原页。遇到图表错序、跨行拼接、上下文矛盾时转人工复核。规则执行只允许当前已审核版本和已验证且未撤销的批次。

## 逐条执行卡

以下字段合并规则声明及关键分支依赖，按分支使用。未查可省略或传 null，禁止默认填否。布尔值使用 JSON true 或 false。数值按字段单位传递。检查声明、实际取值、前端表单及预设病例是否一致。

### HCM-G01　疑似 HCM 四类早期线索初筛入口

- **来源**　A 12–13
- **现有逻辑**　未确诊 HCM 且满足以下任一线索：(1) HCM/早发猝死家族史；(2) 不明原因晕厥或劳力性呼吸困难；(3) 胸骨左缘喷射性收缩期杂音；(4) 心电图前侧壁巨大倒置 T 波或同导联病理性 Q 波伴正向 T 波
- **涉及字段**　`confirmed_hcm`、`hcm_family_history`、`scd_family_history`、`unexplained_syncope`、`exertional_dyspnea_or_chest_pain`、`left_sternal_ejection_murmur`、`ecg_giant_inverted_t_or_q_upright_t`
- **复审结论**　原句列举家族史、症状、杂音及心电图异常。换行拆开“异常”，旧匹配漏掉。已恢复 2 条候选，未人工审核。当前具体心电图表现是筛查子集，复核时应核对是否覆盖全部入口。
- **下一步与验收**　用带换行和全半角标点的原句回归。未确诊且一项明确阳性可在单测命中，已确诊跳过，状态未知返回资料不足。核对家族史、症状和心电图各分支，避免单靠杂音边放行全部分支。

### HCM-G02　形态学诊断与 13–14 mm 家系/基因双分支核对（含儿童 Z 值分层）

- **来源**　A 2、12–13，C 2–3
- **现有逻辑**　排除继发负荷/浸润病因前提下：成人舒张末最大壁厚 ≥15 mm，或 13–14 mm 合并一级亲属家族史/致病肌小节基因阳性；儿童按 BSA 校正室壁厚度 Z 值 >2
- **涉及字段**　`age_years`、`max_lv_wall_thickness_mm`、`secondary_hypertrophy_excluded`、`hcm_family_history`、`sarcomere_pathogenic_variant`、`pediatric_wall_thickness_z_score`
- **复审结论**　成人常规和家系分支已有边。儿童 Z 值与排除负荷因素应独立取证，已补抽。成人证据不能替代儿童依据。
- **下一步与验收**　分别验证成人常规、家系或基因、儿童三条路径。对比成人与儿童年龄分界及儿童 Z 值等于 2 和大于 2，继发病因排除未知不得给肯定结论。

### HCM-G03　左室流出道梗阻血流动力学分型与激发负荷超声指征

- **来源**　A 2，B 4、11
- **现有逻辑**　静息 LVOTG ≥30 mmHg 判为静息梗阻型(oHCM)；静息 <30 且激发 ≥30 mmHg 判为隐匿梗阻型；有症状且静息 LVOTG <50 mmHg 而未做激发者推荐激发/负荷超声（≥50 mmHg 方达减容血流动力学界值）
- **涉及字段**　`resting_lvotg_mmhg`、`provoked_lvotg_mmhg`、`refractory_symptoms_on_medical_therapy`、`age_years`、`confirmed_hcm`
- **复审结论**　原文分开描述静息、负荷和检查指征。旧关键词把多个条件连在一起。补抽隐匿分型和检查条件，检查名称与压差条件分开。需区分 Valsalva 与运动负荷适用情境。
- **下一步与验收**　对静息压差 29、30、49、50 mmHg 及缺失激发结果做边界测试。隐匿梗阻需能追溯到静息和激发两项。验证药物效果条件留在引文中且检查名称可入库。

### HCM-G04　心脏淀粉样变（ATTR-CM / AL-CM）多维红旗征筛查

- **来源**　A 5、11
- **现有逻辑**　左室壁增厚 ≥12 mm 合并任一红旗征：肢体导联低电压/电压-质量不匹配、双房大伴心包积液或颗粒回声、双侧腕管综合征/神经病变、肌钙蛋白持续轻度升高、超声纵向应变心尖保留征
- **涉及字段**　`max_lv_wall_thickness_mm`、`ecg_limb_low_voltage_or_mismatch`、`biatrial_enlargement_pericardial_effusion`、`carpal_tunnel_or_neuropathy`、`persistent_mild_troponin_elevation`、`echo_apical_sparing`、`age_years`
- **复审结论**　低电压与心室壁增厚的组合有对应鉴别边。原规则额外设置的 12 mm 入口及所有心外线索未获得完整支持。单独的检查名称不能代表诊断组合。
- **下一步与验收**　定位 12 mm 和每项红旗征的独立依据，区分鉴别线索与确诊。只命中免疫固定电泳名称不得放行，未补齐前保留阻断。

### HCM-G05　法布雷病（Fabry）红旗征与性别分层靶向检验

- **来源**　A 5、11
- **现有逻辑**　左室肥厚 ≥12 mm 合并短 PR 间期(<120 ms 不伴预激)/传导阻滞，或合并蛋白尿/肾衰/少汗/肢端灼痛/血管角质瘤等心外红旗征
- **涉及字段**　`sex`、`max_lv_wall_thickness_mm`、`short_pr_without_preexcitation`、`fabry_extracardiac_red_flags`
- **复审结论**　法布里与法布雷、PR 缩短与短 PR 归一后找到鉴别边。原规则的 12 mm 和具体 PR 数值仍需依据。
- **下一步与验收**　验证法布里和法布雷、短 PR 和 PR 间期缩短同义匹配。核对 12 mm、PR 数值及性别分支。糖原贮积病共现句不得跨目标绑定。

### HCM-G06　糖原贮积与代谢心肌病（Danon 病 / PRKAG2 综合征）红旗征筛查

- **来源**　A 5、12
- **现有逻辑**　左室壁显著增厚（≥15 mm）合并心室预激波（WPW）或同时伴血清肌酸激酶(CK)/转氨酶升高、骨骼肌无力或智力受累
- **涉及字段**　`max_lv_wall_thickness_mm`、`ventricular_preexcitation_wpw`、`marked_ck_or_transaminase_elevation`、`young_population_confirmed`
- **复审结论**　预激、骨骼肌病和 Danon 相关内容有候选。未证明原规则的 15 mm 是必要入口，避免从一般 HCM 诊断阈值推导。
- **下一步与验收**　分开核对糖原贮积病和 Danon 表现。青年人群未知应返回资料不足。不能移用成人 HCM 的 15 mm 诊断阈值当成鉴别入口。

### HCM-G07　高血压性心脏肥厚与 HCM 共病重叠纵向鉴别

- **来源**　A 10
- **现有逻辑**　成人室壁厚度 13–15 mm + 长期高血压病史 + 对称性肥厚（室间隔/左室游离壁厚度比 <1.3）
- **涉及字段**　`max_lv_wall_thickness_mm`、`long_standing_hypertension`、`symmetric_lvh_ivs_free_wall_lt_1_3`、`age_years`
- **复审结论**　原文比较室间隔与游离壁，描述常见厚度上限。修正后壁字段及代码上限 16 与规则 15 不一致的问题。13 mm 下限未证实。剔除只命中复查周期的无关边。
- **下一步与验收**　验证 15 与 16 mm 的代码边界、游离壁与后壁字段不可互换。补查 13 mm 下限，只有随访周期的关系不得绑定。

### HCM-G08　ICD 二级预防强指征核查

- **来源**　A 13、21
- **现有逻辑**　确诊 HCM 且既往发生过心脏骤停复苏、室颤（VF）或导致意识丧失/血流动力学不稳定的持续性室速（VT）
- **涉及字段**　`confirmed_hcm`、`prior_arrest_vf_unstable_sustained_vt`、`age_years`
- **复审结论**　已有候选。旧输入把所有持续性室速归为一类。改为明确意识丧失或血流动力学不稳定的持续性室速，避免扩大触发范围。
- **下一步与验收**　拆测骤停、室颤、伴意识丧失或血流动力学不稳定的持续性室速。仅有笼统室速史时不得按阳性导入，二级预防分支与一级预防互斥。

### HCM-G09　成人 SCD 一级预防五大主要高危因素与 CMR/Holter 修饰因子分层

- **来源**　A 14 图 3、21 推荐表
- **现有逻辑**　五大主要高危因素（最大壁厚 ≥30 mm、一级亲属≤50岁时发生HCM相关或疑似相关猝死、近期疑似心律失常性晕厥、左室心尖室壁瘤、终末期 LVEF <50%）命中 ≥1 项为Ⅱa 类 ICD 指征；无主要因素但合并 NSVT 或 CMR 广泛 LGE ≥15% 为Ⅱb 类修饰评估
- **涉及字段**　`age_years`、`confirmed_hcm`、`prior_arrest_vf_unstable_sustained_vt`、`max_lv_wall_thickness_mm`、`hcm_scd_first_degree_le50`、`recent_arrhythmic_syncope`、`lv_apical_aneurysm`、`lvef_percent`、`holter_nsvt`、`cmr_lge_percent`
- **复审结论**　旧边多为孤立危险因素，缺少同一行推荐等级。补抽表格行。亲属年龄和死因、疑似心律失常性晕厥分别输入。主要因素未知时不能直接判为仅修饰因素。
- **下一步与验收**　按第 21 页逐行保留主因素、修饰因素和各自等级。普通家族史、非特异晕厥不能代替专用输入。主要因素未查全且只有修饰因素时必须返回资料不足。

### HCM-G10　ESC HCM Risk-SCD 5 年猝死风险定量计算模型

- **来源**　A 13–14、21
- **现有逻辑**　代入年龄、MWT、左房内径、最大 LVOTG、SCD 家族史、NSVT、近6个月不明原因晕厥计算 5 年 SCD 风险：<4% 低危，4%–<6% 中危（Ⅱb 类可考虑 ICD），≥6% 高危（Ⅱa 类应考虑 ICD）
- **涉及字段**　`age_years`、`max_lv_wall_thickness_mm`、`left_atrial_diameter_mm`、`resting_lvotg_mmhg`、`scd_family_history`、`holter_nsvt`、`unexplained_syncope_6m`、`prior_septal_reduction_therapy`、`prior_arrest_vf_unstable_sustained_vt`、`provoked_lvotg_mmhg`、`confirmed_hcm`
- **复审结论**　逐项核对图 3 公式，包括壁厚二次项及各系数。原文在待复核版面，模型名称不能替代公式。评分使用近 6 个月晕厥字段；按未舍入概率分层。公式仍待版面复核。
- **下一步与验收**　人工核对图 3 的系数、正负号、壁厚平方项、基线生存率、单位和适用范围。先验证版面，再验证独立算例及 4%、6% 两侧未舍入值。一般晕厥不能代替近 6 个月记录。

### HCM-G11　梗阻性 HCM 扩血管药与地高辛/大剂量利尿剂处方强拦截

- **来源**　A 15–16
- **现有逻辑**　存在静息或激发流出道梗阻（最大 LVOTG ≥30 mmHg）且非终末期 HFrEF（LVEF ≥50%），处方中含二氢吡啶类 CCB、硝酸酯类、ACEI/ARB、地高辛或大剂量利尿剂
- **涉及字段**　`resting_lvotg_mmhg`、`lvef_percent`、`active_vasodilator_or_digoxin_order`、`provoked_lvotg_mmhg`、`age_years`、`confirmed_hcm`
- **复审结论**　5 条用药边通过关系检查。未匹配能支持整个硝酸酯及射血分数限制的同情境引文，保留阻断。
- **下一步与验收**　分别查找硝酸酯和射血分数条件的同情境依据。将合并医嘱字段拆成可追溯药物及剂量，验证非梗阻情境和缺失射血分数不会误拦。证据缺失时保持阻断。

### HCM-G12　极重度流出道梗阻伴低血压或静息严重呼吸困难的维拉帕米风险核查

- **来源**　A 16
- **现有逻辑**　静息 LVOTG >100 mmHg 且伴低血压或静息严重呼吸困难，医嘱拟用或在用维拉帕米
- **涉及字段**　`resting_lvotg_mmhg`、`hypotension_or_resting_severe_dyspnea`、`active_verapamil_order`、`age_years`、`confirmed_hcm`
- **复审结论**　排除旧版误绑的苯肾上腺素，仅保留维拉帕米风险关系。统一标题和执行条件，处置提示保留原文风险强度。可送审。
- **下一步与验收**　检查压差等于与超过 100 mmHg、症状真值及未知值的组合。苯肾上腺素和正向推荐边均不得绑定，核对标题与执行逻辑一致。

### HCM-G13　HCM 合并临床房颤强制抗凝闭环核查（豁免 CHA₂DS₂-VASc 评分限制）

- **来源**　A 19
- **现有逻辑**　确诊 HCM + 合并临床心房颤动 + 当前无有效抗凝医嘱 + 无明确出血禁忌证（不论 CHA₂DS₂-VASc 评分高低）
- **涉及字段**　`confirmed_hcm`、`clinical_atrial_fibrillation`、`active_anticoagulation_order`、`anticoagulation_contraindicated`、`age_years`
- **复审结论**　评分名称前存在换行，药名与一线选择之间有英文插入。按临床房颤和抗凝上下文检索到 2 条待审关系，排除亚临床房颤及妊娠专用语境。
- **下一步与验收**　排除亚临床房颤、妊娠专用和单一亚型的证据泛化。验证临床房颤、当前抗凝、禁忌证三项组合，未知禁忌不得当作无禁忌。

### HCM-G14　HCM 合并临床房颤的普罗帕酮处方核查

- **来源**　A 20
- **现有逻辑**　确诊 HCM 合并临床房颤且医嘱拟用或在用盐酸普罗帕酮（心律平）
- **涉及字段**　`confirmed_hcm`、`active_propafenone_order`、`clinical_atrial_fibrillation`、`age_years`
- **复审结论**　原文处于房颤节律控制段。新增临床房颤前置条件，限定具体药品，未扩展到整个 IC 类。可送审。
- **下一步与验收**　仅核查临床房颤情境下的普罗帕酮。无房颤、房颤未知及其他 IC 类药物不得触发相同强度提示。检查 required_inputs 与代码一致。

### HCM-G15　心肌肌球蛋白抑制剂（玛伐凯泰 Mavacamten）LVEF<50% 停药与监测闭环

- **来源**　B 10、12
- **现有逻辑**　(1) 拟启动时 LVEF <55% 禁止启动；(2) 用药期任意复查 LVEF <50% 必须立即暂停给药；(3) 联用强效 CYP2C19 或中强效 CYP3A4 抑制剂触发禁忌/减量拦截；(4) 初始期 >4 周或维持期 >12 周未复查超声触发闭环提醒
- **涉及字段**　`mavacamten_status`、`lvef_percent`、`cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor`、`weeks_since_last_echo`、`symptomatic_obstructive_hcm`、`age_years`、`confirmed_hcm`
- **复审结论**　原文支持初始期和维持期监测。没有匹配能证明启停阈值及 CYP 相互作用分支的资料。两项均独立阻断，需核对适用药品说明书。
- **下一步与验收**　将监测、启动、暂停、相互作用分开取证。先明确适用地区和说明书版本，记录剂量、治疗阶段和联用条件。仅有监测周期不能通过其余条件，不能凭其他地区标签补齐。

## 工程入口

|工作|仓库相对路径或函数|
|---|---|
|条件、目标匹配、补抽|backend/app/services/hcm_evidence.py 的 CLAIMS、audit、SUPPLEMENT、supplement_graph|
|语义投影、持久化|backend/app/services/knowledge_center/graph_semantic_extract.py 和 graph_persist.py|
|复核标记及证据检查|backend/app/services/recommendation_evidence.py、clinical_support.py|
|输入、逻辑、证据绑定与版本|backend/app/services/hcm_golden_rules.py 的 CLINICAL_INPUT_FIELDS、HCM_GOLDEN_RULE_SPECS、evaluate_single_golden_rule、bind_and_persist_hcm_golden_rules、pathway_releases|
|服务与发布|backend/app/api/knowledge/hcm_lab.py、backend/app/services/publish_service.py|
|页面|frontend/src/pages/hcm/GoldenRules.tsx|
|回归用例|backend/tests/test_hcm_evidence.py、test_hcm_clinical_upgrade.py、test_publish_pipeline.py、test_clinical_support.py|

修改判定逻辑时更新 ENGINE_VERSION，重新生成证据版本。旧审核不得沿用。不要用补抽结果单独替换整篇文档图谱。检查多个来源合并、重复执行、已拒绝关系、人工锁定以及来源快照一致性。单元测试可以直接调用纯函数，发布状态必须另走接口和批次测试。

## 复现命令

从仓库根目录开始。审计脚本默认对 backend/data/sqlite/zoe_cdss_knowledge.db 做只读备份，输出写到临时目录。若团队使用另一份授权快照，给脚本传入 --database 参数。不要直接执行升级脚本修改原库。

```bash
git status --short
RUN_DIR=$(mktemp -d)
cd backend
.venv/bin/python scripts/audit_hcm_evidence.py > "$RUN_DIR/before.md"
.venv/bin/python -m pytest -q tests/test_hcm_evidence.py tests/test_hcm_clinical_upgrade.py tests/test_publish_pipeline.py tests/test_clinical_support.py
# 完成指定改造后复测
.venv/bin/python scripts/audit_hcm_evidence.py > "$RUN_DIR/after.md"
diff -u "$RUN_DIR/before.md" "$RUN_DIR/after.md"
.venv/bin/python -m pytest -q -rs --disable-warnings
cd ../frontend
npm test
npm run build
cd ..
git diff --check
```

diff 返回 1 表示有差异，需逐项解释。先在 backend/tests/test_parse_guideline_gold.py 核实 PDF 指纹。在 backend 目录，原件齐全时用以下命令补跑全部真实 PDF 测试。

```bash
RUN_GUIDELINE_GOLD=1 .venv/bin/python -m pytest -q tests/test_parse_guideline_gold.py
```

上轮默认套件 1,353 项通过，43 个子测试通过，7 项 PDF 用例跳过。已单独补跑 4 项。pressure、thickness、thickness-scan 缺两份指定原件。前端 93 项通过，生产构建成功。不得将跳过项计入通过。未做真实医院 Oracle、CDSS 或在线大模型验证。

## 交付与验收

1. 每条至少覆盖正例、反例、缺失、边界或不适用；单独测错误目标、错误极性、待审和失效证据。更改匹配器时验证旧版误匹配不会恢复。
2. 在临时库验证未审核、仅审核未发布、已验证、停用、撤销、重新审核未重发、证据改变等状态。只有允许执行的当前版本可以产生处置结果。
3. 对每条提交一行结果。缺少依据时保留阻断，记录需要的原件及责任方。待审和可发布分开计数。附完整测试摘要、失败日志及变更文件，不提交真实患者信息、密钥或业务库。
4. 汇总时使用下表。证据缺失可以作为已定位问题交付，不得标成临床验证通过。

|编号|原文版本与页码|条件及证据 ID|根因|改造文件|正反例和边界|剩余阻断|当前状态|
|---|---|---|---|---|---|---|---|
|HCM-Gxx|待填|待填|待填|待填|待填|待填|待填|

## 附录　33 项证据快照

同一指南重复上传会产生多个页码线索。原文检索线索不等于审核通过。已核验仅表示候选关系满足程序检查。

|规则|条件|原文线索（文档尾号和页码）|图谱目标、边 ID 和状态|
|---|---|---|---|
|HCM-G01|初筛入口|951cb7 p.12、951cb7 p.13 待复核、116aa0 p.12、116aa0 p.13 待复核|心电图异常 `kg_rel_2fb781a645e4` 未人工审核<br>收缩期喷射性杂音 `kg_rel_60657f5875bc` 未人工审核|
|HCM-G02|成人壁厚|007095 p.2、951cb7 p.2、951cb7 p.12、116aa0 p.2、116aa0 p.12|左心室舒张末期任意部位室壁厚度≥15mm `kg_rel_0093b3d793cc` 关系或端点未生效<br>左心室舒张末任意节段室壁厚度≥15mm `kg_rel_4a89aae5ab66` 未人工审核<br>左心室壁增厚 `kg_rel_952058549a8f` 未人工审核<br>左心室壁厚度≥13mm `kg_rel_bda163af958a` 关系或端点未生效|
|HCM-G02|家系或基因|007095 p.2、951cb7 p.2、951cb7 p.12、116aa0 p.2、116aa0 p.12|左心室舒张末期任意部位室壁厚度≥15mm `kg_rel_0093b3d793cc` 关系或端点未生效<br>室壁厚度13~14mm `kg_rel_1377e45c3b8b` 未人工审核<br>左心室壁厚度≥13mm `kg_rel_bda163af958a` 关系或端点未生效|
|HCM-G02|儿童标准|323a2c p.2、323a2c p.3、323a2c p.3 待复核|无候选关系|
|HCM-G03|静息梗阻|007095 p.4、951cb7 p.2、116aa0 p.2|静息状态时最大LVOTG≥30mmHg `kg_rel_5cce764dee0b` 未人工审核<br>左心室流出道梗阻 `kg_rel_7ada376df913` 未人工审核|
|HCM-G03|隐匿梗阻|007095 p.4、951cb7 p.2、116aa0 p.2|无候选关系|
|HCM-G03|激发检查|007095 p.2、007095 p.4 待复核、007095 p.11|无候选关系|
|HCM-G04|淀粉样变鉴别|951cb7 p.5、116aa0 p.5|心脏淀粉样变性 `kg_rel_85cc24395834` 未人工审核|
|HCM-G04|淀粉样变筛查12 mm界限|未匹配|无候选关系|
|HCM-G05|法布雷病鉴别|951cb7 p.5、951cb7 p.11、116aa0 p.5、116aa0 p.11|法布里病 `kg_rel_54ea94ee7759` 未人工审核|
|HCM-G05|法布雷筛查12 mm界限|未匹配|无候选关系|
|HCM-G06|糖原贮积病|951cb7 p.5、116aa0 p.5|糖原贮积病 `kg_rel_7bbe5b582cc2` 未人工审核|
|HCM-G06|Danon表现|951cb7 p.11、116aa0 p.11|Danon病 `kg_rel_ad17f9f00a55` 未人工审核|
|HCM-G06|糖原贮积病筛查15 mm界限|未匹配|无候选关系|
|HCM-G07|高血压鉴别|951cb7 p.10、116aa0 p.10|高血压 `kg_rel_9be828507f54` 未人工审核|
|HCM-G07|高血压鉴别13 mm下限|未匹配|无候选关系|
|HCM-G08|二级预防|951cb7 p.13、951cb7 p.21、116aa0 p.13、116aa0 p.21|植入型心律转复除颤器 `kg_rel_869a64a75c6c` 关系或端点未生效<br>SCD二级预防 `kg_rel_e062ff4c1866` 未人工审核|
|HCM-G09|主要危险因素|951cb7 p.13、951cb7 p.21、116aa0 p.13、116aa0 p.21|左心室壁最大厚度≥30mm `kg_rel_cdd4b67c732a` 未人工审核|
|HCM-G09|风险修饰|951cb7 p.6、951cb7 p.13、951cb7 p.14 待复核、951cb7 p.21、116aa0 p.6|广泛LGE `kg_rel_b736f2ae1419` 未人工审核|
|HCM-G09|ICD主要因素与等级|951cb7 p.21、116aa0 p.21|无候选关系|
|HCM-G09|ICD修饰因素与等级|951cb7 p.21、116aa0 p.21|无候选关系|
|HCM-G10|模型适用范围|951cb7 p.13、116aa0 p.13|HCM Risk-SCD `kg_rel_a9f7134ae196` 未人工审核|
|HCM-G10|模型系数|951cb7 p.14 待复核、116aa0 p.14 待复核|无候选关系|
|HCM-G11|梗阻用药风险|951cb7 p.15、951cb7 p.16 待复核、116aa0 p.15、116aa0 p.16 待复核|血管紧张素Ⅱ受体拮抗剂 `kg_rel_0795cc6932c9` 已核验<br>二氢吡啶钙拮抗剂 `kg_rel_131d06ddbba1` 已核验<br>利尿剂 `kg_rel_22ce6fd583d5` 已核验<br>血管紧张素转化酶抑制剂 `kg_rel_58e0d07ef4a0` 已核验<br>地高辛片 `kg_rel_75945a8adcaf` 已核验|
|HCM-G11|梗阻时硝酸酯限制|未匹配|无候选关系|
|HCM-G11|用药限制的射血分数条件|未匹配|无候选关系|
|HCM-G12|维拉帕米风险|951cb7 p.15、116aa0 p.15|盐酸维拉帕米片 `kg_rel_90a68b149770` 已核验|
|HCM-G13|临床房颤抗凝|951cb7 p.19、116aa0 p.19|合并房颤抗凝治疗 `kg_rel_0e3fe8579b15` 关系或端点未生效<br>直接口服抗凝剂 `kg_rel_77d532a50758` 关系或端点未生效|
|HCM-G14|普罗帕酮风险|951cb7 p.20、116aa0 p.20|盐酸普罗帕酮 `kg_rel_b2302186d23f` 已核验|
|HCM-G15|初始期监测|007095 p.10、007095 p.12|CMI初始治疗阶段超声监测 `kg_rel_76f7f9646e28` 未人工审核<br>玛伐凯泰初始治疗每4周超声心动图 `kg_rel_f351ee3422f0` 未人工审核|
|HCM-G15|维持期监测|007095 p.10、007095 p.12|玛伐凯泰维持阶段每12周超声心动图 `kg_rel_64356b442847` 未人工审核<br>药物维持阶段超声监测 `kg_rel_c5a40b48b3c1` 未人工审核|
|HCM-G15|启动与暂停|未匹配|无候选关系|
|HCM-G15|相互作用|未匹配|无候选关系|
