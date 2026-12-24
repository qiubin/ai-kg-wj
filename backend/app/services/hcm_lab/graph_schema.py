"""疾病图谱的分层视图。正式模板只读，预研增量使用相同的节点、关系结构。"""
import json
from .catalog import LAYERS, TOPICS
from .profiles import MODELS
from .workspace import Form, rows, save
from .release import digest


class SchemaEdit(Form):
    version: str
    code: str
    name: str
    relation: str
    entityFields: list[str]
    relationFields: list[str]


def layer_for(topic):
    return TOPICS[topic]["layer"]


def definition(code, name, relation, entity_fields, relation_fields):
    suffix = code.removeprefix("ext.")
    _, edge, _, topic, fields = MODELS[suffix]
    labels = {"name": "名称", "code": "编码", "topic": "临床分类"}

    def props(keys):
        return [dict(code=k, name=labels.get(k, k), type="string") for k in keys]

    node = dict(classCode=code, className=name, properties=props(list(labels)+entity_fields))
    for p in node["properties"]:
        p["required"] = p["code"] in ("name", "topic")
    rel = dict(sourceClassCode="Disease", targetClassCode=code, relationCode="HCM_"+edge,
               relationName=relation, research=True,
               rel_properties=props(fields+["人群", "临床场景", "出处"]+relation_fields))
    return dict(id="research_hcm_"+suffix, layer=layer_for(topic), topic=topic, research=True,
                payload=dict(management_group="disease", node_classes=[node], relation_templates=[rel]))


def documents(c, conn):
    for row in conn.execute("SELECT id,payload_json FROM knowledge_templates WHERE template_type='graph' ORDER BY id"):
        data = json.loads(row["payload_json"])
        group = (data.get("management_group") or "disease").split("/")[0]
        if group in ("disease", "shared") and data.get("node_classes") and data["node_classes"][0]["classCode"] != "TcmPrescription":
            yield dict(id=row["id"], layer="通用", research=False, payload=data)
    overrides = {r["id"]:r["definition"] for r in rows(c,"graph_schema")}
    for suffix, (name, _, relation, _, _) in MODELS.items():
        seed = definition("ext."+suffix,name,relation,[],[])
        yield overrides.get(seed["id"],seed)


def schema(c, db):
    with db.connect() as conn:
        items = list(documents(c, conn))
    return dict(version=digest(items), layers=list(LAYERS), items=items)


def update_schema(c, db, edit):
    current = schema(c, db)
    if current["version"] != edit.version:
        raise ValueError("模板已更新，请刷新后重试")
    suffix = edit.code.removeprefix("ext.")
    if edit.code != "ext."+suffix or suffix not in MODELS:
        raise ValueError("正式实体请在原图谱分组中维护")
    name, relation = edit.name.strip(), edit.relation.strip()
    if any(not s or len(s)>60 for s in (name, relation)):
        raise ValueError("实体和关系名称限 1 至 60 字")
    for extra, base in [(edit.entityFields, ["name","code","topic","名称","编码","临床分类"]),
                        (edit.relationFields, MODELS[suffix][4]+["人群","临床场景","出处"])]:
        if (len(extra)>24 or len(set(extra))!=len(extra) or set(extra)&set(base)
                or any(not k.strip() or k!=k.strip() or len(k)>40 for k in extra)):
            raise ValueError("扩展属性不可重复、留空或覆盖内置属性，每项最多 40 字，每组最多 24 项")
    if set(edit.entityFields) & set(edit.relationFields):
        raise ValueError("实体属性和关系属性不可重名")
    doc = definition(edit.code,name,relation,edit.entityFields,edit.relationFields)
    if doc in current["items"]:
        return current
    save(c,"graph_schema",dict(id=doc["id"],definition=doc,fields=edit.entityFields+edit.relationFields))
    return schema(c, db)
