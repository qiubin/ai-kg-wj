import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Spin,
  Switch,
  Table,
  Tag,
} from "antd";
import "./tags.css";

const EXEC_MODES = [
  { value: "manual_confirm", label: "采纳后执行" },
  { value: "auto_reversible", label: "自动可撤销" },
  { value: "silent", label: "无感记录" },
];
const EXEC_LABEL = Object.fromEntries(EXEC_MODES.map((m) => [m.value, m.label]));

async function api(route, data, method = data ? "POST" : "GET") {
  const res = await fetch(
    "/api/knowledge/tag-rules/" + route,
    method === "GET"
      ? {}
      : {
          method,
          ...(data
            ? {
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(data),
              }
            : {}),
        },
  );
  const obj = await res.json();
  if (!res.ok)
    throw Error(
      typeof obj.detail === "string"
        ? obj.detail
        : "保存失败，请检查编码格式与必填项",
    );
  return obj;
}

export default function TagDictMgr() {
  const [tab, setTab] = useState("action");
  const [actionDicts, setActionDicts] = useState([]);
  const [localDicts, setLocalDicts] = useState([]);
  const [selectedKey, setSelectedKey] = useState("");
  const [keyword, setKeyword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Modal state
  const [dictModal, setDictModal] = useState(null);
  const [itemModal, setItemModal] = useState(null);

  async function reload(keepTab = tab) {
    setBusy(true);
    setError("");
    try {
      const [ad, ld] = await Promise.all([
        api("dicts?include_disabled=true"),
        api("local-dicts?include_disabled=true"),
      ]);
      setActionDicts(ad);
      setLocalDicts(ld);
      const list = keepTab === "action" ? ad : ld;
      const keyField = keepTab === "action" ? "key" : "id";
      if (!selectedKey || !list.some((x) => x[keyField] === selectedKey)) {
        setSelectedKey(list[0]?.[keyField] || "");
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    reload(tab);
  }, []);

  const switchTab = (next) => {
    setTab(next);
    setKeyword("");
    setNotice("");
    setError("");
    const list = next === "action" ? actionDicts : localDicts;
    const keyField = next === "action" ? "key" : "id";
    setSelectedKey(list[0]?.[keyField] || "");
  };

  const list = tab === "action" ? actionDicts : localDicts;
  const keyField = tab === "action" ? "key" : "id";
  const current = list.find((x) => x[keyField] === selectedKey);
  const rows = (tab === "action" ? current?.items : current?.options) || [];
  const q = keyword.trim().toLowerCase();
  const filtered = q
    ? rows.filter((r) =>
        [r.id, r.code, r.name, r.category, r.detail]
          .filter(Boolean)
          .some((s) => String(s).toLowerCase().includes(q)),
      )
    : rows;

  async function saveDict() {
    if (!dictModal) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (tab === "action") {
        await api("dicts", {
          key: dictModal.key.trim(),
          label: dictModal.label.trim(),
          actionType: (dictModal.actionType || dictModal.key).trim(),
          enabled: !!dictModal.enabled,
          sortOrder: Number(dictModal.sortOrder || 0),
        });
        setSelectedKey(dictModal.key.trim());
      } else {
        const id = dictModal.id.trim().startsWith("local:")
          ? dictModal.id.trim()
          : "local:" + dictModal.id.trim();
        await api("local-dicts", {
          id,
          label: dictModal.label.trim(),
          code: dictModal.code.trim(),
          description: (dictModal.description || "").trim(),
          enabled: !!dictModal.enabled,
          sortOrder: Number(dictModal.sortOrder || 0),
        });
        setSelectedKey(id);
      }
      setDictModal(null);
      setNotice("字典类别已保存");
      await reload(tab);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function saveItem() {
    if (!itemModal || !current) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (tab === "action") {
        await api(
          "dicts/" + encodeURIComponent(current.key) + "/items",
          {
            id: itemModal.id.trim(),
            code: itemModal.code.trim(),
            name: itemModal.name.trim(),
            category: (itemModal.category || "").trim(),
            detail: (itemModal.detail || "").trim(),
            actionType: (itemModal.actionType || current.actionType).trim(),
            execMode: itemModal.execMode || "manual_confirm",
            requireReason: !!itemModal.requireReason,
            enabled: !!itemModal.enabled,
            sortOrder: Number(itemModal.sortOrder || 0),
          },
        );
      } else {
        await api(
          "local-dicts/" + encodeURIComponent(current.id) + "/options",
          {
            id: itemModal.id.trim(),
            code: itemModal.code.trim(),
            name: itemModal.name.trim(),
            enabled: !!itemModal.enabled,
            sortOrder: Number(itemModal.sortOrder || 0),
          },
        );
      }
      setItemModal(null);
      setNotice("字典条目已保存");
      await reload(tab);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled(row, next) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (tab === "action") {
        await api("dicts/" + encodeURIComponent(current.key) + "/items", {
          id: row.id,
          code: row.code,
          name: row.name,
          category: row.category || "",
          detail: row.detail || "",
          actionType: row.actionType || current.actionType,
          execMode: row.execMode || "manual_confirm",
          requireReason: !!row.requireReason,
          enabled: next,
          sortOrder: row.sortOrder || 0,
        });
      } else {
        await api(
          "local-dicts/" + encodeURIComponent(current.id) + "/options",
          {
            id: row.id,
            code: row.code,
            name: row.name,
            enabled: next,
            sortOrder: row.sortOrder || 0,
          },
        );
      }
      await reload(tab);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function deleteItem(row) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const path =
        tab === "action"
          ? "dicts/" + encodeURIComponent(current.key) + "/items/" + encodeURIComponent(row.id)
          : "local-dicts/" + encodeURIComponent(current.id) + "/options/" + encodeURIComponent(row.id);
      await api(path, undefined, "DELETE");
      setNotice("已删除条目 " + row.name);
      await reload(tab);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const columns =
    tab === "action"
      ? [
          {
            title: "编码 / ID",
            width: 170,
            render: (_, r) => (
              <div>
                <div style={{ fontFamily: "ui-monospace, Menlo, monospace", fontWeight: 600, fontSize: 12 }}>
                  {r.code}
                </div>
                <small>{r.id}</small>
              </div>
            ),
          },
          { title: "名称", dataIndex: "name", render: (v) => <b>{v}</b> },
          {
            title: "子分类",
            dataIndex: "category",
            width: 90,
            render: (v) => (v ? <span className="tg-src">{v}</span> : "-"),
          },
          {
            title: "执行契约",
            width: 190,
            render: (_, r) => (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                <span className="tg-src local">
                  {EXEC_LABEL[r.execMode] || r.execMode}
                </span>
                {r.requireReason && <span className="tg-lbadge">需理由/签名</span>}
              </div>
            ),
          },
          { title: "详情说明", dataIndex: "detail", render: (v) => <small>{v || "-"}</small> },
          {
            title: "启用",
            width: 72,
            render: (_, r) => (
              <Switch
                size="small"
                checked={r.enabled}
                onChange={(next) => toggleEnabled(r, next)}
              />
            ),
          },
          {
            title: "操作",
            width: 120,
            render: (_, r) => (
              <>
                <Button type="link" size="small" onClick={() => setItemModal({ ...r, isNew: false })}>
                  编辑
                </Button>
                <Popconfirm title={"删除条目「" + r.name + "」？"} onConfirm={() => deleteItem(r)}>
                  <Button type="link" size="small" danger>
                    删除
                  </Button>
                </Popconfirm>
              </>
            ),
          },
        ]
      : [
          { title: "选项 ID", dataIndex: "id", width: 170, render: (v) => <code className="tg-chip">{v}</code> },
          { title: "编码", dataIndex: "code", width: 140 },
          { title: "显示名称", dataIndex: "name", render: (v) => <b>{v}</b> },
          {
            title: "启用",
            width: 72,
            render: (_, r) => (
              <Switch
                size="small"
                checked={r.enabled}
                onChange={(next) => toggleEnabled(r, next)}
              />
            ),
          },
          {
            title: "操作",
            width: 120,
            render: (_, r) => (
              <>
                <Button type="link" size="small" onClick={() => setItemModal({ ...r, isNew: false })}>
                  编辑
                </Button>
                <Popconfirm title={"删除选项「" + r.name + "」？"} onConfirm={() => deleteItem(r)}>
                  <Button type="link" size="small" danger>
                    删除
                  </Button>
                </Popconfirm>
              </>
            ),
          },
        ];

  return (
    <div className="tg tg-dict-mgr">
      <div className="tg-row">
        <div style={{ flex: 1 }}>
          <h2>
            动作与条件字典管理
            <span className="tg-chip">SQLite 持久化 · 历史规则快照不受影响</span>
          </h2>
        </div>
        <Segmented
          value={tab}
          options={[
            { value: "action", label: "推荐动作字典" },
            { value: "local", label: "本地条件字典" },
          ]}
          onChange={switchTab}
        />
      </div>
      {error && <Alert type="error" showIcon message={error} />}
      {notice && <Alert type="success" showIcon message={notice} />}
      <Spin spinning={busy}>
        <div className="tg-dict-layout">
          <aside className="tg-list" style={{ position: "static", maxHeight: "none" }}>
            <div className="tg-lhead">
              <b>{tab === "action" ? "动作类别" : "条件字典"}</b>
              <Button
                size="small"
                type="primary"
                onClick={() =>
                  setDictModal(
                    tab === "action"
                      ? { isNew: true, key: "", label: "", actionType: "", enabled: true, sortOrder: list.length }
                      : { isNew: true, id: "local:", label: "", code: "", description: "", enabled: true, sortOrder: list.length },
                  )
                }
              >
                ＋ 新增
              </Button>
            </div>
            <div className="tg-litems">
              {list.map((d) => {
                const k = d[keyField];
                const cnt = (tab === "action" ? d.items : d.options)?.length || 0;
                return (
                  <div
                    key={k}
                    className={"tg-lcard" + (selectedKey === k ? " on" : "")}
                    onClick={() => setSelectedKey(k)}
                  >
                    <div className="tg-ltitle">
                      <span>{d.label}</span>
                      <Tag color={d.enabled ? "green" : "default"}>
                        {d.enabled ? cnt + " 项" : "已停用"}
                      </Tag>
                    </div>
                    <div className="tg-ltags" style={{ marginTop: 4 }}>
                      <span className="tg-ltag tg-lcode">{k}</span>
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, marginLeft: "auto", height: "auto" }}
                        onClick={(e) => {
                          e.stopPropagation();
                          setDictModal({ ...d, isNew: false });
                        }}
                      >
                        编辑
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          </aside>

          <section className="tg-dict-panel">
            {!current ? (
              <div style={{ padding: 40 }}>
                <Empty description="请在左侧选择或新建字典类别" />
              </div>
            ) : (
              <>
                <div className="tg-row">
                  <b>
                    {current.label} <code className="tg-chip">{current[keyField]}</code>
                  </b>
                  <Input
                    allowClear
                    style={{ maxWidth: 240 }}
                    placeholder="搜索编码 / 名称 / 分类"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                  />
                  <Button
                    type="primary"
                    onClick={() =>
                      setItemModal(
                        tab === "action"
                          ? {
                              isNew: true,
                              id: "",
                              code: "",
                              name: "",
                              category: "",
                              detail: "",
                              actionType: current.actionType,
                              execMode: "manual_confirm",
                              requireReason: false,
                              enabled: true,
                              sortOrder: rows.length,
                            }
                          : {
                              isNew: true,
                              id: "",
                              code: "",
                              name: "",
                              enabled: true,
                              sortOrder: rows.length,
                            },
                      )
                    }
                  >
                    ＋ 新增{tab === "action" ? "条目" : "选项"}
                  </Button>
                </div>
                <div style={{ padding: "8px 18px 18px", margin: 0 }}>
                  <Table
                    rowKey="id"
                    size="small"
                    pagination={{ pageSize: 12, hideOnSinglePage: true }}
                    columns={columns}
                    dataSource={filtered}
                  />
                </div>
              </>
            )}
          </section>
        </div>
      </Spin>

      <Modal
        open={!!dictModal}
        title={
          (dictModal?.isNew ? "新增" : "编辑") +
          (tab === "action" ? "动作类别" : "本地条件字典")
        }
        onCancel={() => setDictModal(null)}
        onOk={saveDict}
        okText="保存"
        confirmLoading={busy}
      >
        {dictModal && tab === "action" && (
          <div className="tg-modal-form">
            <label>
              类别标识 key（小写字母/数字/下划线）
              <Input
                disabled={!dictModal.isNew}
                placeholder="例如 nursing_plan"
                value={dictModal.key}
                onChange={(e) => setDictModal({ ...dictModal, key: e.target.value })}
              />
            </label>
            <label>
              类别名称
              <Input
                placeholder="例如 护理计划"
                value={dictModal.label}
                onChange={(e) => setDictModal({ ...dictModal, label: e.target.value })}
              />
            </label>
            <label>
              默认动作类型（actionType）
              <Input
                placeholder="例如 task / order / audit"
                value={dictModal.actionType}
                onChange={(e) => setDictModal({ ...dictModal, actionType: e.target.value })}
              />
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
              启用状态
              <Switch
                checked={dictModal.enabled}
                onChange={(v) => setDictModal({ ...dictModal, enabled: v })}
              />
            </label>
          </div>
        )}
        {dictModal && tab === "local" && (
          <div className="tg-modal-form">
            <label>
              字典 ID（需以 local: 开头）
              <Input
                disabled={!dictModal.isNew}
                placeholder="例如 local:ward"
                value={dictModal.id}
                onChange={(e) => setDictModal({ ...dictModal, id: e.target.value })}
              />
            </label>
            <label>
              显示名称
              <Input
                placeholder="例如 病区"
                value={dictModal.label}
                onChange={(e) => setDictModal({ ...dictModal, label: e.target.value })}
              />
            </label>
            <label>
              编码
              <Input
                placeholder="例如 WARD"
                value={dictModal.code}
                onChange={(e) => setDictModal({ ...dictModal, code: e.target.value })}
              />
            </label>
            <label>
              说明
              <Input
                value={dictModal.description}
                onChange={(e) => setDictModal({ ...dictModal, description: e.target.value })}
              />
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
              启用状态
              <Switch
                checked={dictModal.enabled}
                onChange={(v) => setDictModal({ ...dictModal, enabled: v })}
              />
            </label>
          </div>
        )}
      </Modal>

      <Modal
        open={!!itemModal}
        title={
          (itemModal?.isNew ? "新增" : "编辑") +
          (tab === "action" ? "动作条目" : "条件选项")
        }
        onCancel={() => setItemModal(null)}
        onOk={saveItem}
        okText="保存"
        confirmLoading={busy}
      >
        {itemModal && (
          <div className="tg-modal-form">
            <label>
              条目 ID（字母开头，英数/下划线/短横线）
              <Input
                disabled={!itemModal.isNew}
                placeholder={tab === "action" ? "例如 ORD009" : "例如 DEPT_NEURO"}
                value={itemModal.id}
                onChange={(e) => setItemModal({ ...itemModal, id: e.target.value })}
              />
            </label>
            <label>
              业务编码
              <Input
                placeholder={tab === "action" ? "例如 LAB-BNP" : "例如 NEURO"}
                value={itemModal.code}
                onChange={(e) => setItemModal({ ...itemModal, code: e.target.value })}
              />
            </label>
            <label>
              名称
              <Input
                value={itemModal.name}
                onChange={(e) => setItemModal({ ...itemModal, name: e.target.value })}
              />
            </label>
            {tab === "action" && (
              <>
                <label>
                  子分类
                  <Input
                    placeholder="检验 / 检查 / 随访 / 审批"
                    value={itemModal.category}
                    onChange={(e) => setItemModal({ ...itemModal, category: e.target.value })}
                  />
                </label>
                <label>
                  执行方式（execMode）
                  <Select
                    style={{ width: "100%" }}
                    value={itemModal.execMode}
                    options={EXEC_MODES}
                    onChange={(v) => setItemModal({ ...itemModal, execMode: v })}
                  />
                </label>
                <label>
                  详情说明
                  <Input
                    value={itemModal.detail}
                    onChange={(e) => setItemModal({ ...itemModal, detail: e.target.value })}
                  />
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  要求填理由 / 签名
                  <Switch
                    checked={itemModal.requireReason}
                    onChange={(v) => setItemModal({ ...itemModal, requireReason: v })}
                  />
                </label>
              </>
            )}
            <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
              启用状态
              <Switch
                checked={itemModal.enabled}
                onChange={(v) => setItemModal({ ...itemModal, enabled: v })}
              />
            </label>
          </div>
        )}
      </Modal>
    </div>
  );
}
