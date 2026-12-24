-- SQLite 只读核对。传入同一病种的根节点 ID、任务 ID 和字典码。
-- 复核其他任务时，须先确认文档集合与抽取范围可比。来源时间只作排查线索。
WITH params(root_id, job_id, disease_code) AS (
    VALUES ('kg_node_75fc6cae7ebd', 'job_a27572154a93', 'I42.200')
),
job AS (
    SELECT p.*, j.created_at AS started, j.updated_at AS finished
    FROM params p JOIN knowledge_extraction_jobs j ON j.id = p.job_id
    WHERE j.status = 'success'
),
refs AS (
    SELECT b.edge_id AS id, 'standard' AS kind
    FROM basis_standards b JOIN job j ON j.disease_code = b.disease_code
    WHERE b.status <> 'rejected'
    UNION
    SELECT e.value, 'rule'
    FROM generated_rules g JOIN job j ON j.disease_code = g.disease_code
    JOIN json_each(g.source_edge_ids) e
    WHERE g.status <> 'rejected'
),
last_seen AS (
    SELECT rel_id, MAX(updated_at) AS latest FROM kg_rel_sources GROUP BY rel_id
),
direct AS (
    SELECT r.id, r.relation_type, r.status,
           CASE WHEN r.start_node_id = j.root_id THEN r.end_node_id ELSE r.start_node_id END AS neighbor,
           CASE WHEN r.start_node_id = j.root_id AND r.relation_type IN (
               'DISEASE_HAS_EXAM_BASIS', 'DISEASE_HAS_LAB_BASIS',
               'HAS_SYMPTOM', 'DISEASE_HAS_DIFFERENTIAL'
           ) THEN 1 ELSE 0 END AS in_scope,
           CASE WHEN s.latest IS NULL THEN '无来源'
                WHEN s.latest < j.started THEN '早于任务'
                WHEN s.latest <= j.finished THEN '任务期间'
                ELSE '晚于任务' END AS source_time,
           EXISTS (SELECT 1 FROM refs WHERE id = r.id AND kind = 'standard') AS by_standard,
           EXISTS (SELECT 1 FROM refs WHERE id = r.id AND kind = 'rule') AS by_rule
    FROM job j JOIN kg_relationships r ON j.root_id IN (r.start_node_id, r.end_node_id)
    LEFT JOIN last_seen s ON s.rel_id = r.id
    WHERE r.status IN ('active', 'pending')
),
detail AS (
    SELECT d.*, CASE WHEN n.status IN ('active','pending') AND d.neighbor <> j.root_id
                     THEN d.neighbor END AS visible_node
    FROM direct d CROSS JOIN job j LEFT JOIN kg_nodes n ON n.id = d.neighbor
),
groups AS (
    SELECT '1 总计' AS dimension, '全部直连' AS bucket, * FROM detail
    UNION ALL
    SELECT '2 用途', CASE in_scope WHEN 1 THEN '规则输入类型' ELSE '其他类型' END, * FROM detail
    UNION ALL
    SELECT '3 最近来源', source_time, * FROM detail
    UNION ALL
    SELECT '4 用途与来源', CASE in_scope WHEN 1 THEN '规则输入类型' ELSE '其他类型' END
                           || ' / ' || source_time, * FROM detail
    UNION ALL
    SELECT '5 关系类型', relation_type, * FROM detail
)
SELECT dimension, bucket, COUNT(*) AS edges, COUNT(DISTINCT visible_node) AS neighbors,
       SUM(status = 'active') AS active_edges, SUM(status = 'pending') AS pending_edges,
       SUM(by_standard) AS standard_refs, SUM(by_rule) AS rule_refs,
       SUM(by_standard OR by_rule) AS any_refs
FROM groups GROUP BY dimension, bucket ORDER BY dimension, edges DESC, bucket;
