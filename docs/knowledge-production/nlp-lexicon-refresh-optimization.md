# NLP词典刷新性能优化方案

## 问题分析

### 当前刷新机制

**刷新方式：全量重建**
```java
// TermCenterRuntimeService.java:505
private NlpDictSnapshot buildSnapshot(String version) {
    // 1. 清空重建
    Map<String, NlpConcept> conceptByNormKey = new LinkedHashMap<>();
    
    // 2. 全量加载所有词源（每次都查询全表）
    loadTermConcepts(conceptByNormKey);           // K_TERM症状/体征
    loadDiseaseConcepts(conceptByNormKey);        // K_ICD10_DICT疾病
    loadLabSubitemConcepts(conceptByNormKey);     // K_LAB_SUBITEM_DICT检验
    loadDrugAndOperationConcepts(conceptByNormKey); // 药品/手术
    loadFindingConcepts(conceptByNormKey);        // NEO4J_NODE ExamBasis检查
    
    // 3. 构建快照对象
    return NlpDictSnapshot.builder()
        .concepts(concepts)
        .negationWords(...)
        .build();
}
```

**耗时来源**：
1. **数据库全表查询**（5-10秒）
   - `K_TERM`：~2000条症状/体征
   - `K_ICD10_DICT`：~14000条疾病
   - `K_LAB_SUBITEM_DICT`：~2429条检验项
   - `NEO4J_NODE`：全量节点扫描
   - `K_DICT_MAPPING_WORDS`：同义词表

2. **同义词装配**（2-3秒）
   - `K_TERM_SYNONYM`：按termId分组
   - `K_DICT_MAPPING_WORDS`：按code/type分组
   
3. **AC自动机重建**（1-2秒）
   - NLP Parser监听快照刷新事件
   - 重建AC Trie树（9万+概念）

**总耗时：8-15秒** ❌

---

## 核心问题

### 问题1：全量重建，非增量更新

**现状**：
- 修改1个同义词 → 重建整个快照（9万+概念）
- 新增1个ExamBasis节点 → 重查所有表

**理想**：
- 修改同义词 → 只更新该概念的synonyms字段
- 新增节点 → 只append新概念

### 问题2：无缓存，每次都查数据库

**现状**：
```java
// 每次buildSnapshot都执行
List<KTerm> termList = termMapper.lambdaQuery()
    .select(...)
    .in(KTerm::getClassId, Arrays.asList(...))
    .list(); // 全表扫描！
```

**理想**：
- 基础词表（K_TERM/K_ICD10_DICT）按版本缓存
- 只在版本变更时重新加载

### 问题3：版本判断粗糙

**现状版本计算**：
```sql
-- docs/NLP与术语中心使用手册.md
SELECT COUNT(*)||'-'||TO_CHAR(MAX(MODIFY_TIME),'YYYYMMDDHH24MISS')||'-'||'202610' AS version
FROM (
    SELECT MODIFY_TIME FROM K_TERM WHERE ...
    UNION ALL
    SELECT MODIFY_TIME FROM K_ICD10_DICT WHERE ...
    UNION ALL
    SELECT MODIFY_TIME FROM K_DICT_MAPPING_WORDS WHERE ...
    -- ... 10+ 表
)
```

**问题**：
- 修改1个同义词 → 版本变了 → 全量重建
- 无法区分"哪个表变了"

---

## 优化方案

### 方案1：增量更新机制（推荐，收益最大）

#### 核心思路
```
不重建快照，而是更新快照中的特定概念
```

#### 实现设计

**1.1 增加概念级别的更新API**

```java
// TermCenterRuntimeService.java 新增方法

/**
 * 增量更新指定概念的同义词（热更新，毫秒级）
 * 
 * @param conceptClass 概念类别（EXAM_FINDING/LAB_ABNORMAL/SYMPTOM等）
 * @param conceptCode 概念编码
 * @param synonyms 新的同义词列表
 */
public void updateConceptSynonyms(String conceptClass, String conceptCode, List<String> synonyms) {
    NlpDictSnapshot current = this.snapshot;
    if (current == null) {
        log.warn("【术语中心】快照未初始化，无法增量更新，改为全量刷新");
        forceRebuild = true;
        return;
    }
    
    // 1. 在快照中查找目标概念
    String normKey = conceptClass + "|" + TermNameUtils.normalize(conceptCode);
    NlpConcept concept = current.getConcepts().stream()
        .filter(c -> c.getConceptClass().equals(conceptClass) && c.getConceptCode().equals(conceptCode))
        .findFirst()
        .orElse(null);
    
    if (concept == null) {
        log.warn("【术语中心】概念不存在，无法增量更新：{}|{}", conceptClass, conceptCode);
        return;
    }
    
    // 2. 更新同义词（直接修改快照对象，无需copy-on-write）
    concept.setSynonyms(synonyms);
    
    // 3. 发布事件，通知NLP Parser重建AC索引（只重建，不重查数据库）
    eventPublisher.publishEvent(
        new NlpSnapshotRefreshedEvent(this, current.getDictVersion() + "-incremental"));
    
    log.info("【术语中心】增量更新概念同义词成功：{}|{}，synonyms={}", 
        conceptClass, conceptCode, synonyms.size());
}
```

**1.2 同义词保存时触发增量更新**

```java
// K_DICT_MAPPING_WORDS 的 Service 层

@Transactional
public void saveSynonym(KDictMappingWords synonym) {
    // 1. 保存到数据库
    dictMappingWordsMapper.insert(synonym);
    
    // 2. 触发增量更新
    if ("EXAM_BASIS".equals(synonym.getDictType())) {
        // 从数据库查询该code的所有同义词
        List<String> allSynonyms = dictMappingWordsMapper.queryWordsList(
            "SYNONYM_WORDS", "EXAM_BASIS").stream()
            .filter(w -> w.getWordKey().equals(synonym.getWordKey()))
            .map(KDictMappingWords::getWordValue)
            .flatMap(v -> Arrays.stream(v.split(",")))
            .collect(Collectors.toList());
        
        // 增量更新NLP快照
        termCenterRuntimeService.updateConceptSynonyms(
            "EXAM_FINDING", 
            synonym.getWordKey(), 
            allSynonyms
        );
    }
}
```

**收益**：
- ✅ 同义词修改：**毫秒级生效**（原15秒）
- ✅ 无需重查数据库
- ✅ 前端刷新按钮秒响应

---

### 方案2：分级缓存 + 智能版本判断

#### 2.1 基础词表缓存

```java
// 缓存基础词表（K_TERM/K_ICD10_DICT等，变更频率低）
private static class BaseDict {
    String version;  // 表级版本：COUNT||MAX(MODIFY_TIME)
    List<NlpConcept> concepts;
    long loadTime;
}

private Map<String, BaseDict> baseDictCache = new ConcurrentHashMap<>();

private List<NlpConcept> loadTermConceptsCached() {
    String version = computeTermDictVersion(); // SELECT COUNT(*)||MAX(MODIFY_TIME) FROM K_TERM
    
    BaseDict cached = baseDictCache.get("K_TERM");
    if (cached != null && cached.version.equals(version)) {
        log.info("【术语中心】K_TERM使用缓存，跳过数据库查询");
        return new ArrayList<>(cached.concepts); // 返回副本
    }
    
    // 缓存失效，重新加载
    List<NlpConcept> fresh = loadTermConceptsFromDB();
    baseDictCache.put("K_TERM", new BaseDict(version, fresh, System.currentTimeMillis()));
    return fresh;
}
```

#### 2.2 细粒度版本判断

```java
// 当前：一个总版本
String dictVersion = "98234-20261110093015-202610";

// 优化后：分表版本
Map<String, String> tableVersions = {
    "K_TERM": "2000-20261001120000",
    "K_ICD10_DICT": "14123-20261015093000",
    "K_LAB_SUBITEM_DICT": "2429-20261101080000",
    "K_DICT_MAPPING_WORDS": "1523-20261110101500", ← 只有这个变了
    "NEO4J_NODE": "325-20261109150000"
};

// 刷新时只重新加载变更的表
if (!cachedVersion.get("K_DICT_MAPPING_WORDS").equals(latestVersion.get("K_DICT_MAPPING_WORDS"))) {
    reloadSynonymsOnly(); // 只重新加载同义词
}
```

**收益**：
- ✅ 修改同义词：只影响同义词表，其他表命中缓存
- ✅ 耗时从15秒降到 **2-3秒**

---

### 方案3：异步分段加载（已实现，优化体验）

**当前机制**（2026-10-15已实现）：
```java
// 后台线程刷新，不阻塞请求
refresher.scheduleWithFixedDelay(this::refreshOnce, 0L, 5_000L, TimeUnit.MILLISECONDS);

// copy-on-build：先构建完再替换
synchronized (buildLock) {
    NlpDictSnapshot fresh = buildSnapshot(currentVersion);
    snapshot = fresh; // 原子替换
}
```

**进一步优化：分段加载进度条**

```java
// 前端轮询进度
GET /knowledge-dict/term-center/refresh-progress
{
    "building": true,
    "progress": 60,  // 百分比
    "currentStep": "正在加载检验项目词典...",
    "steps": [
        {"name": "症状/体征", "status": "completed", "count": 2000},
        {"name": "疾病", "status": "completed", "count": 14123},
        {"name": "检验项", "status": "loading", "count": 1500}, ← 当前
        {"name": "检查所见", "status": "pending"},
        {"name": "AC索引重建", "status": "pending"}
    ]
}
```

**收益**：
- ✅ 用户可见进度，不焦虑
- ✅ 可判断是否卡住

---

### 方案4：本地文件缓存优化（已实现，可优化）

**当前机制**：
```java
// application.yml
nlp:
  term-center:
    snapshot-cache-file: data/nlp/dict-snapshot.json
```

**优化点**：
```java
// 1. 压缩缓存文件（9万概念 ~50MB JSON → ~5MB GZIP）
private void saveSnapshotToFile(NlpDictSnapshot snapshot) {
    String json = JSON.toJSONString(snapshot);
    try (GZIPOutputStream gzip = new GZIPOutputStream(
            new FileOutputStream(snapshotCacheFile))) {
        gzip.write(json.getBytes(StandardCharsets.UTF_8));
    }
}

// 2. 懒加载同义词（按需解压）
class NlpConcept {
    String conceptCode;
    String conceptName;
    byte[] compressedSynonyms; // 延迟解压
    
    public List<String> getSynonyms() {
        if (synonyms == null) {
            synonyms = decompress(compressedSynonyms);
        }
        return synonyms;
    }
}
```

**收益**：
- ✅ 缓存文件缩小90%
- ✅ 启动加载快10倍

---

## 实施优先级

### P0：增量更新机制（1-2天）
**收益**：同义词修改秒级生效  
**工作量**：
1. 新增 `updateConceptSynonyms` 方法
2. 在同义词保存后调用
3. 前端增加"快速刷新"按钮

### P1：分级缓存（1天）
**收益**：全量刷新从15秒降到3秒  
**工作量**：
1. 实现 `baseDictCache`
2. 分表版本判断
3. 缓存失效策略

### P2：进度可视化（0.5天）
**收益**：改善用户体验  
**工作量**：
1. 后端记录加载步骤
2. 前端轮询进度接口
3. 显示进度条

### P3：文件缓存压缩（0.5天）
**收益**：启动加载快10倍  
**工作量**：压缩/解压逻辑

---

## 验收标准

| 场景 | 当前耗时 | 优化后 | 方案 |
|------|---------|--------|------|
| **修改1个同义词** | 15秒 | **< 100ms** | P0增量更新 |
| **新增10个ExamBasis** | 15秒 | **3秒** | P1分级缓存 |
| **全量重建（版本升级）** | 15秒 | **8秒** | P1缓存+P3压缩 |
| **启动预热** | 60秒 | **6秒** | P3文件缓存压缩 |

---

## 快速修复方案（临时）

### 方案A：提高刷新频率阈值

```yaml
# application.yml
nlp:
  term-center:
    # 当前：任何表变更都触发刷新
    # 改为：仅同义词表变更时立即刷新，其他表延迟合并
    auto-refresh-delay-ms: 300000  # 5分钟内的变更合并一次刷新
```

### 方案B：手动触发 vs 自动轮询

**当前**：5秒轮询版本，发现变化立即刷新  
**优化**：
- 默认关闭自动刷新
- 用户点击"刷新快照"才执行
- 或定时刷新（如每天凌晨3点）

```java
@Scheduled(cron = "0 0 3 * * ?") // 凌晨3点
public void scheduledRefresh() {
    if (!manualRefreshOnly) {
        forceRebuild = true;
    }
}
```

---

## 相关代码位置

| 文件 | 关键方法 | 行号 |
|------|---------|------|
| `TermCenterRuntimeService.java` | `buildSnapshot` | 505 |
| `TermCenterRuntimeService.java` | `refreshOnce` | 178 |
| `TermCenterRuntimeService.java` | `loadFindingConcepts` | 703 |
| `nlp-debug.vue` | `refreshSnapshot` | 735 |
| `application.yml` | `snapshot-cache-file` | - |

---

**最后更新**: 2026-11-10  
**优先级**: P0增量更新 → 立即实施，解决核心痛点
