"""Rule generation policy, resolved from each document's latest graph extraction.

Extraction data is unchanged. Historical jobs without pack_id use their template's
management group; sources predating extraction jobs retain the disease defaults.
"""

import json

from app.services.graph_template_group_service import GraphTemplateGroupService


class PackRulePolicy:
    def __init__(self, db):
        self.packs = {g['id']: set(g['enabled_rule_categories'])
                      for g in GraphTemplateGroupService(db).list_groups()}
        self.doc_packs: dict[str, str] = {}
        with db.connect() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            templates = {}
            if 'knowledge_templates' in tables:
                for row in conn.execute("SELECT id, payload_json FROM knowledge_templates WHERE template_type='graph'"):
                    payload = json.loads(row['payload_json'] or '{}')
                    group = str(payload.get('management_group') or '').split('/')[0]
                    classes = payload.get('node_classes') or payload.get('nodeClasses') or []
                    root = classes[0] if classes else {}
                    code = root.get('classCode') or root.get('class_code') or root.get('code')
                    templates[row['id']] = group or (
                        'tcm' if code == 'TcmPrescription' else
                        'shared' if code in GraphTemplateGroupService._SHARED_CLASSES else 'disease'
                    )
            if 'knowledge_extraction_jobs' not in tables:
                return
            # created_at identifies the extraction, updated_at also changes on retry/heartbeat.
            jobs = conn.execute(
                "SELECT * FROM knowledge_extraction_jobs WHERE graph_template_id IS NOT NULL "
                "AND status NOT IN ('failed', 'cancelled') ORDER BY created_at DESC, id DESC"
            ).fetchall()
            jobs_by_id = {r['id']: dict(r) for r in jobs}
            for row in jobs:
                job = dict(row)
                parent = jobs_by_id.get(job['id'].split(':')[0], {})
                pack = job.get('pack_id') or parent.get('pack_id') or templates.get(job['graph_template_id'], 'disease')
                docs = json.loads(job.get('doc_ids_json') or '[]') or [job['doc_id']]
                for doc in docs:
                    self.doc_packs.setdefault(str(doc), pack)

    def allows(self, doc_id, category: str) -> bool:
        pack = self.doc_packs.get(str(doc_id or ''), 'disease')
        return category in self.packs.get(pack, set())

    def allows_rule(self, rule: dict, category: str) -> bool:
        docs = {leaf.get('source_doc_id') for leaf in rule.get('leaves', []) if leaf.get('source_doc_id')}
        if rule.get('doc_id'):
            docs.add(rule['doc_id'])
        return all(self.allows(doc, category) for doc in (docs or {None}))
