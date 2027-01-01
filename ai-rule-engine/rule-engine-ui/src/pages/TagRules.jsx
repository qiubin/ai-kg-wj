import React, { useState, useEffect, useRef } from "react";
import {
  Alert,
  Button,
  Input,
  Select,
  TreeSelect,
  Segmented,
  Tag,
  Modal,
  Empty,
  Spin,
} from "antd";
import ConditionFlow from "./ConditionFlow";
import "./conditions.css";
import "./tags.css";

const states = {
  HIT: "命中",
  NO_MATCH: "未命中",
  INSUFFICIENT_DATA: "资料不足",
};
const colors = {
  HIT: "green",
  NO_MATCH: "default",
  INSUFFICIENT_DATA: "orange",
};
const modes = {
  patient: "患者 ID 查询",
  manual: "模拟填值",
  payload: "粘贴结果",
};
const DISPLAY_POSITIONS = [
  { value: "top_right", label: "右上", desc: "右侧常驻" },
  { value: "bottom_right", label: "右下", desc: "右侧常驻" },
  { value: "center", label: "居中", desc: "居中显示" },
  { value: "top_banner", label: "顶部横幅", desc: "页面顶部横幅" },
];
const ACTION_FORMS = [
  { value: "block", label: "阻断", desc: "保存前拦截", dot: "#e5484d", border: "#e5484d" },
  { value: "modal", label: "弹窗", desc: "模态采集", dot: "#a22b64", border: "#a22b64" },
  { value: "execute", label: "执行", desc: "自动执行", dot: "#2563eb", border: "#2563eb" },
  { value: "backfill", label: "补录", desc: "一键确认", dot: "#1a8f4c", border: "#1a8f4c" },
  { value: "badge", label: "标识", desc: "标签 + 来源", dot: "#6e56cf", border: "#6e56cf" },
  { value: "highlight", label: "高亮", desc: "行内四级", dot: "#d99b1e", border: "#d99b1e" },
  { value: "alert", label: "预警", desc: "分级提醒", dot: "#a86b15", border: "#a86b15" },
  { value: "inline_bubble", label: "行内气泡", desc: "字段/行级", dot: "#0ea5e9", border: "#0ea5e9" },
  { value: "arbitration", label: "仲裁条", desc: "冲突排序", dot: "#9333ea", border: "#9333ea" },
  { value: "batch_list", label: "批量清单", desc: "筛查任务", dot: "#475569", border: "#475569" },
  { value: "silent", label: "无感记录", desc: "静默留痕", dot: "#64748b", border: "#64748b" },
];
const SEVERITIES = [
  { value: "info", label: "提示" },
  { value: "low", label: "低" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
  { value: "escalate", label: "升级提醒" },
];
const EXEC_MODE_LABELS = {
  manual_confirm: "采纳后执行",
  auto_reversible: "自动可撤销",
  silent: "无感记录",
};
const UI_NODES = [
  "门诊病历", "住院医嘱", "门诊处方", "出院带药", "病历文书",
  "检查报告", "危急值处置台", "MDT会诊", "手术麻醉", "护理执行",
  "出院办理", "质控处置台", "药房调剂", "检查预约", "患者视图",
];
const TRIGGER_TIMINGS = [
  "打开患者/病历", "选中药品", "保存或提交前", "报告回传/出具",
  "状态更新", "规定时限到期", "后台定时任务", "产生医生处置",
];
const severityLabel = (v) =>
  SEVERITIES.find((x) => x.value === v)?.label || v;
const posLabel = (v) =>
  DISPLAY_POSITIONS.find((x) => x.value === v)?.label || v;
const formLabel = (v) =>
  ACTION_FORMS.find((x) => x.value === v)?.label || v;
function renderFormMock(value) {
  switch (value) {
    case "block":
      return (
        <div className="tg-mock-box tg-mock-block">
          <span>!</span> 已拦截
        </div>
      );
    case "modal":
      return (
        <div className="tg-mock-modal">
          <div className="tg-mock-mtitle">补充信息</div>
          <div className="tg-mock-mbtns">
            <i />
            <b />
          </div>
        </div>
      );
    case "execute":
      return <div className="tg-mock-box tg-mock-exec">✓ 复评已更新</div>;
    case "backfill":
      return (
        <div className="tg-mock-backfill">
          <div>
            <span>项目A…</span>
            <i>确认</i>
          </div>
          <div>
            <span>项目B</span>
            <i>确认</i>
          </div>
        </div>
      );
    case "badge":
      return (
        <div className="tg-mock-badge">
          <i>梗阻性</i>
          <i>IVS 18</i>
          <i className="gray">来源 ×3</i>
        </div>
      );
    case "highlight":
      return (
        <div className="tg-mock-hl">
          <i className="r">IVS 18</i>
          <i className="o">LVOTG</i>
          <i className="y">家族史</i>
          <i className="b">SCD</i>
        </div>
      );
    case "inline_bubble":
      return <div className="tg-mock-box tg-mock-bubble">💬 建议调整剂量</div>;
    case "arbitration":
      return (
        <div className="tg-mock-arb">
          <span>P1</span> 主规则优先 · 仲裁
        </div>
      );
    case "batch_list":
      return (
        <div className="tg-mock-batch">
          <div>☐ 患者 A · 待筛查</div>
          <div>☐ 患者 B · 待筛查</div>
        </div>
      );
    case "silent":
      return <div className="tg-mock-silent">○ 静默写入处置表</div>;
    default:
      return (
        <div className="tg-mock-alert">
          <div>
            <i className="m">中</i> 年度复…
          </div>
          <div>
            <i className="l">低</i> 距复评…
          </div>
        </div>
      );
  }
}
const blank = () => ({ field: "", operator: "==", value: "" });
const group = () => ({ gate: "and", children: [blank()] });
const fresh = () => ({
  code: "",
  title: "",
  action: "",
  tree: group(),
  recommend: [],
  displayPosition: "top_right",
  actionForm: "alert",
  secondaryActionForm: null,
  severity: "medium",
  uiNode: "",
  triggerTiming: "",
  mutePolicy: "",
});
const options = (m) =>
  Object.entries(m).map(([value, label]) => ({ value, label }));
const choices = (m) =>
  m?.options?.length ? m.options : [{ id: "__present__", name: "已返回结果" }];
const children = (n) => (n.children ? n.children.flatMap(children) : [n]);
const nameOf = (path) =>
  path === "0"
    ? "根条件组"
    : "组 " +
      path
        .split(".")
        .slice(1)
        .map((n) => 1 + Number(n))
        .join(".");
function describeTree(node, meta, root = true) {
  if (!node) return "";
  if (node.children) {
    const parts = node.children
      .map((c) => describeTree(c, meta, false))
      .filter(Boolean);
    if (!parts.length) return "";
    const joined = parts.join(node.gate === "or" ? " 或 " : " 且 ");
    return root || parts.length === 1 ? joined : "（" + joined + "）";
  }
  const m = meta[node.field];
  const label = m?.label || node.field || "未选条件";
  if (node.value === "__present__") return label + " 已返回结果";
  const option = (m?.options || []).find((v) => v.id === node.value);
  const value = option ? option.name : node.value || "未选值";
  return (
    label + (node.operator === "!=" ? " 不包含 " : " 包含 ") + value
  );
}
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
        : "请检查规则编码、必填项及输入格式",
    );
  return obj;
}
export default function TagRules({ testing, navigate }) {
  const [cat, setCat] = useState({ tags: [], categories: [] }),
    [dicts, setDicts] = useState([]),
    [history, list] = useState([]),
    [seq, pick] = useState(),
    [editSeq, setEditSeq] = useState(),
    [pinned, pin] = useState(false),
    [d, put] = useState(fresh),
    [meta, setMeta] = useState({}),
    [actor, sign] = useState(""),
    [view, layout] = useState("页面"),
    [editing, open] = useState(null),
    [active, activate] = useState(null),
    [filters, filter] = useState({}),
    [busy, lock] = useState(false),
    [error, warn] = useState(""),
    [mode, choose] = useState("patient"),
    [values, fill] = useState({}),
    [ctx, fillCtx] = useState({}),
    [raw, write] = useState(""),
    [result, show] = useState(null),
    [notice, notify] = useState(""),
    [keyword, search] = useState(""),
    [removing, setRemoving] = useState(null),
    [step, setStep] = useState(1);
  const serial = useRef(0);
  const saved = history.find((e) => e.seq === seq);
  const latest = history.find((e) => e.name === d.code);
  const editingVersion = history.find((e) => e.seq === editSeq);
  const dirty =
    JSON.stringify(d) !==
    JSON.stringify(
      editingVersion?.payload.config
        ? { ...fresh(), ...editingVersion.payload.config }
        : fresh(),
    );
  const current = history.find((e) => e.name === saved?.name);
  const config = saved?.payload.config;
  const schema = saved?.payload.meta || {};
  const localSchema = Object.entries(schema).filter(
    ([, m]) => m.source === "local",
  );
  function clear() {
    fill({});
    fillCtx({});
    write("");
    show(null);
    warn("");
    notify("");
  }
  async function job(fn) {
    const id = ++serial.current;
    lock(true);
    warn("");
    notify("");
    try {
      await fn(() => id === serial.current);
    } catch (e) {
      if (id === serial.current) warn(e.message);
    } finally {
      if (id === serial.current) lock(false);
    }
  }
  useEffect(() => {
    if (testing || !dirty) return;
    const prevent = (e) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const block = (e) => {
      e.preventDefault();
      warn("修改尚未保存，请先填写操作人并点击「保存并测试」。");
      document.querySelector(".tg-save")?.scrollIntoView({ block: "center" });
    };
    window.addEventListener("beforeunload", prevent);
    window.addEventListener("sdms-leave", block);
    return () => {
      window.removeEventListener("beforeunload", prevent);
      window.removeEventListener("sdms-leave", block);
    };
  }, [testing, dirty]);
  function sync(rows) {
    list(rows);
    const head = rows.find((e) => e.name === saved?.name) || rows[0];
    if (!pinned && head?.seq !== seq) {
      pick(head?.seq);
      fill({});
      show(null);
      warn("");
      notify("已切换至最新版本 #" + head?.seq + "，请重新执行。");
      return false;
    }
    return true;
  }
  useEffect(() => {
    if (!testing || busy) return;
    let live = true;
    const refresh = async () => {
      try {
        const rows = await api("rules");
        if (live) sync(rows);
      } catch {
        if (live) warn("版本同步失败，请检查服务");
      }
    };
    window.addEventListener("focus", refresh);
    return () => {
      live = false;
      window.removeEventListener("focus", refresh);
    };
  }, [testing, busy, seq, pinned]);
  useEffect(() => {
    if (testing) choose("patient");
    clear();
    job(async (live) => {
      const rows = await api("rules");
      if (!live()) return;
      list(rows);
      const selected = rows.find((r) => r.seq === seq) || rows[0];
      const head = rows.find((r) => r.name === selected?.name);
      pick((testing && !pinned ? head : selected)?.seq);
      if (!testing) {
        if (rows.length && !dirty) load(selected);
        const [data, dictList] = await Promise.all([
          api("catalog"),
          api("dicts"),
        ]);
        if (live()) {
          setCat(data);
          setDicts(dictList);
        }
      }
    });
    return () => {
      serial.current++;
    };
  }, [testing]);
  function load(e) {
    put(
      e?.payload.config ? { ...fresh(), ...e.payload.config } : fresh(),
    );
    setMeta(e?.payload.meta || {});
    filter({});
    open(null);
    clear();
    setRemoving(null);
    setEditSeq(e?.seq);
    pick(e?.seq);
    pin(false);
  }
  const patch = (x) => {
    put({ ...d, ...x });
    notify("");
    warn("");
  };
  const at = (tree, path) =>
    path
      .split(".")
      .slice(1)
      .reduce((n, i) => n.children[i], tree);
  function replace(path, x) {
    const tree = structuredClone(d.tree);
    Object.assign(at(tree, path), x);
    patch({ tree });
  }
  const cats = cat.categories.map((c) => ({
    id: c.id,
    pId: c.parent,
    value: c.id,
    title: c.label,
  }));
  for (const t of cat.tags)
    if (!cats.some((c) => c.id === t.category))
      cats.push({
        id: t.category,
        title: t.categoryName || "未分类",
        value: t.category,
      });
  const within = (id, parent) => {
    for (let i = 0; i <= cats.length && id; i++) {
      if (id === parent) return true;
      id = cats.find((c) => c.id === id)?.pId;
    }
    return false;
  };
  function setField(path, key) {
    job(async (live) => {
      const info = await api("detail/" + encodeURIComponent(key));
      if (live()) {
        setMeta((m) => ({ ...m, [key]: info }));
        replace(path, { field: key, value: "", operator: "==" });
      }
    });
  }
  function editor(path) {
    const node = at(d.tree, path);
    const append = (c) => {
      activate(path + "." + node.children.length);
      replace(path, { children: [...node.children, c] });
    };
    return (
      <div className={"tg-group" + (path === "0" ? " root" : "")}>
        <div className="tg-ghead">
          {path === "0" ? "触发条件" : nameOf(path)}（
          <Select
            variant="borderless"
            bordered={false}
            className="tg-gate"
            aria-label="组内关系"
            popupMatchSelectWidth={false}
            options={options({ and: "全部满足", or: "任一满足" })}
            value={node.gate}
            onChange={(gate) => replace(path, { gate })}
          />
          ）
        </div>
        {node.children.map((c, i) => {
          const p = path + "." + i,
            m = meta[c.field],
            category = filters[p] ?? m?.category;
          const remove = (
            <Button
              type="text"
              danger
              onClick={() => {
                filter({});
                replace(path, {
                  children: node.children.filter((_, j) => i !== j),
                });
              }}
            >
              删除{c.children ? "组" : ""}
            </Button>
          );
          if (c.children)
            return (
              <div className="tg-child" key={p}>
                {editor(p)}
                {remove}
              </div>
            );
          const picked = choices(m).find((v) => v.id === c.value);
          if (active !== p && m && picked)
            return (
              <div
                className="tg-line"
                key={p}
                title="点击编辑"
                onClick={() => activate(p)}
              >
                <span
                  className={
                    "tg-src" + (m.source === "local" ? " local" : "")
                  }
                >
                  {m.categoryName || "未分类"}
                </span>
                <span className="tg-key">{m.label}</span>
                {c.operator === "!=" && <span className="tg-op">不包含</span>}
                <b>{picked.name}</b>
                <span className="tg-act" onClick={(e) => e.stopPropagation()}>
                  {remove}
                </span>
              </div>
            );
          const available = cat.tags.filter(
            (t) => !category || within(t.category, category),
          );
          return (
            <div className="tg-item" key={p}>
              <div className="tg-fields">
                <TreeSelect
                  aria-label="条件分类"
                  placeholder="所有分类"
                  treeDataSimpleMode
                  treeData={cats}
                  treeDefaultExpandAll
                  allowClear
                  showSearch
                  treeNodeFilterProp="title"
                  value={category || undefined}
                  onChange={(id) => {
                    filter({ ...filters, [p]: id || "" });
                    replace(p, blank());
                  }}
                />
                <Select
                  aria-label="条件项"
                  showSearch
                  optionFilterProp="label"
                  placeholder="搜索条件项"
                  value={c.field || undefined}
                  onChange={(v) => setField(p, v)}
                  options={available.map((t) => ({
                    value: t.id,
                    label: t.label,
                  }))}
                />
                <Select
                  aria-label="比较方式"
                  value={c.operator}
                  options={options(
                    m?.options?.length
                      ? { "==": "包含", "!=": "不包含" }
                      : { "==": "等于" },
                  )}
                  onChange={(operator) => replace(p, { operator })}
                />
                <Select
                  aria-label="条件值"
                  disabled={!m}
                  showSearch
                  optionFilterProp="label"
                  placeholder="请选择条件值"
                  value={c.value || undefined}
                  options={choices(m).map((v) => ({
                    value: v.id,
                    label: v.name,
                  }))}
                  onChange={(value) => replace(p, { value })}
                />
              </div>
              <div className="tg-row">
                <small>
                  {m
                    ? m.label +
                      " · " +
                      (m.code || m.id) +
                      " · " +
                      (m.options.length
                        ? m.options.length + " 个可选值"
                        : "明细无值列表，仅判断有记录")
                    : "可先选分类，也可直接搜索全部条件"}
                </small>
                {remove}
                {m && picked && (
                  <Button size="small" type="primary" onClick={() => activate(null)}>
                    完成
                  </Button>
                )}
              </div>
              {m?.description && (
                <details>
                  <summary>接口说明</summary>
                  {m.description}
                </details>
              )}
            </div>
          );
        })}
        <div className="tg-add">
          <button
            disabled={node.children.length >= 32}
            onClick={() => append(blank())}
          >
            ＋ 添加条件
          </button>
          <button
            disabled={path.split(".").length >= 8 || node.children.length >= 32}
            onClick={() => append(group())}
          >
            ＋ 添加条件组
          </button>
        </div>
      </div>
    );
  }
  const versions = history.map((e) => ({
    value: e.seq,
    label:
      e.payload.config.title +
      " · " +
      e.name +
      " #" +
      e.seq +
      (history.find((r) => r.name === e.name).seq === e.seq
        ? " · 最新"
        : " · 历史"),
  }));
  async function save(live, test = false) {
    if (!actor.trim()) throw Error("尚未保存：请填写操作人。");

    if (
      !/^[a-zA-Z][a-zA-Z0-9_]{0,39}$/.test(d.code) ||
      ![d.title, d.action, actor].every((x) => x.trim())
    )
      throw Error(
        "请填写编码、名称、动作和操作人。编码使用字母开头的英文、数字或下划线",
      );
    const valid = (n) =>
      n.children
        ? n.children.length && n.children.every(valid)
        : n.field && n.value;
    if (!valid(d.tree)) throw Error("请补全条件及条件值，或移除空组");
    if ((d.recommend || []).some((r) => !r.dict || !r.id))
      throw Error("请补全推荐动作的字典与条目，或移除空项");
    if (latest && latest.seq !== editSeq)
      throw Error("该编码已存在。请先载入最新版本或修改编码。");
    const res = await api("rules", { ...d, actor, previous: latest?.seq || 0 });
    const rows = await api("rules");
    if (live()) {
      list(rows);
      const stored = rows.find((e) => e.seq === res.seq);
      if (!stored) throw Error("已提交保存但未读回新版本，请刷新核对。");
      load(stored);
      if (test) navigate("tagTest", true);
      notify("Drools 编译通过，已保存版本 #" + res.seq);
    }
  }
  async function example(live) {
    const tags = ["发热等级", "首次就诊", "疼痛患者"].map((label) =>
      cat.tags.find((t) => t.label === label),
    );
    if (tags.some((t) => !t)) throw Error("当前字典缺少示例条件");
    const details = await Promise.all(tags.map((t) => api("detail/" + t.id)));
    if (!live()) return;
    const [a, b, c] = details.map((m) => ({
      field: m.id,
      operator: "==",
      value: m.options[0]?.id || "",
    }));
    load();
    setMeta(Object.fromEntries(details.map((t) => [t.id, t])));
    put({
      code: "SDMS_DEMO",
      title: "标签组合演示",
      action: "展示模拟提示，供接口联调",
      tree: { gate: "and", children: [a, { gate: "or", children: [b, c] }] },
      recommend: [],
    });
  }
  async function remove(live, e) {
    const res = await api("rules/" + e.seq, undefined, "DELETE");
    const rows = await api("rules");
    if (!live()) return;
    setRemoving(null);
    list(rows);
    const currentName = history.find((x) => x.seq === editSeq)?.name;
    if (currentName === e.name) {
      if (rows.length) load(rows[0]);
      else load();
    }
    notify(
      "已删除规则 " + e.name + "（含 " + (res.versions || 0) + " 个历史版本）",
    );
  }
  const request = { seq, mode };
  if (mode === "manual") request.values = values;
  if (mode === "patient") request.patientId = raw.trim();
  if (mode === "payload")
    request.records = config
      ? children(config.tree)
          .filter((n) => schema[n.field]?.source !== "local")
          .map((n) => ({
            tagId: n.field,
            ...(n.value === "__present__" ? {} : { tagValueId: n.value }),
          }))
      : [];
  if (mode !== "manual" && localSchema.length) {
    const cleaned = Object.fromEntries(
      Object.entries(ctx).filter(([, xs]) => xs?.length),
    );
    if (Object.keys(cleaned).length) request.context = cleaned;
  }
  async function execute(live) {
    show(null);
    if (mode === "payload") {
      let obj;
      try {
        obj = JSON.parse(raw);
      } catch {
        throw Error("请输入有效 JSON");
      }
      request.records = Array.isArray(obj)
        ? obj
        : (obj?.data?.records ?? obj?.records);
      if (!Array.isArray(request.records))
        throw Error("请输入记录数组或包含 data.records 的响应");
    }
    if (mode === "patient" && !request.patientId) throw Error("请输入患者编号");
    const rows = await api("rules");
    if (!live() || !sync(rows)) return;
    const out = await api("execute", request);
    if (live()) show(out);
  }
  const fields = Object.fromEntries(
    Object.entries(meta).map(([k, m]) => [k, { label: m.label }]),
  );
  const phases = Object.fromEntries(
    Object.values(meta).flatMap((m) => choices(m).map((v) => [v.id, v.name])),
  );
  const configured = [];
  const seenNames = new Set();
  for (const e of history) {
    if (seenNames.has(e.name)) continue;
    seenNames.add(e.name);
    configured.push(e);
  }
  const kw = keyword.trim().toLowerCase();
  const listed = configured
    .map((e) => {
      const cfg = { ...fresh(), ...(e.payload.config || {}) };
      return {
        entry: e,
        cfg,
        treeText: describeTree(cfg.tree, e.payload.meta || {}),
      };
    })
    .filter(
      ({ cfg, treeText }) =>
        !kw ||
        [cfg.title, cfg.code, cfg.action, treeText].some((x) =>
          String(x || "").toLowerCase().includes(kw),
        ),
    );
  return (
    <div className={"tg" + (testing ? "" : " tg-with-list")}>
      {!testing && (
        <aside className="tg-list" aria-label="已配置规则列表">
          <div className="tg-lhead">
            <b>规则列表</b>
            <span>共 {listed.length} 条</span>
          </div>
          <div className="tg-lsearch">
            <Input
              allowClear
              placeholder="搜索：编码 / 名称 / 提示 / 条件"
              value={keyword}
              onChange={(e) => search(e.target.value)}
            />
          </div>
          <div className="tg-litems">
            {!listed.length ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={
                  configured.length ? "未找到匹配的规则" : "暂无已配置规则"
                }
              />
            ) : (
              listed.map(({ entry: e, cfg, treeText }) => (
                <div
                  key={e.seq}
                  role="button"
                  tabIndex={0}
                  title={cfg.action}
                  className={"tg-lcard" + (editSeq === e.seq ? " on" : "")}
                  onClick={() => load(e)}
                  onKeyDown={(ev) => {
                    if (ev.target !== ev.currentTarget) return;
                    if (ev.key === "Enter" || ev.key === " ") {
                      ev.preventDefault();
                      load(e);
                    }
                  }}
                >
                  <div className="tg-ltitle">
                    <span>{cfg.title || "未命名规则"}</span>
                    <span
                      className="tg-lctrl"
                      onClick={(ev) => ev.stopPropagation()}
                    >
                      <span className="tg-lbadge">#{e.seq}</span>
                      <button
                        type="button"
                        className="tg-ldel"
                        disabled={busy}
                        title="删除规则及其全部历史版本"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setRemoving(removing === e.seq ? null : e.seq);
                        }}
                      >
                        {removing === e.seq ? "收起" : "删除"}
                      </button>
                    </span>
                  </div>
                  {removing === e.seq && (
                    <div
                      className="tg-lconfirm"
                      onClick={(ev) => ev.stopPropagation()}
                      onKeyDown={(ev) => ev.stopPropagation()}
                    >
                      <span>删除该规则及其全部历史版本？</span>
                      <button
                        type="button"
                        className="danger"
                        disabled={busy}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          job((live) => remove(live, e));
                        }}
                      >
                        确认删除
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setRemoving(null);
                        }}
                      >
                        取消
                      </button>
                    </div>
                  )}
                  <div className="tg-lsub">{treeText || "未配置条件"}</div>
                  <div className="tg-ltags">
                    <span className="tg-ltag tg-lcode">
                      {cfg.code || e.name}
                    </span>
                    <span className="tg-ltag">
                      {children(cfg.tree).length} 条条件
                    </span>
                    <span className="tg-ltag tg-lell">
                      {cfg.action || "未填命中提示"}
                    </span>
                  </div>
                </div>
              ))
            )}
          </div>
        </aside>
      )}
      <div className="tg-main">
      <div className="tg-row">
        <div style={{ flex: 1 }}>
          <h2>
            {testing ? "规则执行测试" : d.title || "新建接口规则"}
            {!testing && (
              <>
                <span className="tg-chip">SDMS · H5{d.code ? " · " + d.code : ""}</span>
                <span className={"tg-state " + (dirty ? "warn" : "ok")}>
                  {dirty ? "未保存" : editSeq ? "已生效" : "草稿"}
                </span>
              </>
            )}
          </h2>
        </div>
        <Button
          disabled={busy}
          onClick={() =>
            !testing && dirty
              ? job((live) => save(live, true))
              : navigate(testing ? "tagConfig" : "tagTest")
          }
        >
          {testing ? "返回配置" : dirty ? "保存并测试" : "执行测试 →"}
        </Button>
      </div>
      {!testing &&
        (cat.offline || Object.values(meta).some((m) => m.offline)) && (
          <Alert
            type="warning"
            message="内网字典连接异常，当前使用本地字典快照。患者查询仍需实时连接。"
          />
        )}
      {error && <Alert type="error" message={error} showIcon />}
      {notice && <Alert type="success" message={notice} showIcon />}
      {!testing && (
        <div className="tg-steps">
          {[
            ["基本信息", ".tg-info"],
            ["触发条件", ".tg-cond"],
            ["推荐动作", ".tg-rec"],
            ["命中提示", ".tg-save"],
          ].map(([t, sel], i) => (
            <a
              key={t}
              className={i === step ? "on" : ""}
              onClick={() => {
                setStep(i);
                document.querySelector(sel)?.scrollIntoView({ block: "start", behavior: "smooth" });
              }}
            >
              <i>{i + 1}</i>
              {t}
            </a>
          ))}
        </div>
      )}
      <Spin spinning={busy}>
        {!testing ? (
          <>
            <section className="tg-info">
              <div className="tg-row">
                <Select
                  style={{ flex: 1, minWidth: 190 }}
                  placeholder="打开已保存规则"
                  value={editingVersion?.name === d.code ? editSeq : undefined}
                  options={versions}
                  onChange={(s) => load(history.find((e) => e.seq === s))}
                />
                <Button onClick={() => load()}>新建</Button>
                <Button
                  disabled={!cat.tags.length}
                  onClick={() => job(example)}
                >
                  载入示例
                </Button>
                <Button
                  onClick={() =>
                    job(async (live) => {
                      const data = await api("catalog?refresh=true");
                      if (live()) setCat(data);
                    })
                  }
                >
                  刷新字典
                </Button>
              </div>
              <div className="tg-grid">
                <label>
                  规则编码
                  <Input
                    placeholder="例如 SDMS_001"
                    value={d.code}
                    onChange={(e) => patch({ code: e.target.value })}
                  />
                </label>
                <label>
                  规则名称
                  <Input
                    value={d.title}
                    placeholder="输入规则名称"
                    onChange={(e) => patch({ title: e.target.value })}
                  />
                </label>
              </div>
            </section>
            <section className="tg-cond">
              <div className="tg-row">
                <b>触发条件（{view === "画布" ? "画布" : "组内关系可选 AND / OR"}）</b>
                <Tag color="cyan">
                  {cat.categories.length} 个分类 · {cat.tags.length} 个条件
                </Tag>
                <Segmented
                  value={view}
                  options={["页面", "画布", "双栏"]}
                  onChange={layout}
                />
              </div>
              <div className={view === "双栏" ? "tg-both" : ""}>
                {view !== "页面" && (
                  <ConditionFlow
                    key={
                      view +
                      JSON.stringify(d.tree) +
                      JSON.stringify(d.recommend || []) +
                      (d.action || "")
                    }
                    draft={d}
                    fields={fields}
                    phases={phases}
                    states={states}
                    open={open}
                    recommendations={(d.recommend || [])
                      .map((r) => {
                        const dictObj = dicts.find((x) => x.key === r.dict);
                        const itemObj = dictObj?.items.find(
                          (x) => x.id === r.id,
                        );
                        if (!dictObj || !itemObj) return null;
                        return {
                          ...itemObj,
                          dictLabel: dictObj.label,
                          note: r.note,
                        };
                      })
                      .filter(Boolean)}
                    onEditRecommend={() => {
                      setStep(2);
                      document
                        .querySelector(".tg-rec")
                        ?.scrollIntoView({ block: "start", behavior: "smooth" });
                    }}
                  />
                )}
                {view !== "画布" && editor("0")}
              </div>
              <Modal
                width={850}
                title="编辑条件组"
                open={editing !== null}
                onCancel={() => open(null)}
                footer={
                  <Button type="primary" onClick={() => open(null)}>
                    完成
                  </Button>
                }
              >
                <div className="tg">
                  <Spin spinning={busy}>
                    {editing !== null && editor(editing)}
                  </Spin>
                </div>
              </Modal>
            </section>
            <section className="tg-rec">
              <div className="tg-row">
                <b>推荐动作</b>
                <Tag color="cyan">
                  {dicts.length} 个配置字典 · {(d.recommend || []).length} 项
                </Tag>
                <small style={{ textAlign: "right" }}>
                  命中时随提示内容一并返回，保存时写入字典条目快照
                </small>
              </div>
              <div className="tg-rec-body">
                {(d.recommend || []).map((r, i) => {
                  const dictObj = dicts.find((x) => x.key === r.dict);
                  const itemObj = dictObj?.items.find((x) => x.id === r.id);
                  const updateRec = (changes) =>
                    patch({
                      recommend: d.recommend.map((x, j) =>
                        j === i ? { ...x, ...changes } : x,
                      ),
                    });
                  return (
                    <div className="tg-rec-item" key={i}>
                      <div className="tg-rec-fields">
                        <Select
                          aria-label="配置字典"
                          placeholder="选择字典"
                          value={r.dict || undefined}
                          options={dicts.map((x) => ({
                            value: x.key,
                            label: x.label,
                          }))}
                          onChange={(v) => updateRec({ dict: v, id: "" })}
                        />
                        <Select
                          aria-label="字典条目"
                          showSearch
                          optionFilterProp="label"
                          disabled={!dictObj}
                          placeholder={dictObj ? "搜索" + dictObj.label : "请先选字典"}
                          value={r.id || undefined}
                          options={(dictObj?.items || []).map((it) => ({
                            value: it.id,
                            label:
                              it.name +
                              " · " +
                              it.category +
                              " · " +
                              it.code,
                          }))}
                          onChange={(v) => updateRec({ id: v })}
                        />
                        <Input
                          aria-label="推荐说明"
                          placeholder="补充说明（可选）"
                          maxLength={200}
                          value={r.note || ""}
                          onChange={(e) => updateRec({ note: e.target.value })}
                        />
                        <Button
                          type="text"
                          danger
                          onClick={() =>
                            patch({
                              recommend: d.recommend.filter((_, j) => j !== i),
                            })
                          }
                        >
                          删除
                        </Button>
                      </div>
                      {itemObj && (
                        <div className="tg-rec-meta">
                          <span className="tg-src">{itemObj.category}</span>
                          <span className="tg-chip">{itemObj.code}</span>
                          {itemObj.execMode && (
                            <span className="tg-src local">
                              {EXEC_MODE_LABELS[itemObj.execMode] || itemObj.execMode}
                            </span>
                          )}
                          {itemObj.requireReason && (
                            <span className="tg-lbadge">需填理由/签名</span>
                          )}
                          {itemObj.detail && <small>{itemObj.detail}</small>}
                        </div>
                      )}
                    </div>
                  );
                })}
                <div className="tg-add">
                  <button
                    disabled={(d.recommend || []).length >= 20 || !dicts.length}
                    onClick={() =>
                      patch({
                        recommend: [
                          ...(d.recommend || []),
                          { dict: dicts[0]?.key || "order", id: "", note: "" },
                        ],
                      })
                    }
                  >
                    ＋ 添加推荐动作
                  </button>
                </div>
              </div>
            </section>
            <section className="tg-save">
              <Tag color={dirty ? "orange" : "green"}>
                {dirty
                  ? "有未保存的修改"
                  : editSeq
                    ? "已保存 #" + editSeq
                    : "新建规则"}
              </Tag>
              <label>
                命中提示
                <Input
                  placeholder="命中后在执行页显示的内容"
                  value={d.action}
                  onChange={(e) => patch({ action: e.target.value })}
                />
              </label>
              <div className="tg-contract">
                <div className="tg-contract-head">
                  <b>业务系统展示约定</b>
                  <small>
                    位置 <code>{posLabel(d.displayPosition)} ({d.displayPosition})</code> · 形态 <code>{formLabel(d.actionForm)} ({d.actionForm})</code>
                    {d.secondaryActionForm && (
                      <> + <code>{formLabel(d.secondaryActionForm)} ({d.secondaryActionForm})</code></>
                    )}
                    {" · "}级别 <code>{severityLabel(d.severity)}</code>
                  </small>
                </div>
                <div className="tg-contract-grid">
                  <div>
                    <div className="tg-contract-label">显示位置</div>
                    <div className="tg-pos-grid">
                      {DISPLAY_POSITIONS.map((p) => {
                        const on = d.displayPosition === p.value;
                        return (
                          <button
                            type="button"
                            key={p.value}
                            className={"tg-pos-card" + (on ? " on" : "")}
                            onClick={() => patch({ displayPosition: p.value })}
                          >
                            <div className={"tg-pos-wire " + p.value}>
                              <div className="tg-wire-bar" />
                              <div className="tg-wire-body">
                                <div className="tg-wire-side" />
                                <div className="tg-wire-lines">
                                  <i />
                                  <i />
                                  <i />
                                </div>
                              </div>
                              <span className="tg-wire-pill">命中提示</span>
                            </div>
                            <b>{p.label}</b>
                            <small>{p.desc}</small>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  <div>
                    <div className="tg-contract-label">动作形态</div>
                    <div className="tg-form-grid">
                      {ACTION_FORMS.map((f) => {
                        const on = d.actionForm === f.value;
                        return (
                          <button
                            type="button"
                            key={f.value}
                            className={"tg-form-card" + (on ? " on" : "")}
                            style={on ? { borderColor: f.border } : undefined}
                            onClick={() => patch({ actionForm: f.value })}
                          >
                            <div className="tg-form-head">
                              <i style={{ background: f.dot }} />
                              <b>{f.label}</b>
                            </div>
                            <div className="tg-form-mock">
                              {renderFormMock(f.value)}
                            </div>
                            <small>{f.desc}</small>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
                <div className="tg-contract-extra">
                  <label>
                    辅助形态（可选）
                    <Select
                      allowClear
                      placeholder="无（如：顶部标识 + 提示卡）"
                      value={d.secondaryActionForm || undefined}
                      options={ACTION_FORMS.map((x) => ({
                        value: x.value,
                        label: x.label + " (" + x.value + ")",
                      }))}
                      onChange={(v) => patch({ secondaryActionForm: v || null })}
                    />
                  </label>
                  <label>
                    严重级别
                    <Select
                      value={d.severity || "medium"}
                      options={SEVERITIES}
                      onChange={(v) => patch({ severity: v })}
                    />
                  </label>
                  <label>
                    界面节点（可选）
                    <Select
                      allowClear
                      showSearch
                      placeholder="如：门诊病历 / 住院医嘱"
                      value={d.uiNode || undefined}
                      options={UI_NODES.map((v) => ({ value: v, label: v }))}
                      onChange={(v) => patch({ uiNode: v || "" })}
                    />
                  </label>
                  <label>
                    触发时机（可选）
                    <Select
                      allowClear
                      showSearch
                      placeholder="如：保存或提交前"
                      value={d.triggerTiming || undefined}
                      options={TRIGGER_TIMINGS.map((v) => ({ value: v, label: v }))}
                      onChange={(v) => patch({ triggerTiming: v || "" })}
                    />
                  </label>
                  <label style={{ gridColumn: "1 / -1" }}>
                    防打扰 / 降级策略（可选）
                    <Input
                      placeholder="例如：同一提醒忽略 3 次后自动降级，不再弹出"
                      maxLength={100}
                      value={d.mutePolicy || ""}
                      onChange={(e) => patch({ mutePolicy: e.target.value })}
                    />
                  </label>
                </div>
              </div>
              <div className="tg-row">
                <Input
                  style={{ maxWidth: 170 }}
                  placeholder="操作人（保存必填）"
                  status={error && !actor.trim() ? "error" : undefined}
                  value={actor}
                  onChange={(e) => {
                    sign(e.target.value);
                    warn("");
                  }}
                />
                <Button
                  type="primary"
                  disabled={!dirty && !!editSeq}
                  onClick={() => job(save)}
                >
                  编译并保存
                </Button>
                <Button
                  onClick={() =>
                    dirty
                      ? job((live) => save(live, true))
                      : navigate("tagTest")
                  }
                >
                  {dirty ? "保存并测试" : "测试已保存版本"}
                </Button>
              </div>
              {error && <Alert type="error" showIcon message={error} />}
              {notice && <Alert type="success" showIcon message={notice} />}
            </section>
          </>
        ) : (
          <>
            <section>
              <b>选择规则版本</b>
              <Select
                style={{ width: "100%", marginTop: 10 }}
                disabled={busy}
                value={seq}
                options={versions}
                onChange={(s) => {
                  pin(
                    history.find(
                      (e) => e.name === history.find((v) => v.seq === s)?.name,
                    )?.seq !== s,
                  );
                  pick(s);
                  clear();
                }}
                placeholder="请选择已保存的规则"
              />
              {current && seq !== current.seq && (
                <Alert
                  type="warning"
                  message={"当前使用历史版本 #" + seq}
                  action={
                    <Button
                      onClick={() => {
                        pin(false);
                        pick(current.seq);
                        clear();
                      }}
                    >
                      使用最新版本 #{current.seq}
                    </Button>
                  }
                />
              )}
              {config && (
                <div className="tg-row tg-ver-params">
                  <span className="tg-chip">#{seq} · {config.code}</span>
                  <span className="tg-chip">{children(config.tree).length} 条条件</span>
                  <span className="tg-chip">
                    显示位置：{posLabel(config.displayPosition || "top_right")} ({config.displayPosition || "top_right"})
                  </span>
                  <span className="tg-chip">
                    动作形态：{formLabel(config.actionForm || "alert")} ({config.actionForm || "alert"})
                  </span>
                  <span className="tg-chip">
                    推荐动作：{(saved?.payload?.recs || config.recommend || []).length} 项
                  </span>
                  <small>{config.action}</small>
                </div>
              )}
            </section>
            {!config ? (
              <Empty description="请先配置并保存一条规则">
                <Button onClick={() => navigate("tagConfig")}>新建规则</Button>
              </Empty>
            ) : (
              <>
                <section>
                  <div className="tg-row">
                    <b>执行输入</b>
                    <Segmented
                      disabled={busy}
                      value={mode}
                      options={options(modes)}
                      onChange={(m) => {
                        clear();
                        choose(m);
                      }}
                    />
                  </div>
                  {mode === "manual" ? (
                    <>
                      <small>
                        空值按资料不足处理。可选择多个已返回的标签值。
                      </small>
                      {Object.entries(schema).map(([k, m]) => (
                        <label key={k}>
                          <span className="tg-lbl-row">
                            {m.label}{" "}
                            <span
                              className={
                                "tg-src" + (m.source === "local" ? " local" : "")
                              }
                            >
                              {m.source === "local" ? "本地字典" : "接口"}
                            </span>
                          </span>
                          <Select
                            style={{ width: "100%" }}
                            mode="multiple"
                            optionFilterProp="label"
                            placeholder="未返回"
                            allowClear
                            value={values[k] || []}
                            options={choices(m).map((v) => ({
                              label: v.name,
                              value: v.id,
                            }))}
                            onChange={(xs) => {
                              fill({ ...values, [k]: xs });
                              show(null);
                            }}
                          />
                        </label>
                      ))}
                      <Button
                        onClick={() => {
                          const vals = {};
                          for (const c of children(config.tree))
                            if (c.operator === "==")
                              vals[c.field] = [
                                ...new Set([...(vals[c.field] || []), c.value]),
                              ];
                          fill(vals);
                          show(null);
                        }}
                      >
                        填入规则中的正向值
                      </Button>
                    </>
                  ) : mode === "patient" ? (
                    <>
                      <label htmlFor="tag-patient">患者 ID</label>
                      <Input
                        id="tag-patient"
                        size="large"
                        autoComplete="off"
                        placeholder="输入患者 ID，按回车查询并执行"
                        value={raw}
                        disabled={busy}
                        allowClear
                        onPressEnter={(e) => {
                          if (!busy && raw.trim() && !e.nativeEvent.isComposing)
                            job(execute);
                        }}
                        onChange={(e) => {
                          write(e.target.value);
                          show(null);
                          warn("");
                        }}
                      />
                      <small>
                        每次执行先从内网 HTTP
                        接口查询该患者的全部标签，核对身份后再交给
                        Drools。仅限授权测试。
                      </small>
                      <details>
                        <summary>查看患者接口请求体（第 1 页）</summary>
                        <pre>
                          POST getPatientTagResultInfo{"\n"}
                          {JSON.stringify(
                            {
                              patientId: raw.trim(),
                              patientName: "",
                              tagValueCode: "",
                              tagValueName: "",
                              tagId: [],
                              tagName: "",
                              keyWord: "",
                              page: { pageNumber: 1, pageSize: 10 },
                            },
                            null,
                            2,
                          )}
                        </pre>
                      </details>
                    </>
                  ) : (
                    <>
                      <Input.TextArea
                        rows={6}
                        placeholder="粘贴脱敏的 data.records 或记录数组"
                        value={raw}
                        onChange={(e) => {
                          write(e.target.value);
                          show(null);
                        }}
                      />
                      <Button
                        onClick={() => {
                          write(
                            JSON.stringify(
                              children(config.tree)
                                .filter((n) => n.operator === "==")
                                .map((n) => ({
                                  tagId: n.field,
                                  ...(n.value === "__present__"
                                    ? {}
                                    : { tagValueId: n.value }),
                                })),
                              null,
                              2,
                            ),
                          );
                          show(null);
                        }}
                      >
                        生成脱敏示例
                      </Button>
                    </>
                  )}
                  {mode !== "manual" && localSchema.length > 0 && (
                    <div className="tg-local-box">
                      <div className="tg-row">
                        <b>本地字典输入</b>
                        <small>如就诊科室、就诊场景等非患者标签条件</small>
                      </div>
                      {localSchema.map(([k, m]) => (
                        <label key={k}>
                          <span className="tg-lbl-row">
                            {m.label}{" "}
                            <span className="tg-src local">本地字典</span>
                          </span>
                          <Select
                            style={{ width: "100%" }}
                            mode="multiple"
                            optionFilterProp="label"
                            placeholder="请选择（未选按资料不足处理）"
                            allowClear
                            value={ctx[k] || []}
                            options={choices(m).map((v) => ({
                              label: v.name,
                              value: v.id,
                            }))}
                            onChange={(xs) => {
                              fillCtx({ ...ctx, [k]: xs });
                              show(null);
                            }}
                          />
                        </label>
                      ))}
                    </div>
                  )}
                  <div className="tg-row">
                    <Button
                      type="primary"
                      loading={busy}
                      disabled={mode === "patient" && !raw.trim()}
                      onClick={() => job(execute)}
                    >
                      {mode === "patient"
                        ? "查询患者标签并执行规则"
                        : "执行规则"}
                    </Button>
                    <Button onClick={clear}>清空输入与结果</Button>
                  </div>
                  <details>
                    <summary>规则引擎调用说明</summary>
                    <pre>
                      POST /api/knowledge/tag-rules/execute{"\n"}
                      {JSON.stringify(
                        mode === "patient"
                          ? { ...request, patientId: "测试编号" }
                          : request,
                        null,
                        2,
                      )}
                    </pre>
                  </details>
                </section>
                {result?.mode === "patient" && (
                  <section>
                    <b>1 · 患者标签查询</b>
                    <p>
                      接口返回 {result.recordCount} 条记录，本规则取得{" "}
                      {result.mappedCount} / {Object.keys(schema).length}{" "}
                      个条件项的有效输入。
                    </p>
                    {!result.mappedCount && (
                      <Alert
                        showIcon
                        type="warning"
                        message={
                          result.recordCount
                            ? "已查到患者记录，但没有可供本规则判定的标签值。请核对所选规则的条件项。"
                            : "接口未返回该患者的标签记录。"
                        }
                      />
                    )}
                  </section>
                )}
                {result && (
                  <section>
                    <div className="tg-row">
                      <b>
                        {result.mode === "patient"
                          ? "2 · Drools 执行结果"
                          : "执行结果"}
                      </b>
                      <Tag color={colors[result.status]}>
                        {states[result.status]}
                      </Tag>
                      #{result.seq} · {modes[result.mode]}
                    </div>
                    {result.mode === "payload" && (
                      <small>
                        返回 {result.recordCount} 条记录 · 本规则有{" "}
                        {result.mappedCount} 个条件项取得有效输入
                      </small>
                    )}
                    {result.action && (
                      <>
                        <Alert type="success" message={result.action} />
                        {(result.displayPosition || result.actionForm) && (() => {
                          const posObj = DISPLAY_POSITIONS.find(
                            (x) => x.value === result.displayPosition,
                          );
                          const formObj = ACTION_FORMS.find(
                            (x) => x.value === result.actionForm,
                          );
                          return (
                            <div className="tg-contract-highlight">
                              {posObj && (
                                <div className="tg-ch-card pos">
                                  <div className={"tg-pos-wire " + posObj.value}>
                                    <div className="tg-wire-bar" />
                                    <div className="tg-wire-body">
                                      <div className="tg-wire-side" />
                                      <div className="tg-wire-lines">
                                        <i />
                                        <i />
                                        <i />
                                      </div>
                                    </div>
                                    <span className="tg-wire-pill">命中</span>
                                  </div>
                                  <div className="tg-ch-meta">
                                    <span className="tg-ch-label">显示位置</span>
                                    <div className="tg-ch-val">
                                      <b>{posObj.label}</b>
                                      <code>{posObj.value}</code>
                                    </div>
                                    <small>{posObj.desc}</small>
                                  </div>
                                </div>
                              )}
                              {formObj && (
                                <div
                                  className="tg-ch-card form"
                                  style={{ borderColor: formObj.border }}
                                >
                                  <div className="tg-ch-mock">
                                    {renderFormMock(formObj.value)}
                                  </div>
                                  <div className="tg-ch-meta">
                                    <span className="tg-ch-label">动作形态</span>
                                    <div className="tg-ch-val">
                                      <i
                                        className="tg-ch-dot"
                                        style={{ background: formObj.dot }}
                                      />
                                      <b style={{ color: formObj.border }}>
                                        {formObj.label}
                                      </b>
                                      <code>{formObj.value}</code>
                                    </div>
                                    <small>{formObj.desc}</small>
                                  </div>
                                </div>
                              )}
                            </div>
                          );
                        })()}
                      </>
                    )}
                    {result.recommendations?.length > 0 && (
                      <div className="tg-rec-result">
                        <div className="tg-rec-rhead">
                          <b>推荐动作</b>
                          <span>{result.recommendations.length} 项</span>
                        </div>
                        {result.recommendations.map((r, i) => (
                          <div className="tg-line" key={i}>
                            <span className="tg-src">{r.dictLabel}</span>
                            <span className="tg-key">{r.category}</span>
                            <b>{r.name}</b>
                            <span className="tg-chip">{r.code}</span>
                            {r.execMode && (
                              <span className="tg-src local">
                                {EXEC_MODE_LABELS[r.execMode] || r.execMode}
                              </span>
                            )}
                            {r.requireReason && (
                              <span className="tg-lbadge">需填理由/签名</span>
                            )}
                            {(r.note || r.detail) && (
                              <small>{r.note || r.detail}</small>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                    <details open className="tg-param-json">
                      <summary>传给业务系统的约定参数（JSON）</summary>
                      <pre>
                        {JSON.stringify(
                          {
                            seq: result.seq,
                            code: config.code,
                            title: config.title,
                            status: result.status,
                            matched: result.status === "HIT",
                            action: result.action ?? null,
                            displayPosition:
                              result.displayPosition !== undefined
                                ? result.displayPosition
                                : result.status === "HIT"
                                  ? config.displayPosition || "top_right"
                                  : null,
                            actionForm:
                              result.actionForm !== undefined
                                ? result.actionForm
                                : result.status === "HIT"
                                  ? config.actionForm || "alert"
                                  : null,
                            secondaryActionForm:
                              result.secondaryActionForm ?? null,
                            severity: result.severity ?? null,
                            uiNode: result.uiNode ?? (config.uiNode || null),
                            triggerTiming:
                              result.triggerTiming ??
                              (config.triggerTiming || null),
                            mutePolicy:
                              result.mutePolicy ?? (config.mutePolicy || null),
                            recommendations: result.recommendations || [],
                          },
                          null,
                          2,
                        )}
                      </pre>
                    </details>
                    <div className="tg-row">
                      {Object.entries(result.branches).map(([path, status]) => {
                        const node = at(config.tree, path);
                        return node.children ? (
                          <Tag key={path} color={colors[status]}>
                            {nameOf(path)} · {node.gate.toUpperCase()} ·{" "}
                            {states[status]}
                          </Tag>
                        ) : null;
                      })}
                    </div>
                    {result.trace.map((r) => (
                      <div className="tg-trace" key={r.path}>
                        <div>
                          <span
                            className={
                              "tg-src" + (r.source === "local" ? " local" : "")
                            }
                            style={{ marginRight: 6 }}
                          >
                            {r.source === "local" ? "本地字典" : "接口"}
                          </span>
                          <b>{r.label}</b>{" "}
                          {r.operator === "==" ? "包含" : "不包含"} {r.expected}
                          <br />
                          <small>
                            {nameOf(r.path.split(".").slice(0, -1).join("."))} ·
                            实际值 {r.actual.join("、") || "未返回"}
                          </small>
                        </div>
                        <Tag color={colors[r.status]}>{states[r.status]}</Tag>
                      </div>
                    ))}
                    <details>
                      <summary>查看 Drools 编译结果</summary>
                      <pre>{result.drl}</pre>
                    </details>
                  </section>
                )}
              </>
            )}
          </>
        )}
      </Spin>
      </div>
    </div>
  );
}
