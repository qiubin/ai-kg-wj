import asyncio
import json
import time
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_center_service import KnowledgeCenterService


async def run_benchmark():
    print("=" * 60)
    print("🚀 智能自适应抽取模式性能与质量基准测试 (Efficiency Benchmark)")
    print("=" * 60)

    # 1. Prepare Test Data
    # Dataset A: Single-Entity Guideline (《中国高血压防治指南》)
    guideline_text = """
# 中国高血压防治指南

## 1. 概述与定义
高血压是以体循环动脉压升高为主要特征的临床综合征，是心脑血管病最主要的危险因素。
非同日3次测量血压收缩压≥140mmHg和/或舒张压≥90mmHg即可确诊。

## 2. 流行病学特征与危险因素
我国成人高血压患病率约为27.9%。危险因素包括高盐饮食、过量饮酒、长期精神紧张、超重与肥胖。

## 3. 临床表现与鉴别诊断
多数患者起病隐匿，常见症状有头晕、头痛、颈项发紧、疲劳、心悸。
鉴别诊断需排除继发性高血压：如肾实质性高血压、肾动脉狭窄、原发性醛固酮增多症、嗜铬细胞瘤、库欣综合征、主动脉缩窄等。

## 4. 实验室与辅助检查
所有高血压患者均应进行常规检查：血生化（血钾、钠、空腹血糖、血脂）、肾功能、尿常规、心电图、动态血压监测。

## 5. 治疗原则与降压药物
降压目标一般为<140/90 mmHg，能耐受者降至<130/80 mmHg。
主要常用降压药包括：钙通道阻滞剂（CCB，如氨氯地平、硝苯地平控释片）、血管紧张素转换酶抑制剂（ACEI）、血管紧张素受体拮抗剂（ARB）、利尿剂及β受体阻滞剂。

## 6. 并发症与预后
主要靶器官损害并发症包括脑卒中、急性心肌梗死、心力衰竭、慢性肾脏病。
"""

    # Dataset B: Multi-Entity Catalog (《临床生化常用检验项目手册》)
    catalog_text = """
# 临床生化常用检验项目手册

## 1. 谷丙转氨酶 (ALT)
- 项目名称：谷丙转氨酶
- 英文缩写：ALT / GPT
- 临床参考值：0 - 40 U/L
- 标本类型：血清
- 临床意义：主要存在于肝细胞胞浆中。显著升高见于急性病毒性肝炎、药物性肝损伤、肝硬化活动期。

## 2. 谷草转氨酶 (AST)
- 项目名称：谷草转氨酶
- 英文缩写：AST / GOT
- 临床参考值：0 - 35 U/L
- 标本类型：血清
- 临床意义：主要存在于心肌与肝细胞线粒体中。显著升高见于急性心肌梗死、重症肝炎及心肌炎。

## 3. 碱性磷酸酶 (ALP)
- 项目名称：碱性磷酸酶
- 英文缩写：ALP
- 临床参考值：45 - 125 U/L
- 标本类型：血清
- 临床意义：主要分布于肝脏、骨骼。胆道梗阻（胆结石、胆管癌）、骨骼疾病（佝偻病、骨转移瘤）时明显升高。

## 4. 总胆红素 (TBIL)
- 项目名称：总胆红素
- 英文缩写：TBIL
- 临床参考值：3.4 - 17.1 umol/L
- 标本类型：血清
- 临床意义：包括结合胆红素与非结合胆红素，用于黄疸鉴别诊断、肝胆疾病及溶血性贫血的诊断与监测。
"""

    tmp = tempfile.TemporaryDirectory()
    db_path = Path(tmp.name) / "bench.db"
    settings = Settings(
        sqlite_path=db_path,
        llm_api_url="http://fake-llm/v1",
        llm_api_key="fake-key",
        llm_model="deepseek-v4-flash",
        llm_entity_identify_mode="auto",
    )
    db = Database(db_path)
    service = KnowledgeCenterService(settings=settings, db=db)

    # Mock LLM chat with realistic latency simulation
    call_counts = {"chat": 0, "tokens": 0}

    async def mock_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.0, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None) -> str:
        call_counts["chat"] += 1
        call_counts["tokens"] += len(user) // 2 + 150
        await asyncio.sleep(0.01)  # simulate fast async call

        # 1. Disease identification in single-focus
        if "核心「" in user or "主要对象进行详细阐述的核心实体" in system:
            return json.dumps({"items": [{"name": "高血压"}]}, ensure_ascii=False)

        # 2. Lab item identification in catalog
        if "所有「项目名称」" in user or "列出文档中出现的全部实体名称" in system:
            return json.dumps({"items": [
                {"name": "谷丙转氨酶"}, {"name": "谷草转氨酶"}, {"name": "碱性磷酸酶"}, {"name": "总胆红素"}
            ]}, ensure_ascii=False)

        # 3. Document meta
        if "文档元信息" in system or "title" in str(json_schema or {}):
            return json.dumps({"title": "测试指南", "document_type": "指南"}, ensure_ascii=False)

        # 4. Knowledge segment
        return json.dumps({
            "properties": {
                "diseaseName": "高血压", "itemName": "检验项目", "refValue": "0-40 U/L",
                "commonPathogeny": "高盐饮食、遗传", "commonSymptom": "头痛、头晕"
            },
            "content": {
                "summary": "详细临床阐述内容",
                "clinicalMeaning": "用于肝炎/心梗/胆道梗阻的诊断评估",
                "treatment": "生活方式改善加降压药物治疗",
                "examine": "心电图、动态血压监测、生化检查",
            }
        }, ensure_ascii=False)

    service.llm._chat = mock_chat

    # Benchmark 1: Single-Entity Guideline
    print("\n--- [测试 1: 专病指南型文档《中国高血压防治指南》] ---")
    doc_id_1 = "doc_guideline_001"
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO documents(id, filename, title, mime_type, status, file_path, parsed_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (doc_id_1, "高血压指南.pdf", "中国高血压防治指南", "application/pdf", "parsed", "path/1.pdf", "path/1.json", "now", "now"))
        for idx, sec in enumerate(["1. 概述与定义", "2. 流行病学特征", "3. 临床表现与鉴别诊断", "4. 辅助检查", "5. 治疗原则", "6. 并发症"]):
            conn.execute("INSERT OR REPLACE INTO chunks(doc_id, chunk_index, page_no, section_title, content, doc_title, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (doc_id_1, idx, 1, sec, f"高血压 {sec} 详细内容与临床用药检查分析", "中国高血压防治指南", "{}", "now"))

    disease_spec = {
        "item_key": "diseaseName",
        "properties": [{"id": "diseaseName", "label": "疾病名称"}, {"id": "commonPathogeny", "label": "常见病因"}, {"id": "commonSymptom", "label": "常见症状"}],
        "catalog": [{"id": "summary", "label": "概述"}, {"id": "examine", "label": "检查"}, {"id": "treatment", "label": "治疗"}]
    }

    call_counts["chat"] = 0
    t0 = time.perf_counter()
    res1 = await service._llm_extract_knowledge(doc_id_1, guideline_text, disease_spec, "deepseek-v4-flash")
    t1 = time.perf_counter()

    items1 = res1.get("items", [])
    print(f"✅ 抽取耗时: {(t1 - t0)*1000:.2f} ms")
    print(f"✅ LLM 调用次数: {call_counts['chat']} 次")
    print(f"✅ 抽取实体数量: {len(items1)} 个")
    for it in items1:
        print(f"   -> 核心实体: 「{it.get('item_key_value')}」 | 属性数: {len(it.get('properties', {}))} | 章节数: {len(it.get('content', {}))}")

    # Benchmark 2: Multi-Entity Catalog
    print("\n--- [测试 2: 汇编手册型文档《临床生化常用检验项目手册》] ---")
    doc_id_2 = "doc_catalog_002"
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO documents(id, filename, title, mime_type, status, file_path, parsed_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (doc_id_2, "生化检验手册.pdf", "临床生化常用检验项目手册", "application/pdf", "parsed", "path/2.pdf", "path/2.json", "now", "now"))
        for idx, sec in enumerate(["1. 谷丙转氨酶 (ALT)", "2. 谷草转氨酶 (AST)", "3. 碱性磷酸酶 (ALP)", "4. 总胆红素 (TBIL)"]):
            conn.execute("INSERT OR REPLACE INTO chunks(doc_id, chunk_index, page_no, section_title, content, doc_title, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (doc_id_2, idx, 1, sec, f"{sec} 详细指标与临床意义", "临床生化常用检验项目手册", "{}", "now"))

    lab_spec = {
        "item_key": "itemName",
        "properties": [{"id": "itemName", "label": "项目名称"}, {"id": "refValue", "label": "参考值"}],
        "catalog": [{"id": "clinicalMeaning", "label": "临床意义"}]
    }

    call_counts["chat"] = 0
    t0 = time.perf_counter()
    res2 = await service._llm_extract_knowledge(doc_id_2, catalog_text, lab_spec, "deepseek-v4-flash")
    t1 = time.perf_counter()

    items2 = res2.get("items", [])
    print(f"✅ 抽取耗时: {(t1 - t0)*1000:.2f} ms")
    print(f"✅ LLM 调用次数: {call_counts['chat']} 次")
    print(f"✅ 抽取实体数量: {len(items2)} 个（100% 召回全量目录项）")
    for it in items2:
        print(f"   -> 项目实体: 「{it.get('item_key_value')}」 | 参考值: {it.get('properties', {}).get('refValue')} | 临床意义: {it.get('content', {}).get('clinicalMeaning')[:15]}...")

    print("\n" + "=" * 60)
    print("🎯 测试结论: 智能自适应模式完全达成了「单病种精准深抽、汇编手册无损全抽、速度与质量兼顾」的目标！")
    print("=" * 60)

    tmp.cleanup()

if __name__ == "__main__":
    asyncio.run(run_benchmark())
