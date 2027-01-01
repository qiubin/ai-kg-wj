"""SQLite-backed dictionary store for H5 tag rules (action dicts & local condition dicts)."""


def ensure_tables_and_seed(db, action_seed: dict, local_seed: dict) -> None:
    with db.connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS tag_action_dicts(
            key TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            action_type TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tag_action_items(
            dict_key TEXT NOT NULL,
            id TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            action_type TEXT NOT NULL,
            exec_mode TEXT NOT NULL DEFAULT 'manual_confirm',
            require_reason INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(dict_key, id),
            FOREIGN KEY(dict_key) REFERENCES tag_action_dicts(key) ON DELETE CASCADE
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tag_local_dicts(
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            code TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tag_local_options(
            dict_id TEXT NOT NULL,
            id TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(dict_id, id),
            FOREIGN KEY(dict_id) REFERENCES tag_local_dicts(id) ON DELETE CASCADE
        )""")

        if conn.execute("SELECT count(*) FROM tag_action_dicts").fetchone()[0] == 0:
            for di, (key, d) in enumerate(action_seed.items()):
                conn.execute(
                    "INSERT INTO tag_action_dicts(key,label,action_type,enabled,sort_order) VALUES(?,?,?,1,?)",
                    (key, d["label"], d.get("actionType", key), di),
                )
                for ii, it in enumerate(d.get("items", [])):
                    conn.execute(
                        """INSERT INTO tag_action_items(
                            dict_key,id,code,name,category,detail,action_type,exec_mode,require_reason,enabled,sort_order
                        ) VALUES(?,?,?,?,?,?,?,?,?,1,?)""",
                        (
                            key,
                            it["id"],
                            it["code"],
                            it["name"],
                            it.get("category", ""),
                            it.get("detail", ""),
                            it.get("actionType", d.get("actionType", key)),
                            it.get("execMode", "manual_confirm"),
                            1 if it.get("requireReason") else 0,
                            ii,
                        ),
                    )

        if conn.execute("SELECT count(*) FROM tag_local_dicts").fetchone()[0] == 0:
            for di, (lid, ld) in enumerate(local_seed.items()):
                conn.execute(
                    "INSERT INTO tag_local_dicts(id,label,code,description,enabled,sort_order) VALUES(?,?,?,?,1,?)",
                    (lid, ld["label"], ld["code"], ld.get("description", ""), di),
                )
                for oi, opt in enumerate(ld.get("options", [])):
                    conn.execute(
                        "INSERT INTO tag_local_options(dict_id,id,code,name,enabled,sort_order) VALUES(?,?,?,?,1,?)",
                        (lid, opt["id"], opt["code"], opt["name"], oi),
                    )


def list_action_dicts(db, include_disabled: bool = False) -> list[dict]:
    with db.connect() as conn:
        d_sql = "SELECT * FROM tag_action_dicts" + (
            "" if include_disabled else " WHERE enabled=1"
        ) + " ORDER BY sort_order, key"
        i_sql = "SELECT * FROM tag_action_items" + (
            "" if include_disabled else " WHERE enabled=1"
        ) + " ORDER BY sort_order, id"
        items_by_dict: dict[str, list[dict]] = {}
        for row in conn.execute(i_sql).fetchall():
            items_by_dict.setdefault(row["dict_key"], []).append(
                dict(
                    id=row["id"],
                    code=row["code"],
                    name=row["name"],
                    category=row["category"],
                    detail=row["detail"],
                    actionType=row["action_type"],
                    execMode=row["exec_mode"],
                    requireReason=bool(row["require_reason"]),
                    enabled=bool(row["enabled"]),
                    sortOrder=row["sort_order"],
                )
            )
        return [
            dict(
                key=r["key"],
                label=r["label"],
                actionType=r["action_type"],
                enabled=bool(r["enabled"]),
                sortOrder=r["sort_order"],
                items=items_by_dict.get(r["key"], []),
            )
            for r in conn.execute(d_sql).fetchall()
        ]


def upsert_action_dict(db, key: str, label: str, action_type: str, enabled: bool, sort_order: int) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO tag_action_dicts(key,label,action_type,enabled,sort_order)
               VALUES(?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                 label=excluded.label,
                 action_type=excluded.action_type,
                 enabled=excluded.enabled,
                 sort_order=excluded.sort_order""",
            (key, label, action_type, 1 if enabled else 0, sort_order),
        )


def upsert_action_item(db, dict_key: str, item: dict) -> bool:
    with db.connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM tag_action_dicts WHERE key=?", (dict_key,)
        ).fetchone()
        if not exists:
            return False
        conn.execute(
            """INSERT INTO tag_action_items(
                 dict_key,id,code,name,category,detail,action_type,exec_mode,require_reason,enabled,sort_order
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dict_key, id) DO UPDATE SET
                 code=excluded.code,
                 name=excluded.name,
                 category=excluded.category,
                 detail=excluded.detail,
                 action_type=excluded.action_type,
                 exec_mode=excluded.exec_mode,
                 require_reason=excluded.require_reason,
                 enabled=excluded.enabled,
                 sort_order=excluded.sort_order""",
            (
                dict_key,
                item["id"],
                item["code"],
                item["name"],
                item.get("category", ""),
                item.get("detail", ""),
                item["actionType"],
                item["execMode"],
                1 if item.get("requireReason") else 0,
                1 if item.get("enabled", True) else 0,
                item.get("sortOrder", 0),
            ),
        )
        return True


def delete_action_item(db, dict_key: str, item_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "DELETE FROM tag_action_items WHERE dict_key=? AND id=?",
            (dict_key, item_id),
        ).rowcount


def list_local_dicts(db, include_disabled: bool = False) -> list[dict]:
    with db.connect() as conn:
        d_sql = "SELECT * FROM tag_local_dicts" + (
            "" if include_disabled else " WHERE enabled=1"
        ) + " ORDER BY sort_order, id"
        o_sql = "SELECT * FROM tag_local_options" + (
            "" if include_disabled else " WHERE enabled=1"
        ) + " ORDER BY sort_order, id"
        opts_by_dict: dict[str, list[dict]] = {}
        for row in conn.execute(o_sql).fetchall():
            opts_by_dict.setdefault(row["dict_id"], []).append(
                dict(
                    id=row["id"],
                    code=row["code"],
                    name=row["name"],
                    enabled=bool(row["enabled"]),
                    sortOrder=row["sort_order"],
                )
            )
        return [
            dict(
                id=r["id"],
                label=r["label"],
                code=r["code"],
                description=r["description"],
                category="local:context",
                categoryName="本地字典",
                source="local",
                enabled=bool(r["enabled"]),
                sortOrder=r["sort_order"],
                options=opts_by_dict.get(r["id"], []),
            )
            for r in conn.execute(d_sql).fetchall()
        ]


def get_local_dict(db, dict_id: str) -> dict | None:
    return next((d for d in list_local_dicts(db, include_disabled=False) if d["id"] == dict_id), None)


def upsert_local_dict(db, dict_id: str, label: str, code: str, description: str, enabled: bool, sort_order: int) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO tag_local_dicts(id,label,code,description,enabled,sort_order)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 label=excluded.label,
                 code=excluded.code,
                 description=excluded.description,
                 enabled=excluded.enabled,
                 sort_order=excluded.sort_order""",
            (dict_id, label, code, description, 1 if enabled else 0, sort_order),
        )


def upsert_local_option(db, dict_id: str, opt: dict) -> bool:
    with db.connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM tag_local_dicts WHERE id=?", (dict_id,)
        ).fetchone()
        if not exists:
            return False
        conn.execute(
            """INSERT INTO tag_local_options(dict_id,id,code,name,enabled,sort_order)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(dict_id, id) DO UPDATE SET
                 code=excluded.code,
                 name=excluded.name,
                 enabled=excluded.enabled,
                 sort_order=excluded.sort_order""",
            (
                dict_id,
                opt["id"],
                opt["code"],
                opt["name"],
                1 if opt.get("enabled", True) else 0,
                opt.get("sortOrder", 0),
            ),
        )
        return True


def delete_local_option(db, dict_id: str, option_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "DELETE FROM tag_local_options WHERE dict_id=? AND id=?",
            (dict_id, option_id),
        ).rowcount
