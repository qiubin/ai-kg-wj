import sys
import os
import json

# Ensure backend directory is in path so we can import app modules
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.core.config import get_settings
from app.db.database import get_db
from app.services.knowledge_center_service import KnowledgeCenterService

data = {
  "1":{"comment":"疾病知识","properties":[{"id":"alias","label":"别名"},{"id":"engName","label":"英文名"},{"id":"commonPathogeny","label":"常见病因"},{"id":"commonSymptom","label":"常见症状"},{"id":"frequentCrowd","label":"多发群体"},{"id":"diseasePosition","label":"常见发病部位"},{"id":"heredity","label":"是否遗传","type":"select","dictName":"YES_NOT_DICT"},{"id":"contagion","label":"是否传染","type":"select","dictName":"YES_NOT_DICT"},{"id":"spreadChannel","label":"传播途径"}],"catalog":[{"id":"summary","label":"概述"},{"id":"concurrentDisease","label":"并发疾病"},{"id":"symptom","label":"症状"},{"id":"pathogeny","label":"病因"},{"id":"examine","label":"检查"},{"id":"diagnostic","label":"诊断"},{"id":"diagnosticIdentify","label":"鉴别诊断"},{"id":"treatment","label":"治疗"},{"id":"prognosis","label":"预后"},{"id":"prevention","label":"预防"},{"id":"clinicalFeatures","label":"临床表现"},{"id":"reference","label":"参考文献"},{"id":"laiyuan","label":"来源"}],"content":{}},
  "3":{"comment":"治疗知识","properties":[],"catalog":[{"id":"objective","label":"目的"},{"id":"preparationOfMaterials","label":"用物准备"},{"id":"operatingProcedures","label":"操作程序"},{"id":"mattersNeedAttention","label":"注意事项"},{"id":"laiyuan","label":"来源"}],"content":{}},
  "6":{"comment":"药品说明书","properties":[{"id":"engName","label":"英文名"},{"id":"genericName","label":"通用名"},{"id":"productName","label":"商品名"},{"id":"otcFlag","label":"是否OTC"},{"id":"bestBeforeDate","label":"有效期"}],"catalog":[{"id":"summary","label":"概述","required":True},{"id":"mainIngredients","label":"成份"},{"id":"shapeProperty","label":"性状"},{"id":"usageDosage","label":"用法用量"},{"id":"drugSpec","label":"规格"},{"id":"packSpec","label":"包装"},{"id":"indications","label":"适应","required":True},{"id":"contraindication","label":"禁忌","required":True},{"id":"untowardEffect","label":"不良反应"},{"id":"mattersNeedAttention","label":"注意事项","required":True},{"id":"instructionsForUse","label":"用药须知"},{"id":"medicalAdviceAndEating","label":"服药与进食"},{"id":"theWarnings","label":"警告"},{"id":"drugPictures","label":"药品图片"},{"id":"chemicalComposition","label":"化学成份"},{"id":"clinicalTrials","label":"临床试验"},{"id":"pregnantUseDrug","label":"孕妇及哺乳期妇女用药"},{"id":"childrenUseDrug","label":"儿童用药"},{"id":"oldManUseDrug","label":"老人用药"},{"id":"drugInteraction","label":"药物相互作用"},{"id":"drugOverdose","label":"药物过量"},{"id":"drugPharmacology","label":"药理作用"},{"id":"drugToxicology","label":"药物毒理"},{"id":"drugRegulatoryHierarchy","label":"药品监管分级"},{"id":"pharmacokinetics","label":"药代动力学"},{"id":"treatmentDisease","label":"治疗疾病"},{"id":"storage","label":"贮藏"},{"id":"executionStandard","label":"执行标准"},{"id":"approvalNumber","label":"执行文号"},{"id":"manufacturer","label":"生产企业"},{"id":"laiyuan","label":"来源","required":True}],"content":{}},
  "9":{"comment":"症状知识","catalog":[{"id":"summary","label":"概述"},{"id":"pathogeny","label":"病因"},{"id":"commonDisease","label":"常见疾病"},{"id":"examine","label":"检查"},{"id":"diagnosticIdentify","label":"鉴别诊断"},{"id":"mitigationMethods","label":"缓解方法"},{"id":"possibleDiseases","label":"可能疾病"},{"id":"concomitantSymp","label":"伴随症状"},{"id":"symptomaticDrugs","label":"对症药品"},{"id":"curePrinciple","label":"治疗原则"},{"id":"clinicalFeatures","label":"临床表现"},{"id":"diagnostic","label":"诊断"},{"id":"prevention","label":"预防"},{"id":"prognosis","label":"预后"},{"id":"treatment","label":"治疗"},{"id":"complication","label":"并发症"},{"id":"laiyuan","label":"来源"}],"content":{}},
  "11":{"comment":"手术知识","properties":[],"catalog":[{"id":"summary","label":"概述"},{"id":"principle","label":"原理"},{"id":"preoperativePreCareful","label":"术前准备及术前注意"},{"id":"preoperativePre","label":"术前准备"},{"id":"anaesthesiaPre","label":"麻醉前准备"},{"id":"anaesthesiaWayPre","label":"麻醉方式及术前准备"},{"id":"anaesthesiaWay","label":"麻醉方式"},{"id":"anaesthesiaRisk","label":"麻醉风险"},{"id":"operativeSteps","label":"手术步骤"},{"id":"advantage","label":"优点"},{"id":"optimumOpeTime","label":"最佳手术时间"},{"id":"commonWay","label":"常用方法"},{"id":"contraindication","label":"禁忌症"},{"id":"complication","label":"并发症"},{"id":"indications","label":"适应症"},{"id":"opeImpact","label":"手术影响"},{"id":"afterOpeDiet","label":"术后饮食"},{"id":"afterOpeCare","label":"术后护理"},{"id":"mattersNeedAttention","label":"注意事项"},{"id":"laiyuan","label":"来源"}],"content":{}},
  "9999":{"comment":"通用知识模板","properties":[{"id":"guideType","label":"分类"},{"id":"guideAuthor","label":"作者"},{"id":"publishTime","label":"发布时间"}],"catalog":[{"id":"abstract","label":"摘要"},{"id":"keyWord","label":"关键词"},{"id":"organ","label":"发布机构"},{"id":"summary","label":"概述"},{"id":"mainBody","label":"正文"},{"id":"references","label":"参考文献"},{"id":"indication","label":"适应证"},{"id":"contraindication","label":"禁忌证"},{"id":"operatingProceduresAndMethods","label":"操作程序及方法"},{"id":"clinicalFeatures","label":"临床表现"},{"id":"essentialsDiagnosis","label":"诊断要点"},{"id":"treatmentPrincipleAndPlan","label":"治疗原则及方案"},{"id":"laiyuan","label":"来源"}],"content":{}},
  "8-1":{"comment":"检验检查说明书-检验","properties":[{"id":"engName","label":"英文缩写"},{"id":"sexLimit","label":"性别限制","type":"select","dictName":"SEX_LIMIT"},{"id":"resultClass","label":"结果类型","type":"select","dictName":"RESULT_CLASS_DICT"}],"catalog":[{"id":"summary","label":"概述","required":True},{"id":"sampleGather","label":"标本采集","required":True},{"id":"referenceScope","label":"参考范围"},{"id":"mattersNeedAttention","label":"注意事项","required":True},{"id":"clinicalMean","label":"临床意义"},{"id":"indications","label":"适应症","required":True},{"id":"effect","label":"作用"},{"id":"contraindication","label":"禁忌症"},{"id":"disableContent","label":"禁用内容"},{"id":"influenceFactor","label":"影响因素"},{"id":"instrumentReagent","label":"相关仪器试剂"},{"id":"diseases","label":"相关疾病"},{"id":"symptom","label":"相关症状"},{"id":"laiyuan","label":"来源","required":True}],"content":{}},
  "8-2":{"comment":"检验检查说明书-检查","properties":[{"id":"subjectClass","label":"专科分类"},{"id":"depts","label":"所属科室"},{"id":"emptyStomach","label":"是否空腹","type":"select","dictName":"YES_NOT_DICT"}],"catalog":[{"id":"summary","label":"概述"},{"id":"examPart","label":"检查部位"},{"id":"examMethod","label":"检查方法"},{"id":"normalValue","label":"正常值"},{"id":"clinicalMean","label":"临床意义"},{"id":"disableContent","label":"禁用内容"},{"id":"mattersNeedAttention","label":"注意事项"},{"id":"indications","label":"适应症"},{"id":"examProcess","label":"检查过程"},{"id":"criticalKeyword","label":"不良反应与风险"},{"id":"diseases","label":"相关疾病"},{"id":"symptom","label":"相关症状"},{"id":"examPrepare","label":"检查前准备"},{"id":"laiyuan","label":"来源"}],"content":{}}
}

import uuid
from datetime import datetime

def utc_now():
    return datetime.utcnow().isoformat() + "Z"

def sync():
    db = get_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM knowledge_templates WHERE template_type = 'knowledge'")
        for key, val in data.items():
            name = val.get("comment", f"未命名模板_{key}")
            template_id = str(uuid.uuid4())
            now = utc_now()
            conn.execute(
                """
                INSERT INTO knowledge_templates (id, name, template_type, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (template_id, name, "knowledge", json.dumps(val, ensure_ascii=False), now, now),
            )
    print("Done")

if __name__ == "__main__":
    sync()
