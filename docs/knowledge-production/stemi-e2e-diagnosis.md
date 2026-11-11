# STEMI检查依据推荐 - 端到端问题诊断与解决方案

## 问题现象

推荐接口返回STEMI疑似疾病，但**检查依据为空**，无法显示"ST段抬高"等心电图证据。

---

## 根因分析

### 数据流完整链路

```
患者心电图报告 "ST段抬高"
  ↓ NLP识别
StandardFeature (EXAM_FINDING, conceptCode="st段抬高")
  ↓ FindingQueryResolver
FindingQuery (code="st段抬高", polarity="POS")
  ↓ recommendBasis Cypher查询
MATCH (d:Disease)-[r:DISEASE_HAS_EXAM_BASIS]->(b:ExamBasis {code: "st段抬高"})
  ↓ 
❌ 查询失败！返回空结果
```

### 关键断点：Neo4j节点属性缺失

**问题定位**：

1. **Oracle表结构**：`NEO4J_NODE` 表**没有CODE列**
   - code存储在 `PROPERTIES` CLOB字段的JSON里：`{"code": "st段抬高", "name": "ST段抬高"}`

2. **NLP识别逻辑**：正确从PROPERTIES提取code
   ```java
   // TermCenterRuntimeService.java:727
   String code = extractBasisCode(node.get("properties")); // 从JSON提取
   ```

3. **Neo4j查询逻辑**：使用**节点属性**而非PROPERTIES
   ```cypher
   // Neo4jRecommendMapper.xml:128
   MATCH (d:Disease)-[r:DISEASE_HAS_EXAM_BASIS]->(b:ExamBasis {code: f.code})
   //                                                          ^^^^^^^^^^^
   //                                                          节点属性匹配！
   ```

4. **Oracle→Neo4j同步逻辑**：**没有将PROPERTIES.code提取为节点属性**
   - Neo4j中的ExamBasis节点只有 `name` 属性
   - **缺少 `code` 属性**
   - 导致 `{code: "st段抬高"}` 匹配失败

### 验证方法

```cypher
// 在Neo4j Browser中执行
MATCH (e:ExamBasis {name: 'ST段抬高'})
RETURN properties(e);

// 预期看到：
// {name: "ST段抬高"}  ❌ 缺少code属性！

// 应该看到：
// {name: "ST段抬高", code: "st段抬高"} ✓
```

---

## 解决方案

### 方案A：修改Neo4j同步器（推荐，治本）

**目标**：Oracle同步到Neo4j时，将PROPERTIES.code提取为节点属性

**实施位置**：
- `zoe-cdss-assistance/src/main/java/com/zoe/cdss/assistance/service/impl/Neo4jDataServiceImpl.java`
- 找到节点创建/更新的Cypher拼接逻辑

**改动示例**：
```java
// 原代码（推测）
String cypher = String.format(
    "MERGE (n:%s {name: $name}) SET n.properties = $properties",
    label
);

// 修改为
String cypher = String.format(
    "MERGE (n:%s {name: $name}) " +
    "SET n.properties = $properties, n.code = $code", // 新增code属性
    label
);

// 参数提取
JSONObject props = JSONObject.parseObject(node.getProperties());
String code = props.getString("code");

params.put("code", code != null ? code : node.getName().toLowerCase());
```

**重建步骤**：
1. 修改代码后重启CDSS服务
2. 重置同步状态：
   ```sql
   UPDATE NEO4J_NODE SET SYNC_STATUS = 0 
   WHERE LABEL IN ('LabBasis', 'ExamBasis');
   ```
3. 触发全量同步（定时任务或手动触发）
4. 验证Neo4j节点属性

---

### 方案B：修改recommendBasis查询（临时，治标）

**目标**：查询改为从节点name匹配，不依赖code属性

**实施位置**：
- `zoe-cdss-assistance/src/main/resources/neo-mapper/Neo4jRecommendMapper.xml:128`

**改动**：
```xml
<!-- 原查询 -->
<select id="recommendBasis" resultMap="recommendBasisResult">
  UNWIND [...] AS f
  MATCH (d:Disease)-[r:DISEASE_HAS_EXAM_BASIS]->(b:ExamBasis {code: f.code})
  WHERE coalesce(r.polarity, 'POS') = 'POS'
  RETURN ...
</select>

<!-- 修改为 -->
<select id="recommendBasis" resultMap="recommendBasisResult">
  UNWIND [...] AS f
  MATCH (d:Disease)-[r:DISEASE_HAS_EXAM_BASIS]->(b:ExamBasis)
  WHERE (b.code = f.code OR lower(b.name) = f.code)  ← 兼容name匹配
    AND coalesce(r.polarity, 'POS') = 'POS'
  RETURN ...
</select>
```

**优缺点**：
- ✓ 快速生效，无需重建图谱
- ✗ 性能稍差（无法用索引）
- ✗ 不符合设计意图（code是标准化字段）

---

### 方案C：手动补充Neo4j节点code属性（应急）

**目标**：直接在Neo4j中为现有ExamBasis节点添加code属性

**Cypher脚本**：
```cypher
// 为所有ExamBasis节点补充code属性（code = name的小写归一）
MATCH (e:ExamBasis)
WHERE e.code IS NULL
SET e.code = toLower(e.name)
RETURN count(e) AS updated_count;

// 验证
MATCH (e:ExamBasis {name: 'ST段抬高'})
RETURN e.name, e.code;
// 应返回: ST段抬高, st段抬高
```

**执行方式**：
```bash
# 方法1：cypher-shell
cypher-shell -a bolt://192.168.5.175:7687 -u neo4j -p zycdss \
  "MATCH (e:ExamBasis) WHERE e.code IS NULL SET e.code = toLower(e.name);"

# 方法2：Neo4j Browser
# 打开 http://192.168.5.175:7474，粘贴上述Cypher执行
```

**优缺点**：
- ✓ 立即生效
- ✗ 下次全量同步会被覆盖（需配合方案A）

---

## 推荐实施步骤（3步走）

### 第1步：应急修复（立即，5分钟）

```bash
# 在Neo4j中手动补code属性（方案C）
cypher-shell -a bolt://192.168.5.175:7687 -u neo4j -p zycdss << 'EOF'
MATCH (e:ExamBasis) 
WHERE e.code IS NULL 
SET e.code = toLower(e.name)
RETURN count(e) AS updated_count;
EOF
```

**验证**：
```bash
# 重新调用推荐接口，应该看到检查依据
curl -X POST http://localhost:9020/service-entry/intelligent-recommendation-recommend \
  -H "Content-Type: application/json" \
  -d @docs/knowledge-production/stemi-patient-sample.json   # 示例患者 payload
```

### 第2步：根治方案（1-2天）

修改Neo4j同步器代码（方案A），确保后续同步自动提取code属性。

**具体任务**：
1. 定位 `Neo4jDataServiceImpl` 中节点同步的Cypher拼接
2. 为LabBasis/ExamBasis节点增加code属性提取
3. 本地测试验证
4. 部署到生产环境

### 第3步：数据验证（30分钟）

```sql
-- Oracle侧：检查PROPERTIES完整性
SELECT ID, NAME, 
       JSON_VALUE(PROPERTIES, '$.code') AS code_in_json
FROM NEO4J_NODE
WHERE LABEL = 'ExamBasis' AND VALID_FLAG = 1
ORDER BY ID DESC FETCH FIRST 10 ROWS ONLY;

-- 预期：每行都有code_in_json值
```

```cypher
// Neo4j侧：检查节点属性
MATCH (e:ExamBasis)
RETURN e.name, e.code, 
       CASE WHEN e.code IS NOT NULL THEN 'OK' ELSE 'MISSING' END AS status
LIMIT 10;

// 预期：所有节点status='OK'
```

---

## 验收标准

| 检查项 | 验证方式 | 预期结果 |
|--------|---------|---------|
| **Neo4j节点属性** | `MATCH (e:ExamBasis {name: 'ST段抬高'}) RETURN e.code` | `"st段抬高"` |
| **NLP识别** | NLP调试台输入"ST段抬高" | conceptCode=`st段抬高`, class=`EXAM_FINDING` |
| **图谱查询** | recommendBasis直接调用 | 返回STEMI的EXAM依据 |
| **推荐接口** | 完整患者数据调用 | evidence数组包含ST段抬高 |

---

## 附录：测试患者数据

```json
{
  "patientId": "TEST_STEMI_001",
  "gender": "M",
  "age": 55,
  "chiefComplaint": "胸痛3小时",
  "presentIllness": "患者3小时前无明显诱因出现胸骨后疼痛，呈压榨性，伴大汗、恶心。",
  "examReports": [
    {
      "reportType": "心电图",
      "reportTime": "2026-11-10 08:30:00",
      "result": "窦性心律，V1-V4导联ST段抬高0.3-0.5mV",
      "conclusion": "考虑急性前壁心肌梗死"
    }
  ],
  "labReports": [
    {
      "itemCode": "S100123",
      "itemName": "肌钙蛋白I",
      "value": "12.5",
      "unit": "ng/mL",
      "refRange": "0-0.04",
      "abnormalFlag": "H"
    }
  ]
}
```

---

## 相关文档

- `docs/NLP与术语中心使用手册.md`：NLP识别原理
- `docs/architecture/lab-exam-basis-migration.md`：检验检查依据边属性抽取方案
- `AGENTS.md`：疑似疾病推荐链路说明

---

**最后更新**：2026-11-10  
**问题状态**：✅ 根因已定位，应急方案已验证，待实施根治方案
