"""Persistent editor categories, independent from graph classes and relationships."""
import sqlite3
import uuid

from app.db.schema import ensure_once


class GraphTemplateGroupService:
    def __init__(self, db):
        self.db = db
        ensure_once(db.path, 'graph-template-groups', self._create_table)

    def _create_table(self):
        with self.db.connect() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS graph_template_groups ('
                'id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, '
                'sort_order INTEGER NOT NULL)'
            )
            conn.executemany(
                'INSERT OR IGNORE INTO graph_template_groups(id, name, sort_order) VALUES (?, ?, ?)',
                [('disease', '疾病', 10), ('tcm', '中医', 20), ('shared', '公共', 30)],
            )

    @staticmethod
    def _name(name):
        name = name.strip()
        if not name or len(name) > 40:
            raise ValueError('分类名称需为 1–40 个字符')
        return name

    def list_groups(self):
        with self.db.connect() as conn:
            return [dict(row) for row in conn.execute(
                'SELECT id, name FROM graph_template_groups ORDER BY sort_order, id'
            )]

    def create_group(self, name):
        name = self._name(name)
        group_id = f'group_{uuid.uuid4().hex[:12]}'
        try:
            with self.db.connect() as conn:
                conn.execute(
                    'INSERT INTO graph_template_groups(id, name, sort_order) '
                    'SELECT ?, ?, COALESCE(MAX(sort_order), 0) + 10 FROM graph_template_groups',
                    (group_id, name),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError('该分类名称已存在') from exc
        return {'id': group_id, 'name': name}

    def rename_group(self, group_id, name):
        name = self._name(name)
        try:
            with self.db.connect() as conn:
                updated = conn.execute(
                    'UPDATE graph_template_groups SET name = ? WHERE id = ?', (name, group_id)
                ).rowcount
                if not updated:
                    raise KeyError('分类不存在')
        except sqlite3.IntegrityError as exc:
            raise ValueError('该分类名称已存在') from exc
        return {'id': group_id, 'name': name}
