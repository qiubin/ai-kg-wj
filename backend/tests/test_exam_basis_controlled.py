# -*- coding: utf-8 -*-
"""受控抽取（2026-11）回归：ExamBasis 本地所见字典 + 依据码域闸。

覆盖：
1. exam_basis_dict：CSV 解析、镜像幂等播种、名/别名→canonical 查询；
2. dict_matcher：ExamBasis → category=exam_basis 接线；
3. 依据节点码域闸：LabBasis/ExamBasis 无 dict_term_code → pending +
   basis_no_dict_code；ExamBasis 锚到 canonical → dict_term_code=canonical_code；
4. 同步侧 EXAM_BASIS 别名回写：upsert 语义（已有行合并、新行 INSERT）。
"""

import importlib.util
import json
import sqlite3
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def _make_db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "test.db")
    conn.execute(
        "CREATE TABLE nlp_lexicon_terms ("
        "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', "
        "term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
        "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', "
        "is_core INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    return conn


class _DbStub:
    """DictMatcher/ExamBasisDict 需要的 db.connect() 上下文协议。"""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def connect(self):
        return _ConnCtx(self._conn)


class _ConnCtx:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def __enter__(self):
        self._conn.row_factory = sqlite3.Row
        return self._conn

    def __exit__(self, *exc):
        return False


class ExamBasisDictTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = Path(tempfile.mkdtemp())
        self.conn = _make_db(self.tmp)
        self.db = _DbStub(self.conn)

        from app.services import exam_basis_dict

        exam_basis_dict.ExamBasisDict.invalidate()
        self.mod = exam_basis_dict

        # 最小 canonical CSV（覆盖 名/别名/规则行过滤）
        self.csv = self.tmp / "norm.csv"
        self.csv.write_text(
            "canonical_code,canonical_name,aliases,category,note\n"
            "st段抬高(弓背向上),ST段抬高(弓背向上),ST段抬高|ST段弓背向上型抬高,EXAM,心梗特征\n"
            "病理性q波,病理性Q波,异常Q波|Q波,EXAM,\n"
            "1,名称含 ST段 的只能是 ExamBasis,,RULE,规则行必须被过滤\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.conn.close()
        self.mod.ExamBasisDict.invalidate()

    def test_csv_rows_parse_and_filter_rules(self):
        rows = self.mod.load_csv_rows(self.csv)
        codes = {r["code"] for r in rows}
        self.assertEqual(codes, {"st段抬高(弓背向上)", "病理性q波"})
        q = next(r for r in rows if r["code"] == "病理性q波")
        self.assertEqual(q["aliases"], ["异常Q波", "Q波"])

    def test_seed_idempotent_and_lookup(self):
        stats1 = self.mod.seed_into_mirror(self.db, self.csv)
        self.assertEqual(stats1["seeded"], 2)
        stats2 = self.mod.seed_into_mirror(self.db, self.csv)
        self.assertEqual(stats2["seeded"], 0)
        self.assertEqual(stats2["updated"], 2)

        self.mod.ExamBasisDict.invalidate()
        # 标准名、别名、全角/带空格写法都归到同一 canonical
        for surface in ("ST段抬高(弓背向上)", "ST段弓背向上型抬高", "ＳＴ段抬高"):
            hit = self.mod.ExamBasisDict.lookup(self.db, surface)
            self.assertIsNotNone(hit, surface)
            self.assertEqual(hit[0], "st段抬高(弓背向上)")
            self.assertEqual(hit[1], "ST段抬高(弓背向上)")
        # 别名「Q波」→ 病理性Q波
        hit = self.mod.ExamBasisDict.lookup(self.db, "Q波")
        self.assertEqual(hit[0], "病理性q波")
        # 未登记写法 → None（闸门依据此落 pending）
        self.assertIsNone(self.mod.ExamBasisDict.lookup(self.db, "室性早搏"))
        self.assertEqual(len(self.mod.ExamBasisDict.all_codes(self.db)), 2)


class MatcherWiringTest(unittest.TestCase):
    def test_exam_basis_label_mapped(self):
        import tempfile

        from app.db.database import Database
        from app.services import dict_bindings
        from app.services.dict_identity import dict_identity_for

        db = Database(Path(tempfile.mkdtemp()) / "bindings.db")
        # 类 → category 绑定在 dict_bindings 表里（迁移前是代码常量）。
        self.assertEqual(dict_bindings.binding_for(db, "ExamBasis").category, "exam_basis")
        self.assertEqual(dict_bindings.binding_for(db, "ExamObservation").category, "exam_basis")
        # 不挂业务库码：dict_code 为空 → 该 category 的词条不进自动机，
        # 码由本地 ExamBasisDict 给。
        self.assertEqual(dict_bindings.binding_for(db, "ExamBasis").dict_code, "")
        # ExamBasis 无业务库字典身份：dict_identity 维持 None（DICT_ID 不写）
        self.assertIsNone(dict_identity_for("ExamBasis"))


def _load_service():
    spec = importlib.util.spec_from_file_location(
        "bss", BACKEND / "app" / "services" / "business_sync_service.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("bss", mod)
    spec.loader.exec_module(mod)
    return mod


class AliasWritebackTest(unittest.TestCase):
    def test_upsert_merge_semantics(self):
        mod = _load_service()
        svc = mod.BusinessSyncService.__new__(mod.BusinessSyncService)

        import tempfile

        tmp = Path(tempfile.mkdtemp())
        conn = _make_db(tmp)
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
            "VALUES ('t1', 'st段抬高(弓背向上)', 'ST段抬高(弓背向上)', ?, 'exam_basis', 'now', 'now')",
            (json.dumps(["ST段弓背向上型抬高"], ensure_ascii=False),),
        )
        conn.commit()
        svc.db = _DbStub(conn)

        calls: list[tuple[str, tuple]] = []

        class Cur:
            def execute(self, sql, params=None):
                calls.append((sql, params))
                if sql.startswith("SELECT WORD_VALUE"):
                    self._existing = "ST段抬高(弓背向上)"  # 业务侧已有行：仅标准名
                return None

            def fetchone(self):
                return (self._existing,) if hasattr(self, "_existing") else None

        nodes = [{"label": "ExamBasis", "name": "ST段抬高(弓背向上)",
                  "dict_term_code": "st段抬高(弓背向上)",
                  "evidence_json": json.dumps({"aliases": ["新写的抬高"]})}]
        stats = svc._sync_exam_basis_aliases(Cur(), nodes)

        # 已有行 → 合并 UPDATE；无新 code 的 INSERT 不发生（只有 1 个 code）
        self.assertEqual(stats, {"codes": 1, "inserted": 0, "updated": 1, "written": 1})
        update_sql = next(s for s, _ in calls if s.startswith("UPDATE"))
        params = next(p for s, p in calls if s.startswith("UPDATE"))
        merged = set(params[0].split(","))
        # 合并业务已有和镜像别名，抽取证据中的新写法要经过字典审核。
        self.assertEqual(
            merged, {"ST段抬高(弓背向上)", "ST段弓背向上型抬高"}
        )
        self.assertIn("K_DICT_MAPPING_WORDS", update_sql)
        conn.close()

    def test_local_exam_basis_synonyms_are_published_too(self):
        """同义词页给检查所见补的本地别名是审过的，一并发布；停用的和别的类别的不发。"""
        mod = _load_service()
        svc = mod.BusinessSyncService.__new__(mod.BusinessSyncService)

        import tempfile

        tmp = Path(tempfile.mkdtemp())
        conn = _make_db(tmp)
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
            "VALUES ('t1', 'st段抬高', 'ST段抬高', '[]', 'exam_basis', 'now', 'now')",
        )
        conn.execute(
            "CREATE TABLE dict_synonyms (category TEXT, target_code TEXT, synonym TEXT, enabled INTEGER)"
        )
        conn.executemany(
            "INSERT INTO dict_synonyms VALUES (?, ?, ?, ?)",
            [
                ("exam_basis", "st段抬高", "ST段弓背向上", 1),
                ("exam_basis", "st段抬高", "已停用的写法", 0),
                ("lab_subitem", "S100423", "不属于检查所见", 1),
            ],
        )
        conn.commit()
        svc.db = _DbStub(conn)

        calls: list[tuple[str, tuple]] = []

        class Cur:
            def execute(self, sql, params=None):
                calls.append((sql, params))
                return None

            def fetchone(self):
                return None

        stats = svc._sync_exam_basis_aliases(
            Cur(), [{"label": "ExamBasis", "name": "ST段抬高", "dict_term_code": "st段抬高", "evidence_json": "{}"}],
        )
        self.assertEqual(stats, {"codes": 1, "inserted": 1, "updated": 0, "written": 1})
        written = " ".join(
            str(p) for s, p in calls if s.startswith(("INSERT", "UPDATE")) for p in (p or ())
        )
        self.assertIn("ST段弓背向上", written)
        self.assertNotIn("已停用的写法", written)
        self.assertNotIn("不属于检查所见", written)
        conn.close()


if __name__ == "__main__":
    unittest.main()
