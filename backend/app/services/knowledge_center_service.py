"""KnowledgeCenterService 组合根。

实现按链路拆分在 app/services/knowledge_center/ 包内：
- normalization        图谱输出归一化（label/relation 别名映射）
- concurrency          AdaptiveGate 自适应并发门
- store                建表/迁移/模板 CRUD/抽取缓存/文本工具
- knowledge_extract    知识链路（编排→检索抽取→质量分→落库）
- graph_schema         类目录/闭包扩展/质量分/入图挂靠
- graph_basis          依据节点处理与同码归并、改名对账
- graph_extract        图谱 LLM 链路（识别→批量抽取→关系候选→验证）
- graph_persist        图谱落库（归一→归并→挂码→溯源→状态结算）
- assets               人机协同审核/增删改/合并/资产库列表

本模块只做组装，保持既有调用方的 import 路径不变。
"""

from app.services.knowledge_center.assets import AssetsMixin
from app.services.knowledge_center.disease_panorama import DiseasePanoramaMixin
from app.services.knowledge_center.graph_basis import GraphBasisMixin
from app.services.knowledge_center.graph_extract import GraphExtractionMixin
from app.services.knowledge_center.graph_plans import GraphPlanMixin
from app.services.knowledge_center.graph_persist import GraphPersistMixin
from app.services.knowledge_center.graph_queries import GraphQueryMixin
from app.services.knowledge_center.graph_schema import GraphSchemaMixin
from app.services.knowledge_center.knowledge_extract import KnowledgeExtractionMixin
from app.services.knowledge_center.store import StoreMixin


class KnowledgeCenterService(
    StoreMixin,
    KnowledgeExtractionMixin,
    GraphSchemaMixin,
    GraphBasisMixin,
    GraphPlanMixin,
    GraphExtractionMixin,
    GraphPersistMixin,
    AssetsMixin,
    GraphQueryMixin,
    DiseasePanoramaMixin,
):
    """Knowledge extraction and graph construction (LLM-only, no regex fallback).

    Extraction always requires an LLM API. Regex fallback was removed because
    degraded data is unreliable for CDSS knowledge production.
    """

if __name__ == "__main__":
    # ponytail self-check: _pick_knowledge_spec must always return a dict
    default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
    cases = [
        ("9999 with all-string values falls through to default", {"comment": "疾病知识", "catalog": []}, "9999", default),
        ("knowledge_type matches a dict key", {"1": {"comment": "ok", "catalog": []}}, "1", {"comment": "ok", "catalog": []}),
        ("empty payload", {}, "9999", default),
        ("non-dict knowledge_type value falls through to default", {"9999": "string-not-dict"}, "9999", default),
        ("mixed: first value is string, second is dict", {"comment": "x", "spec": {"catalog": []}}, "9999", {"catalog": []}),
    ]
    for name, payload, kt, expected in cases:
        result = KnowledgeCenterService._pick_knowledge_spec(payload, kt)
        assert isinstance(result, dict), f"{name}: expected dict, got {type(result).__name__} {result!r}"
        assert result == expected, f"{name}: expected {expected!r}, got {result!r}"
    print(f"OK: {len(cases)} cases all returned correct dicts")
