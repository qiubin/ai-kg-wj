"""Knowledge packs — persistent editor categories upgraded into packs.

一个包 = 模板管理分组 + 字典作用域 + 默认抽取模板：

- ``categories_json``：包生效的字典 category 集合（镜像表 category 值），
  含本地 category（exam_basis）。P2 起作为 DictMatcher 的包级白名单。
- ``dict_sources_json``：可从业务库一键导入的源枚举名（dict_sources.py 口径）。
- ``default_template_id``：抽取入口选包时的默认图谱模板；空则要求显式选模板。

「公共」组保持纯编辑分组（不绑字典），避免所有分组都被迫升级成包。
"""

import json
import sqlite3
import uuid

from app.db.schema import ensure_once

# 疾病包字典域：8 个 Oracle 字典源 + 本地 exam_basis 所见字典。
_DISEASE_SOURCES = [
    "ICD10_DICT", "KNOWLEDGE_DRUG", "KNOWLEDGE_SYMPTOM",
    "KNOWLEDGE_LAB_ITEM", "KNOWLEDGE_LAB_SUBITEM", "KNOWLEDGE_EXAM",
    "KNOWLEDGE_TREATMENT", "KNOWLEDGE_OPERATION",
]
_DISEASE_CATEGORIES = [
    "disease", "drug", "symptom", "lab", "lab_subitem",
    "exam", "exam_basis", "treatment", "procedure",
]


class GraphTemplateGroupService:
    def __init__(self, db):
        self.db = db
        ensure_once(db.path, 'graph-template-groups', self._create_table)

    def _create_table(self):
        with self.db.connect() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS graph_template_groups ('
                'id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, '
                'sort_order INTEGER NOT NULL, '
                'categories_json TEXT NOT NULL DEFAULT \'[]\', '
                'dict_sources_json TEXT NOT NULL DEFAULT \'[]\', '
                'default_template_id TEXT, '
                'description TEXT NOT NULL DEFAULT \'\')'
            )
            # 旧库迁移：建表早于包配置列的库补列（幂等）。
            cols = {row['name'] for row in conn.execute('PRAGMA table_info(graph_template_groups)')}
            for col, ddl in (
                ('categories_json', "ALTER TABLE graph_template_groups ADD COLUMN categories_json TEXT NOT NULL DEFAULT '[]'"),
                ('dict_sources_json', "ALTER TABLE graph_template_groups ADD COLUMN dict_sources_json TEXT NOT NULL DEFAULT '[]'"),
                ('default_template_id', 'ALTER TABLE graph_template_groups ADD COLUMN default_template_id TEXT'),
                ('description', "ALTER TABLE graph_template_groups ADD COLUMN description TEXT NOT NULL DEFAULT ''"),
                ('enabled_rule_categories_json', "ALTER TABLE graph_template_groups ADD COLUMN enabled_rule_categories_json TEXT NOT NULL DEFAULT '[]'"),
            ):
                if col not in cols:
                    conn.execute(ddl)
            conn.executemany(
                'INSERT OR IGNORE INTO graph_template_groups'
                '(id, name, sort_order, categories_json, dict_sources_json, description) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                [
                    ('disease', '疾病', 10, json.dumps(_DISEASE_CATEGORIES), json.dumps(_DISEASE_SOURCES),
                     '疾病域整包：图谱模板 + 全套西医字典'),
                    ('tcm', '中医', 20, '["tcm"]', '["TCM_KNOWLEDGE"]',
                     '中医整包：字典源为业务库 K_KNOWLEDGE TYPE=24（方剂/中成药）'),
                    ('shared', '公共', 30, '[]', '[]', '纯编辑分组，不参与抽取'),
                ],
            )
            if 'enabled_rule_categories_json' not in cols:
                conn.execute(
                    "UPDATE graph_template_groups SET enabled_rule_categories_json = ? WHERE id = 'disease'",
                    (json.dumps(['suspected', 'differential']),),
                )
            # 已存在的种子行（旧库）补上包配置，用户自建分组不动。
            conn.execute(
                "UPDATE graph_template_groups SET categories_json = ?, dict_sources_json = ? "
                "WHERE id = 'disease' AND categories_json = '[]'",
                (json.dumps(_DISEASE_CATEGORIES), json.dumps(_DISEASE_SOURCES)),
            )
            conn.execute(
                "UPDATE graph_template_groups SET categories_json = '[\"tcm\"]', dict_sources_json = '[\"TCM_KNOWLEDGE\"]' "
                "WHERE id = 'tcm' AND categories_json = '[]'",
            )
            # 若存在内置中药处方图谱模板且中医包未配置默认入口，幂等补齐默认入口
            has_tpl_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_templates'"
            ).fetchone()
            if has_tpl_table:
                has_tcm_tpl = conn.execute(
                    "SELECT 1 FROM knowledge_templates WHERE id = 'tpl_biz_TcmPrescription' AND template_type = 'graph'"
                ).fetchone()
                if has_tcm_tpl:
                    conn.execute(
                        "UPDATE graph_template_groups SET default_template_id = 'tpl_biz_TcmPrescription' "
                        "WHERE id = 'tcm' AND (default_template_id IS NULL OR default_template_id = '')"
                    )

    @staticmethod
    def _name(name):
        name = name.strip()
        if not name or len(name) > 40:
            raise ValueError('分类名称需为 1–40 个字符')
        return name

    @staticmethod
    def _row_out(row) -> dict:
        def _loads(raw, default):
            try:
                value = json.loads(raw or default)
                return value if isinstance(value, list) else default
            except ValueError:
                return default
        return {
            'id': row['id'],
            'name': row['name'],
            'categories': _loads(row['categories_json'], []),
            'dict_sources': _loads(row['dict_sources_json'], []),
            'default_template_id': row['default_template_id'] or '',
            'description': row['description'] or '',
            'enabled_rule_categories': _loads(row['enabled_rule_categories_json'], []),
            'is_builtin': row['id'] in ('disease', 'tcm', 'shared'),
        }

    def list_groups(self):
        with self.db.connect() as conn:
            return [
                self._row_out(row) for row in conn.execute(
                    'SELECT * FROM graph_template_groups ORDER BY sort_order, id'
                )
            ]

    def get_group(self, group_id: str) -> dict:
        with self.db.connect() as conn:
            row = conn.execute(
                'SELECT * FROM graph_template_groups WHERE id = ?', (group_id,)
            ).fetchone()
        if row is None:
            raise KeyError('分类不存在')
        return self._row_out(row)

    @staticmethod
    def _pack_config(payload: dict | None) -> tuple[list[str], list[str], str, str]:
        payload = payload or {}
        categories = [str(c).strip() for c in payload.get('categories') or [] if str(c).strip()]
        sources = [str(s).strip() for s in payload.get('dict_sources') or [] if str(s).strip()]
        default_template = str(payload.get('default_template_id') or '').strip()
        description = str(payload.get('description') or '').strip()[:200]
        # 回归背景：dict_sources 非空而 categories 为空时，空类别名单会让
        # 包级白名单整体失效（中医包挂上西医码域之类的错配）；未知源编码
        # 多为手滑拼错，静默落库后 readiness 只会静默跳过。
        if sources and not categories:
            raise ValueError('配置了字典源时类别名单不能为空（空名单会使包级白名单失效）')
        if sources:
            from app.services import dict_sources as _dict_sources
            known = set(_dict_sources.all_source_codes())
            unknown = [s for s in sources if s not in known]
            if unknown:
                raise ValueError(f'未知字典源编码：{", ".join(unknown)}')
        return categories, sources, default_template, description

    def create_group(self, name, config: dict | None = None):
        name = self._name(name)
        rule_categories = self._rule_categories((config or {}).get('enabled_rule_categories', []))
        categories, sources, default_template, description = self._pack_config(config)
        self._check_default_template(default_template)
        group_id = f'group_{uuid.uuid4().hex[:12]}'
        try:
            with self.db.connect() as conn:
                conn.execute(
                    'INSERT INTO graph_template_groups'
                    '(id, name, sort_order, categories_json, dict_sources_json, default_template_id, description, enabled_rule_categories_json) '
                    'SELECT ?, ?, COALESCE(MAX(sort_order), 0) + 10, ?, ?, ?, ?, ? FROM graph_template_groups',
                    (group_id, name, json.dumps(categories), json.dumps(sources),
                     default_template or None, description, json.dumps(rule_categories)),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError('该分类名称已存在') from exc
        return self.get_group(group_id)

    @staticmethod
    def _rule_categories(value) -> list[str]:
        if not isinstance(value, list) or any(c not in ('suspected', 'differential') for c in value):
            raise ValueError('规则类型仅支持疑似疾病（suspected）和鉴别诊断（differential）')
        return list(dict.fromkeys(value))

    def _check_default_template(self, default_template: str) -> None:
        """回归背景：default_template_id 悬空引用会让抽取入口按包取默认模板时 404。"""
        if not default_template:
            return
        with self.db.connect() as conn:
            # 纯分组库（无模板表，如分组脚本独立跑）无从校验，跳过。
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_templates'"
            ).fetchone()
            if not has_table:
                return
            row = conn.execute(
                "SELECT template_type FROM knowledge_templates WHERE id = ?",
                (default_template,),
            ).fetchone()
        if row is None or row['template_type'] != 'graph':
            raise ValueError(f'default_template_id 指向的图谱模板不存在：{default_template}')

    def update_group(self, group_id, name: str | None = None, config: dict | None = None):
        """改名和/或局部更新包配置。未传入的字段保持数据库原值，不再误清空。"""
        existing = self.get_group(group_id)  # KeyError('分类不存在') if missing
        sets, params = [], []
        if name is not None:
            sets.append('name = ?')
            params.append(self._name(name))
        if config is not None:
            if 'enabled_rule_categories' in config:
                sets.append('enabled_rule_categories_json = ?')
                params.append(json.dumps(self._rule_categories(config['enabled_rule_categories'])))
            merged_cfg = {
                'categories': config['categories'] if 'categories' in config else existing['categories'],
                'dict_sources': config['dict_sources'] if 'dict_sources' in config else existing['dict_sources'],
                'default_template_id': (
                    config['default_template_id']
                    if 'default_template_id' in config
                    else existing['default_template_id']
                ),
                'description': config['description'] if 'description' in config else existing['description'],
            }
            if group_id in ('disease', 'tcm'):
                # 内置包的字典域是抽取白名单的权威口径，清空会让包退化为
                # 空壳（选包抽取 = 无码域），直接拒绝；改名/换默认模板不受限。
                if not (
                    [c for c in merged_cfg.get('categories') or [] if str(c).strip()]
                    or [s for s in merged_cfg.get('dict_sources') or [] if str(s).strip()]
                ):
                    raise ValueError('内置包必须绑定字典域，不能清空')
            categories, sources, default_template, description = self._pack_config(merged_cfg)
            self._check_default_template(default_template)
            sets.extend(['categories_json = ?', 'dict_sources_json = ?',
                         'default_template_id = ?', 'description = ?'])
            params.extend([json.dumps(categories), json.dumps(sources),
                           default_template or None, description])
        if not sets:
            return existing
        params.append(group_id)
        try:
            with self.db.connect() as conn:
                updated = conn.execute(
                    f'UPDATE graph_template_groups SET {", ".join(sets)} WHERE id = ?', params
                ).rowcount
                if not updated:
                    raise KeyError('分类不存在')
        except sqlite3.IntegrityError as exc:
            raise ValueError('该分类名称已存在') from exc
        return self.get_group(group_id)

    def rename_group(self, group_id, name):
        return self.update_group(group_id, name=name)

    def pack_readiness(self, group_id: str) -> dict:
        """包内字典就绪度：每个 category 的镜像行数 + 源导入状态。

        抽取入口据此前置告警——字典没导入时抽取不会失败，但节点会因
        挂不上码整批 pending（basis_no_dict_code），提前看到比事后排查强。
        """
        from app.services import dict_sources

        group = self.get_group(group_id)
        categories = list(dict.fromkeys(group['categories']))
        counts: dict[str, int] = {}
        if categories:
            placeholders = ','.join('?' * len(categories))
            with self.db.connect() as conn:
                try:
                    rows = conn.execute(
                        f'SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms '
                        f'WHERE category IN ({placeholders}) GROUP BY category',
                        categories,
                    )
                    counts = {row['category']: row['n'] for row in rows}
                except sqlite3.OperationalError:
                    # nlp_lexicon_terms 由 exam_basis_dict/dict 导入建表；
                    # 干净库上还没建表 = 全部未导入，不算错误。
                    counts = {}
        sources = []
        # 回归背景：未知 dict_source 编码此前静默 continue，配置错了的包
        # 在 readiness 上看不到任何异常——改为 warnings 透传给前端。
        warnings = []
        for code in group['dict_sources']:
            source = dict_sources.get_source(code)
            if source is None:
                warnings.append(f'未知字典源编码：{code}')
                continue
            sources.append({
                'code': code,
                'label': source.label,
                'category': source.category,
                'imported': counts.get(source.category, 0) > 0,
            })
        return {
            'group_id': group_id,
            'name': group['name'],
            'categories': [
                {'category': c, 'rows': counts.get(c, 0), 'ready': counts.get(c, 0) > 0}
                for c in categories
            ],
            'sources': sources,
            'warnings': warnings,
            'default_template_id': group['default_template_id'],
        }

    # 归包兜底口径与前端 graphTemplateGroups.ts / 同步脚本一致：
    # 历史/业务库同步模板可能没写 management_group。
    _SHARED_CLASSES = {'Alias', 'CLINICAL_GUIDELINES', 'PopulationStratum', 'FILL_INDICATORS'}
    _TCM_CLASSES = {'TcmPrescription'}

    def _pack_templates(self, group_id: str) -> list[dict]:
        import json as _json

        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        matched = []
        for row in rows:
            try:
                payload = _json.loads(row['payload_json'] or '{}')
            except ValueError:
                continue
            saved = payload.get('management_group')
            if saved == group_id:
                matched.append(payload)
                continue
            if saved:
                continue  # 显式归属别的包：不抢
            classes = payload.get('node_classes') or []
            root = classes[0] if classes else {}
            code = str(root.get('classCode') or root.get('class_code') or root.get('code') or '')
            inferred = 'shared' if code in self._SHARED_CLASSES else (
                'tcm' if code in self._TCM_CLASSES else 'disease')
            if inferred == group_id:
                matched.append(payload)
        return matched

    def pack_stats(self, group_id: str) -> dict:
        """包资产统计：模板数 + active 节点/关系数 + 字典词条数。

        节点/关系按**类别归属**统计（包内模板声明的类/关系编码集合），
        不依赖抽取时记录的 pack_id——历史数据同样可算；跨包共享类
        （如 Drug）会在多个包重复计数，页面注明口径即可。
        """
        import json as _json

        templates = self._pack_templates(group_id)
        class_codes: set[str] = set()
        relation_codes: set[str] = set()
        for payload in templates:
            for nc in payload.get('node_classes') or []:
                code = str(nc.get('classCode') or nc.get('class_code') or nc.get('code') or '').strip()
                if code:
                    class_codes.add(code)
            for rt in payload.get('relation_templates') or []:
                code = str(rt.get('relationCode') or rt.get('relation_code') or '').strip()
                if code:
                    relation_codes.add(code)

        nodes = relationships = 0
        with self.db.connect() as conn:
            if class_codes:
                ph = ','.join('?' * len(class_codes))
                nodes = conn.execute(
                    f'SELECT COUNT(*) FROM kg_nodes WHERE status = \'active\' AND label IN ({ph})',
                    sorted(class_codes),
                ).fetchone()[0]
            if relation_codes:
                ph = ','.join('?' * len(relation_codes))
                relationships = conn.execute(
                    f'SELECT COUNT(*) FROM kg_relationships WHERE status = \'active\' AND relation_type IN ({ph})',
                    sorted(relation_codes),
                ).fetchone()[0]
        readiness = self.pack_readiness(group_id)
        return {
            'group_id': group_id,
            'templates': len(templates),
            'class_count': len(class_codes),
            'relation_count': len(relation_codes),
            'nodes': nodes,
            'relationships': relationships,
            'dict_terms': sum(c['rows'] for c in readiness['categories']),
        }

    def delete_group(self, group_id: str) -> dict:
        """删除知识包：内置包拒删；非空包（仍有模板挂靠）拒删。

        模板背后连着已抽取的图谱数据，级联删除破坏面过大——先清空
        （删模板或改归属）再删包。
        """
        if group_id in ('disease', 'tcm', 'shared'):
            raise ValueError('内置知识包不可删除')
        if self._pack_templates(group_id):
            raise ValueError('该包下仍有图谱模板，请先删除模板或修改其归属分组')
        with self.db.connect() as conn:
            deleted = conn.execute(
                'DELETE FROM graph_template_groups WHERE id = ?', (group_id,)
            ).rowcount
            if not deleted:
                raise KeyError('分类不存在')
        return {'deleted': group_id}
