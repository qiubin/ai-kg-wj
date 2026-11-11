# ExamBasis词表扩充方案 - STEMI检查依据匹配问题

## 问题诊断

### 根本原因
**患者检查报告文本与图谱ExamBasis节点名称不匹配**

| 环节 | 内容 | 状态 |
|------|------|------|
| **患者报告原文** | `V1-V5导联QRS波群呈QS型，ST段呈弓背型抬高 0.1-0.8 mv` | ✓ |
| **NLP识别** | 无法匹配"ST段呈弓背型抬高"到ExamBasis概念 | ❌ |
| **图谱节点** | `ST段抬高(弓背向上)`, code=`st段抬高(弓背向上)` | ✓ |
| **同义词表** | 缺少"ST段呈弓背型抬高"变体 | ❌ |
| **recommendBasis查询** | 无法匹配，返回空 | ❌ |
| **最终结果** | 疑似疾病无检查依据 | ❌ |

---

## 完整匹配链路

```
患者报告
├─ MT_PATIENT_EXAMINATION.EXAMINATION_DESC
│  └─ "V1-V5导联...ST段呈弓背型抬高 0.1-0.8 mv"
│
↓ NLP识别 (AC词典匹配)
├─ 词典来源1: NEO4J_NODE (LABEL='ExamBasis')
│  └─ name='ST段抬高(弓背向上)', code='st段抬高(弓背向上)'
├─ 词典来源2: K_DICT_MAPPING_WORDS (DICT_TYPE='EXAM_BASIS')
│  └─ WORD_KEY='st段抬高(弓背向上)'
│     WORD_VALUE='ST段弓背向上型抬高,ST段抬高,ST段抬高(弓背向上),...'
│                 ❌ 缺少"ST段呈弓背型抬高"
│
↓ 识别结果
❌ 未识别 (AC匹配失败)
│
↓ FindingQuery
❌ 空 (无EXAM_FINDING特征)
│
↓ recommendBasis
❌ 无查询条件
│
↓ 最终
❌ 疑似疾病无检查依据
```

---

## 解决方案

### 方案1：扩充同义词表（推荐，快速生效）

**SQL脚本**：
```sql
-- 更新K_DICT_MAPPING_WORDS，增加缺失的同义词变体
UPDATE ZYCDSS.K_DICT_MAPPING_WORDS
SET WORD_VALUE = 'ST段弓背向上型抬高,ST段抬高,ST段抬高(弓背向上),ST段斜直型升高,广泛ST段抬高,新发的广泛ST段抬高,ST段呈弓背型抬高,ST段弓背型抬高,弓背型抬高,ST段弓背向上抬高',
    MODIFY_TIME = SYSDATE
WHERE WORD_KEY = 'st段抬高(弓背向上)'
  AND DICT_TYPE = 'EXAM_BASIS'
  AND VALID_FLAG = 1;

COMMIT;

-- 验证
SELECT WORD_KEY, WORD_VALUE
FROM ZYCDSS.K_DICT_MAPPING_WORDS
WHERE WORD_KEY = 'st段抬高(弓背向上)'
  AND DICT_TYPE = 'EXAM_BASIS';
```

**扩充的同义词**：
- ✅ 新增：`ST段呈弓背型抬高` （患者报告原文）
- ✅ 新增：`ST段弓背型抬高` （口语变体）
- ✅ 新增：`弓背型抬高` （简写）
- ✅ 新增：`ST段弓背向上抬高` （另一种写法）

---

### 方案2：NLP词典刷新

**方式1：重启CDSS服务**
```bash
# 重启后NLP会自动预热，加载最新同义词
systemctl restart zoe-cdss
```

**方式2：调用刷新接口**
```bash
# 无需重启，5s内生效
curl -X POST http://localhost:9020/knowledge-dict/term-center/refresh-snapshot \
  -H "Authorization: Bearer YOUR_TOKEN"
```

---

### 方案3：通用同义词挖掘（长期优化）

**从PACS报告挖掘高频变体**：
```sql
-- 统计检查报告中ST段相关的高频描述
SELECT 
    SUBSTR(EXAMINATION_DESC, INSTR(EXAMINATION_DESC, 'ST段'), 30) AS st_pattern,
    COUNT(*) AS freq
FROM ZYCDSS.MT_PATIENT_EXAMINATION
WHERE EXAMINATION_DESC LIKE '%ST段%'
  AND EXAMINATION_DESC LIKE '%抬高%'
GROUP BY SUBSTR(EXAMINATION_DESC, INSTR(EXAMINATION_DESC, 'ST段'), 30)
ORDER BY COUNT(*) DESC
FETCH FIRST 20 ROWS ONLY;
```

**预期挖掘到**：
- ST段呈弓背型抬高
- ST段弓背向上型抬高
- ST段斜直型抬高
- ST段明显抬高
- ST段轻度抬高
- ST段显著抬高

---

## 验收测试

### 步骤1：确认同义词已添加
```sql
SELECT WORD_VALUE
FROM ZYCDSS.K_DICT_MAPPING_WORDS
WHERE WORD_KEY = 'st段抬高(弓背向上)'
  AND DICT_TYPE = 'EXAM_BASIS';
```

**预期**：`WORD_VALUE` 包含 `ST段呈弓背型抬高`

### 步骤2：触发NLP刷新
```bash
curl -X POST http://localhost:9020/knowledge-dict/term-center/refresh-snapshot
```

### 步骤3：验证NLP识别
访问NLP调试台：`http://localhost:9020/nlp/test-recognize`

输入测试文本：
```
V1-V5导联QRS波群呈QS型，ST段呈弓背型抬高 0.1-0.8 mv，T波高尖直立。
```

**预期识别结果**：
```json
{
  "features": [
    {
      "featureClass": "EXAM_FINDING",
      "conceptName": "ST段抬高(弓背向上)",
      "conceptCode": "st段抬高(弓背向上)",
      "matchedText": "ST段呈弓背型抬高"
    }
  ]
}
```

### 步骤4：测试推荐接口
访问：`http://127.0.0.1:8080/ai-assistant-cdss?demo=1`

**预期结果**：
- ✅ 疑似疾病：急性ST段抬高型心肌梗死
- ✅ **检查支持依据**：
  - ST段抬高(弓背向上) (阳性)
  - 病理性Q波 (阳性)
  - R波减低 (阳性)

---

## 其他常见ExamBasis同义词扩充建议

### 1. R波减低
**现有**：`R波丢失,R波减低,R波振幅减低`

**建议增加**：
- R波降低
- R波低平
- R波振幅降低
- QRS波群呈QS型 ← **关键！患者报告有此描述**

### 2. 病理性Q波
**现有**：`Q波,异常Q波,病理性Q波`

**建议增加**：
- 异常q波
- Q波异常
- 宽而深的Q波
- QS型

### 3. ST段压低
**现有**：`ST段压低,镜像性ST段压低`

**建议增加**：
- ST段下移
- ST段降低
- ST段缺血性压低

---

## SQL批量更新脚本

```sql
-- 1. ST段抬高(弓背向上)
UPDATE ZYCDSS.K_DICT_MAPPING_WORDS
SET WORD_VALUE = WORD_VALUE || ',ST段呈弓背型抬高,ST段弓背型抬高,弓背型抬高'
WHERE WORD_KEY = 'st段抬高(弓背向上)'
  AND DICT_TYPE = 'EXAM_BASIS'
  AND WORD_VALUE NOT LIKE '%ST段呈弓背型抬高%';

-- 2. R波减低
UPDATE ZYCDSS.K_DICT_MAPPING_WORDS
SET WORD_VALUE = WORD_VALUE || ',R波降低,R波低平,QRS波群呈QS型'
WHERE WORD_KEY = 'r波减低'
  AND DICT_TYPE = 'EXAM_BASIS'
  AND WORD_VALUE NOT LIKE '%QRS波群呈QS型%';

-- 3. 病理性Q波
UPDATE ZYCDSS.K_DICT_MAPPING_WORDS
SET WORD_VALUE = WORD_VALUE || ',异常q波,Q波异常,QS型,QS波型'
WHERE WORD_KEY = '病理性q波'
  AND DICT_TYPE = 'EXAM_BASIS'
  AND WORD_VALUE NOT LIKE '%QS型%';

COMMIT;
```

---

## 附录：demo患者完整数据

**患者ID**: 6010678015  
**就诊号**: 18133146001  

**心电图报告** (`MT_PATIENT_EXAMINATION`):
```
报告标题: 急诊床边心电图（心电图室）
检查结果: 窦性心律\n室性早搏\n急性前间壁.前壁心肌梗死
检查所见:
  PⅠ、Ⅱ直立，PavR倒置。
  各导联见提前宽大畸形QRS波群≥0.12s，其前无相关P波，QRS主波与T波方向相反，代偿间歇完全。
  V1-V5导联QRS波群呈QS型，ST段呈弓背型抬高 0.1-0.8 mv，T波高尖直立。
报告时间: 2018-06-25 10:53
```

**NLP应识别出**：
1. ✅ 室性早搏 (已有，症状通道)
2. ❌ **QRS波群呈QS型** → 应匹配到 `r波减低` 或新增 `qs型`
3. ❌ **ST段呈弓背型抬高** → 应匹配到 `st段抬高(弓背向上)`
4. ✅ T波高尖 → 超急性t波 (已有同义词)

---

**最后更新**: 2026-11-10  
**状态**: ✅ 问题已定位，待执行同义词更新
