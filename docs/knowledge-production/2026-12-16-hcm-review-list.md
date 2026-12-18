# HCM 数据复核清单

2026-12-16 本地快照。与[质量报告](2026-12-16-hcm-quality-review.md)配套。表中标记用于分派复核，未标记的记录仍可能存在语义问题。

下列规则和标准在原库均待审。“自动通过”仅表示在新副本依次调用两类 auto_confirm 的结果，未执行同步或重新生成。试算采用库存样例。空输入、全部不可用、逐个单项输入均未触发。

## 全部 20 条规则

| ID | 目标 / 人群 | 条件项 | 样例触发 | 自动确认结果或拦截原因 | 复核重点 |
|---|---|---|---|---|---|
| kgrule_7b8384d68635 | 疑似 / 未标 | 左心室壁增厚、SAM征、左心室流出道梗阻 | 是 | 复杂逻辑 | 去掉首项仍触发。缺人群 |
| kgrule_84930673197d | 疑似 / 未标 | 左心室壁增厚、钆对比剂延迟强化、T波深倒置 | 是 | 复杂逻辑 | 去掉首项仍触发。成人与儿童标准混用 |
| kgrule_dc49419dfe8b | 疑似 / 未标 | 左心室壁增厚、乏力 | 是 | 组合未证实 | 与 de5b 条件重叠。缺人群 |
| kgrule_620e27dd6e91 | 嗜铬细胞瘤 | 左心室增大、室壁运动异常、血压升高 | 是 | 自动通过 | 心腔扩大被细化为左心室增大 |
| kgrule_b4a4c9129a5b | 肢端肥大症 | 左心室对称性肥厚、左心室增大、左心室收缩功能障碍、生长激素 | 是 | 自动通过 | 心腔扩张被细化为左心室增大 |
| kgrule_48447f208aaa | 疑似 / adult | 左心室壁增厚、室间隔肥厚、SAM征 | 是 | 复杂逻辑 | 组内或、组间且，需核组合证据 |
| kgrule_568e20d90715 | 疑似 / adult | 左心室壁增厚、左心室流出道梗阻、钆对比剂延迟强化 | 是 | 复杂逻辑 | 去掉首项仍触发 |
| kgrule_de5b538efc8b | 疑似 / adult | 左心室壁增厚、乏力 | 是 | 组合未证实 | 与 dc49 条件重叠 |
| kgrule_dfb1b2db11e5 | Danon病 | 左心室对称性肥厚、左心室壁增厚、预激综合征、肌酸激酶、发育迟缓 | 是 | 分散证据 | 逐项核实原文及适用人群 |
| kgrule_56cbdbe0db17 | 主动脉瓣狭窄 | 左心室壁增厚 | 否 | 单项鉴别 | 待补独立依据 |
| kgrule_dfaa5913e23a | 先天性主动脉瓣下隔膜 | 左心室对称性肥厚 | 否 | 单项鉴别 | 待补独立依据 |
| kgrule_ce84f3e4297a | 冠状动脉粥样硬化性心脏病 | 心肌灌注缺损 | 否 | 单项鉴别 | 引文说阴性预测价值，需核方向 |
| kgrule_8f8d1adf5343 | 心脏淀粉样变性 | 肢体导联低电压、左心室对称性肥厚、心肌颗粒状回声、心包积液、左心室射血分数降低、周围神经病变、尿蛋白、KAPPA轻链 | 是 | 分散证据 | 与淀粉样变证据重合 |
| kgrule_923418080493 | 法布里病 | 向心性肥厚、短PR间期、QRS时限延长、右束支阻滞、R波电压≥1.1 mV、下壁导联ST段压低、心室预激 | 是 | 分散证据 | 逐项核实原文及适用人群 |
| kgrule_723e1afe1ca7 | 淀粉样变 | 左心室对称性肥厚、心电图低电压、肢体导联低电压、心肌颗粒状回声、心包积液、左心室舒张功能障碍、左心室射血分数降低、周围神经病变 | 是 | 分散证据 | 与心脏淀粉样变性证据重合 |
| kgrule_20c97f280c6f | 糖原贮积病 | 左心室对称性肥厚、预激综合征、左心室高电压、左心室增大、肌酸激酶、发育迟缓 | 是 | 分散证据 | 核对 Danon 病子段归属 |
| kgrule_15daad86f3a7 | 线粒体脑肌病 | 左心室射血分数降低、心室预激 | 是 | 自动通过 | 复核疾病上位名与目标码的粒度 |
| kgrule_cfdebae87e27 | 糖尿病性心肌病 | 左心室收缩功能障碍、左心室射血分数降低 | 是 | 分散证据 | 同一短语拆成两项 |
| kgrule_0e1a2d562c4f | 血色病 | 转铁蛋白、肢体导联低电压、左心室增大、左心室收缩功能障碍、皮肤色素沉着 | 是 | 分散证据 | 饱和度被映射为转铁蛋白 |
| kgrule_59de69dc9d65 | 高血压 | 左心室对称性肥厚、左心室壁增厚 | 是 | 自动通过 | 复核描述性阈值的触发用途 |

## 全部 23 条依据标准

| ID | 项目 | 文献 / 人群 | 当前判断 | 副本自动通过 | 复核重点 |
|---|---|---|---|---|---|
| bstd_58e74897dd31 | T波深倒置 | 成人 / child | POS | 是 | 当前关系无该文献来源 |
| bstd_ee6cf659d5e4 | 心室壁瘤 | 成人 / 未标 | POS | 是 | 来源关系不存在 |
| bstd_24c5d45b910b | 钆对比剂延迟强化 | 成人 / adult | POS | 是 | 核实原文用途 |
| bstd_ea5a59f2dc08 | T波倒置 | 成人 / adult | POS | 是 | 核实原文用途 |
| bstd_5e391d316035 | 左心房增大 | 成人 / adult | ratio | 否 | 派生量需上下文、归属待核 |
| bstd_448ac07d4ece | 室间隔肥厚 | 儿童 / child | ratio | 否 | 派生量需上下文 |
| bstd_3837b670ab34 | 肌钙蛋白 | 成人 / adult | HIGH | 是 | 核实原文用途 |
| bstd_9e59bcd5d3f3 | 右心室流出道梗阻 | 成人 / adult | >=16.0mmHg | 是 | 核实原文用途 |
| bstd_657202a9fef0 | 左心室收缩功能障碍 | 成人 / adult | <50.0% | 是 | 核实原文用途 |
| bstd_99508cac9724 | 左心室流出道梗阻 | 成人 / adult | >=30.0mmHg | 是 | 核实原文用途 |
| bstd_c0db36ebeee8 | 左心室壁增厚 | 成人 / adult | >=15.0mm | 是 | 核实原文用途 |
| bstd_051ec8df3dd0 | N端-B型钠尿肽前体 | 成人 / adult | HIGH | 否 | 归属待核 |
| bstd_1c82ac08e88a | 肾小球滤过率 | 成人 / adult | LOW | 是 | 核实原文用途 |
| bstd_0e75727ddc5e | SAM征 | 成人 / adult | POS | 是 | 核实原文用途 |
| bstd_992e0c8c5625 | 左心室增大 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_a806b03f4073 | 病理性Q波 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_ef70990a3e96 | 异常P波 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_bd96900a58f1 | ST-T改变 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_4c0aa9087a13 | 电轴左偏 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_245fe4c877ad | 钆对比剂延迟强化 | 儿童 / child | POS | 是 | 核实原文用途 |
| bstd_ecd640e1b413 | 室间隔肥厚 | 成人 / adult | POS | 是 | 核实原文用途 |
| bstd_2665c69911d8 | 左心室壁增厚 | 儿童 / child | z_score | 否 | 派生量需上下文 |
| bstd_b28f4d8f17da | SAM征 | 儿童 / child | POS | 是 | 核实原文用途 |

## 节点分类汇总

| 类别 | 总数 | 生效 | 无编码标记 | 低填充 | 空属性 | 未编码节点名称 |
|---|---|---|---|---|---|---|
| AdverseReaction | 5 | 1 | 0 | 5 | 0 | — |
| Alias | 1 | 1 | 0 | 0 | 0 | — |
| AssessmentScale | 3 | 3 | 0 | 0 | 0 | — |
| CLINICAL_GUIDELINES | 3 | 3 | 0 | 3 | 0 | — |
| Check | 50 | 27 | 44 | 0 | 0 | 超声心动图、心脏磁共振成像、激发/负荷超声心动图、Valsalva激发试验、蹲起激发试验、运动负荷试验、多巴酚丁胺负荷试验、亚硝酸异戊脂吸入药物负荷试验、运动负荷超声心动图、踏车运动试验、亚硝酸异戊酯负荷试验、亚硝酸异戊酯吸入负荷超声心动图、静息及激发/负荷超声心动图、胸部X线检查、心导管和造影检查、核素心肌扫描、心脏CT检查、心内膜心肌活检、血常规和血生化检查、24~48小时动态心电图监测、有创电生理检查、药物激发试验、经胸超声心动图、经胸二维超声心动图和多普勒超声心动图、二维超声心动图短轴观、二维和多普勒超声心动图、静脉注射超声造影剂左心室腔增强显像、经冠状动脉超声心动图声学造影、经食管超声心动图、核素心肌血流定量技术、99Tcm-PYP显像、冠状动脉计算机断层血管成像/冠状动脉造影、左心室造影、HCM基因检测、超声心动图斑点追踪技术、心肌声学造影、24~48小时动态心电图、睡眠呼吸监测、胎儿超声心动图、B型利钠肽或N端-B型利钠肽前体检测、生长激素及生长因子水平检测、α-半乳糖苷酶A活性检测、心电图、12导联心电图 |
| Complication | 19 | 19 | 10 | 0 | 0 | 血栓栓塞、HCM终末期、限制型表现、运动相关肺动脉高压、心尖室壁瘤、心肌纤维化、继发性左心房扩大、左心室心尖室壁瘤、射血分数保留的心衰、左心房扩大 |
| Disease | 17 | 17 | 0 | 0 | 0 | — |
| DosageRegimen | 6 | 5 | 0 | 2 | 0 | — |
| Drug | 38 | 7 | 16 | 38 | 0 | 强心药、血管扩张剂、β受体阻滞剂、玛伐凯泰、利尿剂、血管扩张性药物、抗凝药物、苯肾上腺素、二氢吡啶钙拮抗剂、血管紧张素转化酶抑制剂、血管紧张素Ⅱ受体拮抗剂、ARNI、醛固酮受体拮抗剂、直接口服抗凝剂、维生素K拮抗剂、非二氢吡啶类钙拮抗剂 |
| ExamBasis | 17 | 15 | 0 | 0 | 0 | — |
| Imageology | 18 | 11 | 0 | 0 | 0 | — |
| LabBasis | 5 | 3 | 1 | 0 | 0 | 异常血压反应 |
| LabCheck | 17 | 10 | 14 | 17 | 0 | 家系特异性基因变异检测、基因变异检测、N末端B型利钠肽原、估算肾小球滤过率、全外显子组测序、多基因深度靶向测序、Sanger法一代测序、生长激素及生长因子水平、α-半乳糖苷酶A活性、B型利钠肽、N端-B型利钠肽前体、基质金属蛋白酶、免疫固定电泳、LAMDA轻链 |
| Operation | 9 | 0 | 8 | 9 | 0 | 经皮室间隔心肌消融术、二尖瓣手术、冠状动脉血运重建治疗、心肌桥切开或冠状动脉旁路移植术、房颤迷宫手术、乳头肌部分切除术、导管消融术、二尖瓣换瓣治疗 |
| PopulationStratum | 17 | 9 | 0 | 0 | 17 | — |
| RehabPrescription | 16 | 13 | 0 | 0 | 0 | — |
| Symptom | 24 | 24 | 9 | 20 | 0 | 颜面潮红、活动能力下降、面容畸形、肝脏肿大、心尖搏动横向移位、收缩期喷射性杂音、二尖瓣关闭不全心尖部全收缩期杂音、S3奔马律、严重胸痛 |
| TREATMENT_MANAGEMENT | 49 | 46 | 0 | 0 | 0 | — |
| TREATMENT_PALN | 35 | 15 | 0 | 0 | 0 | — |
| Treatment | 5 | 1 | 3 | 5 | 0 | 双腔起搏器、心脏复律、电复律或电除颤 |

## 需要按来源核对的生效节点

| 节点 ID | 名称 | 核对原因 |
|---|---|---|
| kg_node_2fe509bb5a1a | 晕厥 | 多来源字段差异 bodySystem |
| kg_node_f80aa15f1c5f | 心绞痛 | 多来源字段差异 clinicalManifestation |
| kg_node_6179b1940be3 | 心力衰竭 | 多来源字段差异 typicalManifestation |
| kg_node_3157ed59baf9 | 每1~2年重新评估基因变异致病性 | 主引文缺切片坐标 |
| kg_node_af3587909b42 | 携带≥2个肌小节致病基因变异患者密切随访 | 主引文缺切片坐标 |
| kg_node_81366d2d425f | 出现多种并发症的HCM患者 | 孤立 |

## 当前生效的检查和检验推荐

| 关系 ID | 终点 | 主来源 / PDF 页 | 引文摘录，截至 80 字 | 入 HCM 同步候选 |
|---|---|---|---|---|
| kg_rel_fb646562eb48 | 多巴酚丁胺负荷试验 | 负荷 / 3 | 由于多巴酚丁胺负荷试验在正常人群中可诱发LVOTG增高,对左心室流出道梗阻的诊断缺乏特异性,因而不推荐利用多巴酚丁胺进行HCM患者的激发试验 | 是 |
| kg_rel_4abc30487e78 | 亚硝酸异戊脂吸入药物负荷试验 | 负荷 / 3 | 对于无法进行简易激发运动负荷试验的HCM患者,或上述负荷试验结果不理想的HCM患者,可进行亚硝酸异戊脂吸入的药物负荷试验。 | 是 |
| kg_rel_720ac96b55c2 | 踏车运动试验 | 负荷 / 8 | 踏车运动过程中,健康人心率增加2~3倍,心肌收缩力增加3~4倍,动脉收缩压增加≥50%,正性变时变力效应将诱发HCM患者左心室流出道梗阻。 | 是 |
| kg_rel_ddda77dd0396 | 亚硝酸异戊酯负荷试验 | 负荷 / 9 | 在Valsalva激发或运动负荷试验阴性时,可进行吸入亚硝酸异戊脂负荷试验。 | 是 |
| kg_rel_841f4cc4ccd6 | 亚硝酸异戊酯吸入负荷超声心动图 | 负荷 / 12 | 在Valsalva激发或运动负荷试验阴性或未达到目标状态时,不推荐多巴酚丁胺负荷试验,可行亚硝酸异戊酯吸入负荷超声心动图(Ⅱb,C) | 是 |
| kg_rel_584aea300b69 | 静息及激发/负荷超声心动图 | 负荷 / 12 | 行室间隔减容术的HCM患者,推荐术后3~6个月行静息及激发/负荷超声心动图检查评估是否仍存在左心室流出道梗阻(Ⅰ,B)。 | 是 |
| kg_rel_8fa297a83365 | 胸部X线检查 | 儿童 / 3 | HCM 患儿胸部X线检查可见左心室增大，但亦可在正常范围；肺部常有肺部瘀血，但严重肺水肿少见 | 是 |
| kg_rel_71c86521e8a0 | 核素心肌扫描 | 儿童 / 3 | 对于超声心动图图像显示不清或心脏磁共振成像有检查禁忌者可选择行核素心肌扫描或心脏CT 检查，二者均可显示心肌肥厚的部位和程度 | 是 |
| kg_rel_ef7d9564dc97 | 心脏CT检查 | 儿童 / 3 | 对于超声心动图图像显示不清或心脏磁共振成像有检查禁忌者可选择行核素心肌扫描或心脏CT 检查，二者均可显示心肌肥厚的部位和程度 | 是 |
| kg_rel_c0c6a55cef85 | 家系特异性基因变异检测 | 儿童 / 5 | 对家系高风险成员行 特异性基因变异检测 | 是 |
| kg_rel_1f934b9fa956 | 基因变异检测 | 成人 / 3 | 约60% 的HCM 存在致病性或可能致病性基因变异[10]，仍有大约40% 的HCM 未找到明确致病基因。 | 是 |
| kg_rel_371e5d54e0c5 | 估算肾小球滤过率 | 成人 / 4 | 有研究提示HCM 患者中超过半数估算肾小球滤过率（estimated glomerular filtration rate，eGFR）< 90 ml/（min· | 是 |
| kg_rel_a3872dfbe69e | 血常规和血生化检查 | 成人 / 5 | 血常规、血生化指标、铁代谢指标等应作为HCM 患者初诊常规检查项目（Ⅰ， C），用于评估患者基础状况及是否合并其他疾病。 | 是 |
| kg_rel_2d4080088df3 | 常规心电图检查 | 成人 / 5 | 作为初筛和随访的主要手段之一，推荐对所有疑诊和确诊的HCM 患者进行常规心电图检查（Ⅰ， B）。 | 是 |
| kg_rel_d6c95ce47e3b | 24~48小时动态心电图监测 | 成人 / 5 | 由于HCM 易合并心律失常，推荐所有HCM 患者行24~48 小时动态心电图监测，以评估心律失常、SCD的风险 [35]（Ⅰ， B）。 | 是 |
| kg_rel_debe64b197a5 | 有创电生理检查 | 成人 / 5 | 而对于存在预激综合征，或考虑行器械治疗心律失常的HCM 患者，可考虑行电生理检查[36]（Ⅱb，C）。 | 是 |
| kg_rel_db60a59ca390 | 药物激发试验 | 成人 / 5 | 若运动负荷试验无法进行，可采取药物激发试验替代[37-38]（Ⅰ， B）。 | 是 |
| kg_rel_cb58a1dcbb3b | 经胸二维超声心动图和多普勒超声心动图 | 成人 / 6 | HCM患者首次评估时，推荐在患者坐位、半仰卧位和 站立时静息和Valsalva动作时进行经胸二维超声心 动图和多普勒超声心动图检查	Ⅰ	B | 是 |
| kg_rel_5534c363d369 | 二维超声心动图短轴观 | 成人 / 6 | 推荐采用二维超声心动图短轴观检测左心室节段从基 底至心尖最大舒张期室壁厚度[40]	Ⅰ	C | 是 |
| kg_rel_fc95834db9c4 | 负荷心肌灌注显像 | 成人 / 7 | 对于有症状的HCM患者，应用负荷心肌灌注显像检测 心肌缺血[62]	Ⅱa	C | 是 |
| kg_rel_0508b378010f | 核素心肌血流定量技术 | 成人 / 7 | 应用核素心肌血流定量技术测定冠状动脉血流储备，评 价HCM冠状动脉微循环功能障碍[63]	Ⅱa	C | 是 |
| kg_rel_43531980b39a | 99Tcm-PYP显像 | 成人 / 7 | 应用99Tcm-PYP显像鉴别淀粉样变相关的心肌肥厚[66]	Ⅰ	B | 是 |
| kg_rel_c78702f78a65 | 冠状动脉计算机断层血管成像/冠状动脉造影 | 成人 / 7 | 对于有心绞痛或存在心肌缺血证据的HCM 患者，建议行冠状动脉计算机断层血管成像/ 冠状动脉造影用以排除是否存在缺血性心脏疾病。 | 是 |
| kg_rel_324d7afd4ccd | 左心室造影 | 成人 / 8 | 存在以下情况的HCM 患者推荐行此检查（Ⅰ，B）：（1）非侵入性影像学检查无法明确是否存在左心室流出道梗阻；（2）HCM减容治疗（包括室间隔心肌消融术与外科切除 | 是 |
| kg_rel_8ffe2cfad2cb | 全外显子组测序 | 成人 / 9 | 推荐使用全外显子组或定制的多基因深度靶向测序 （应含表1基因及拟鉴别疾病的致病基因）进行基因 筛查[2， 82-86]	Ⅰ	C | 是 |
| kg_rel_34db21a84a4d | 生长激素及生长因子水平 | 成人 / 10 | 检测生长激素及生长因子水平可以鉴别 | 是 |
| kg_rel_731b717d81c4 | 心肌声学造影 | 成人 / 16 | 心肌声学造影可明确拟消融的间隔支为梗阻心肌提供血供，即消融靶血管 | 是 |
| kg_rel_9ad37eee1b3f | 睡眠呼吸监测 | 成人 / 22 | 对高风险的患者进行睡眠呼吸监测（Ⅱb，C），并积极治疗，可改善HCM 患者的预后。 | 是 |
| kg_rel_0373843c288b | 肿瘤坏死因子α | 成人 / 5 | 反映炎症、纤维化、细胞死亡的标志物，如肿瘤坏死因子α、基质金属蛋白酶等，有利于HCM 疾病的危险分层与预后评价。 | 是 |
| kg_rel_9a48752d285a | 基质金属蛋白酶 | 成人 / 5 | 反映炎症、纤维化、细胞死亡的标志物，如肿瘤坏死因子α、基质金属蛋白酶等，有利于HCM 疾病的危险分层与预后评价。 | 是 |
| kg_rel_6bf9650e7065 | 免疫固定电泳 | 成人 / 5 | 如涉及鉴别诊断，则可检测与疾病明确相关的特殊指标，如免疫固定电泳、KAPPA 轻链、LAMDA 轻链用以鉴别心脏淀粉样变等（Ⅱa， C）。 | 是 |
| kg_rel_bb56117ef6e7 | KAPPA轻链 | 成人 / 5 | 如涉及鉴别诊断，则可检测与疾病明确相关的特殊指标，如免疫固定电泳、KAPPA 轻链、LAMDA 轻链用以鉴别心脏淀粉样变等（Ⅱa， C）。 | 是 |
| kg_rel_628671686842 | LAMDA轻链 | 成人 / 5 | 如涉及鉴别诊断，则可检测与疾病明确相关的特殊指标，如免疫固定电泳、KAPPA 轻链、LAMDA 轻链用以鉴别心脏淀粉样变等（Ⅱa， C）。 | 是 |
| kg_rel_922e7a7bb007 | 生长激素及生长因子水平检测 | 成人 / 10 | 检测生长激素及生长因子水平可以鉴别 | 是 |
| kg_rel_c42f0258d318 | 心电图 | 成人 / 12 | 收缩期喷射性杂音和心电图异常，有上述一个或多个临床发现时，应进一步行超声心动图和（或）CMR 检查等以确定诊断 | 是 |
| kg_rel_3a2b3c59dd03 | 平板运动试验 | 成人 / 18 | 平板运动试验提示流出道梗阻导致的心功能低下 | 是 |
| kg_rel_241d22348b14 | 12导联心电图 | 成人 / 22 | 临床症状稳定的患者，建议每12~24个月进行一次12 导联心电图和超声心电图检查。症状有变化时，应随 时进行检查	Ⅰ	C | 是 |

## 待审关系标记分布，单条可多选

| 原因码 | 关系数 |
|---|---|
| plan_population_unverified | 99 |
| population_unverified | 83 |
| condition_unverified | 51 |
| multiple_claims | 41 |
| scope_logic_mismatch | 27 |
| intervention_unverified | 23 |
| contraindication_not_explicit | 17 |
| grade_not_in_quote | 17 |
| recommendation_condition_missing | 15 |
| multiple_condition_scopes | 12 |
| relation_source_missing | 12 |
| other_disease_section | 11 |
| multiple_grade_scopes | 9 |
| polarity_conflict | 8 |
| scope_exception_mismatch | 7 |
| recommendation_uncertain | 6 |
| scope_bound_mismatch | 6 |
| scope_logic_ambiguous | 6 |
| multiple_dose_scopes | 5 |
| reaction_endpoint_not_in_quote | 4 |
| plan_strategy_mismatch | 4 |
| relation_source_split | 3 |
| relation_source_fuzzy | 2 |
| preoperative_evaluation_only | 2 |
| image_value_not_in_quote | 2 |
| image_condition_missing | 1 |
| plan_prevention_unverified | 1 |
| basis_endpoint_no_code | 1 |
| basis_no_direction | 1 |
| basis_evidence_mismatch | 1 |

## 仅旧快照出现、当前仍生效，需核实保留理由

| ID | 类型 | 名称或终点 | 文献 |
|---|---|---|---|
| kg_node_c2f2521ddc22 | Check | 亚硝酸异戊酯负荷试验 | 负荷 |
| kg_node_187d5288f9cd | TREATMENT_PALN | CMI初始治疗阶段超声监测 | 负荷 |
| kg_node_4b4594ff54ca | TREATMENT_MANAGEMENT | 室间隔减容术后3~6个月超声评估 | 负荷 |
| kg_node_8232bef43c6c | TREATMENT_MANAGEMENT | 定期行临床心脏评估 | 儿童 |
| kg_node_fa52cc5cd431 | TREATMENT_MANAGEMENT | 结束常规临床心脏评估 | 儿童 |
| kg_node_3c7677c9b560 | LabCheck | 基因变异检测 | 成人 |
| kg_node_6f21bf336efa | AdverseReaction | 加重左心室流出道梗阻 | 成人 |
| kg_node_0a84f0621e2f | Drug | 血管扩张性药物 | 成人 |
| kg_node_c4d189354e3b | Check | 经胸二维超声心动图和多普勒超声心动图 | 成人 |
| kg_node_62a6cfe04a19 | Check | 二维超声心动图短轴观 | 成人 |
| kg_node_6b24e18a6762 | TREATMENT_MANAGEMENT | 室间隔减容术后3~6个月超声复查 | 成人 |
| kg_node_cf240a4de7b6 | TREATMENT_MANAGEMENT | 一级亲属家系初筛和定期随访 | 成人 |
| kg_node_3282933b6985 | TREATMENT_MANAGEMENT | 基因型阳性表型阴性个体定期超声监测 | 成人 |
| kg_node_011e238d6c0e | Complication | 心肌纤维化 | 成人 |
| kg_node_c4bc85032398 | Complication | 继发性左心房扩大 | 成人 |
| kg_node_2a92a857fca1 | Imageology | 心尖心腔裂隙状、囊状突出或伴室壁瘤形成 | 成人 |
| kg_node_ba7918d79b04 | TREATMENT_MANAGEMENT | 系列CMR检查行SCD危险分层 | 成人 |
| kg_node_9845ef66afaa | Disease | 糖尿病性心肌病 | 成人 |
| kg_node_2f938704e121 | Imageology | 室间隔肥厚严重(>30mm) | 成人 |
| kg_node_588d3dd30017 | Imageology | 左心房内径≥45mm | 成人 |
| kg_node_76680ce2f9cc | TREATMENT_MANAGEMENT | 孕前产前遗传咨询 | 成人 |
| kg_node_51dd721037c8 | Complication | 心律失常 | 成人 |
| kg_node_81366d2d425f | PopulationStratum | 出现多种并发症的HCM患者 | 成人 |
| kg_node_b71b36108425 | RehabPrescription | 心理筛查与支持 | 成人 |
| kg_node_d209f9ab7261 | RehabPrescription | 就业与职业风险沟通 | 成人 |
| kg_rel_ddda77dd0396 | RECOMMEND_CHECK | 亚硝酸异戊酯负荷试验 | 负荷 |
| kg_rel_8b0badfc6b2a | DISEASE_HAS_TREATMENT_PALN | CMI初始治疗阶段超声监测 | 负荷 |
| kg_rel_3ecc2b5bc8cc | TREATMENT_PALN_BASED_ON_GUIDELINE | 肥厚型心肌病激发负荷超声心动图临床应用指南2024 | 负荷 |
| kg_rel_4e54057915a5 | DISEASE_HAS_TREATMENT_MANAGEMENT | 室间隔减容术后3~6个月超声评估 | 负荷 |
| kg_rel_7eb5e38c26d9 | DISEASE_HAS_TREATMENT_MANAGEMENT | 定期行临床心脏评估 | 儿童 |
| kg_rel_594e9f57dd8b | DISEASE_HAS_TREATMENT_MANAGEMENT | 结束常规临床心脏评估 | 儿童 |
| kg_rel_1f934b9fa956 | RECOMMEND_LAB_CHECK | 基因变异检测 | 成人 |
| kg_rel_daf50e0a59ad | DRUG_HAS_ADVERSE_REACTION | 加重左心室流出道梗阻 | 成人 |
| kg_rel_39e06034a060 | DRUG_HAS_ADVERSE_REACTION | 加重左心室流出道梗阻 | 成人 |
| kg_rel_cb58a1dcbb3b | RECOMMEND_CHECK | 经胸二维超声心动图和多普勒超声心动图 | 成人 |
| kg_rel_5534c363d369 | RECOMMEND_CHECK | 二维超声心动图短轴观 | 成人 |
| kg_rel_dc24f4237058 | DISEASE_HAS_TREATMENT_MANAGEMENT | 室间隔减容术后3~6个月超声复查 | 成人 |
| kg_rel_41a81afaa04d | DISEASE_HAS_TREATMENT_MANAGEMENT | 一级亲属家系初筛和定期随访 | 成人 |
| kg_rel_723e4bff6b9b | DISEASE_HAS_TREATMENT_MANAGEMENT | 基因型阳性表型阴性个体定期超声监测 | 成人 |
| kg_rel_f2dc3a400780 | DISEASE_HAS_COMPLICATION | 心肌纤维化 | 成人 |
| kg_rel_aa5586839b9e | DISEASE_HAS_COMPLICATION | 继发性左心房扩大 | 成人 |
| kg_rel_0d2eb7c17075 | DISEASE_HAS_IMAGEOLOGY | 心尖心腔裂隙状、囊状突出或伴室壁瘤形成 | 成人 |
| kg_rel_8c3d95ad92a0 | DISEASE_HAS_TREATMENT_MANAGEMENT | 系列CMR检查行SCD危险分层 | 成人 |
| kg_rel_b02f6a7b29e6 | DISEASE_HAS_DIFFERENTIAL | 糖尿病性心肌病 | 成人 |
| kg_rel_d62d567ea8ff | DISEASE_HAS_IMAGEOLOGY | 室间隔肥厚严重(>30mm) | 成人 |
| kg_rel_552e520ace7e | DISEASE_HAS_IMAGEOLOGY | 左心房内径≥45mm | 成人 |
| kg_rel_a8e20ac8adff | DISEASE_HAS_TREATMENT_MANAGEMENT | 孕前产前遗传咨询 | 成人 |
| kg_rel_600614601a3e | DISEASE_HAS_COMPLICATION | 心律失常 | 成人 |
| kg_rel_a3401f334af3 | TREATMENT_PALN_APPLIES_POPULATION_STRATUM | HCM妊娠女性 | 成人 |
| kg_rel_77a8a0b64409 | DISEASE_HAS_REHAB_PRESCRIPTION | 心理筛查与支持 | 成人 |
| kg_rel_26d0c006fe33 | DISEASE_HAS_REHAB_PRESCRIPTION | 就业与职业风险沟通 | 成人 |

## 未参与抽取的切片

| 文献 | 起始页 | 切片序号 | 开头 |
|---|---|---|---|
| 负荷 | 4 | 18 | [版面关系待复核] 表2 HCM激发负荷超声心动图适应证及禁忌证表2 HCM 激发  |
| 负荷 | 8 | 25 | [版面关系待复核] 图4男性,52岁,主诉“胸闷、气短1周,活动后加重”,超声提示肥 |
| 负荷 | 8 | 26 | [版面关系待复核] 图5男性,32岁,主诉“活动后黑朦1年,加重1个月”,静息状态( |
| 负荷 | 10 | 31 | [版面关系待复核] 图7女性,67岁,主诉“活动后胸闷3年余,加重1周”,既往超声心 |
| 负荷 | 14 | 43 | [TABLE] 附件1建议肥厚型心肌病超声心动图激发/负荷试验报告模板肥厚型心肌病超 |
| 负荷 | 14 | 44 | 附件1建议肥厚型心肌病超声心动图激发/负荷试验报告模板肥厚型心肌病超声心动图激发/负 |
| 儿童 | 2 | 5 | [版面关系待复核] 表1儿童HCM的Moak分类法表1儿童HCM的Moak分类法家族 |
| 儿童 | 2 | 6 | [版面关系待复核] 表2儿童HCM的病因表2儿童HCM的病因家族性/基因性神经节苷脂 |
| 儿童 | 4 | 17 | [版面关系待复核] 图1儿童HCM病因诊断流程图病史、查体、心电图、胸部X线、超声心 |
| 成人 | 13 | 56 | [版面关系待复核] 图2  HCM 诊治流程疑诊HCMHCM 家族史、不明原因的症状 |
| 成人 | 14 | 58 | [版面关系待复核] 图3  国际上不同的HCM 危险分层模型是SCD 二级预防推荐植 |
| 成人 | 24 | 105 | [TABLE] 表2各级HCM 诊治中心能力评价表表2	各级HCM诊治中心能力评价表 |
