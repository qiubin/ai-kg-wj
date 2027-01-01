import React, { useEffect, useState } from "react";
import ReactFlow, {
  Background,
  Controls,
  Handle,
  Position,
  MarkerType,
  useNodesState,
} from "reactflow";

function Block({ data }) {
  return (
    <div className={"hc-block " + data.kind}>
      {data.kind !== "start" && (
        <Handle type="target" position={Position.Top} />
      )}
      <strong>{data.title}</strong>
      {data.keys?.map((key) => (
        <button
          className={
            "nodrag " +
            (data.missing.includes(key) ? "missing " : "") +
            (data.selected === key ? "selected" : "")
          }
          key={key}
          onClick={() => data.jump(key)}
        >
          <span>{data.fields[key].label}</span>
          <b>{data.show(key)}</b>
        </button>
      ))}
      {data.kind !== "outcome" && !data.kind.startsWith("outcome ") && (
        <Handle type="source" position={Position.Bottom} />
      )}
    </div>
  );
}
const nodeTypes = { clinical: Block };
export default function ClinicalCanvas({
  rule,
  fields,
  inputs,
  result,
  states,
  phases,
  jump,
  selected,
}) {
  const [flow, setFlow] = useState(null);
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const active = result?.status;
  const missing = result?.missing_fields || [];
  const sections = rule.required_inputs.reduce(
    (list, k) => {
      if (
        k === "confirmed_hcm" ||
        k === "age_years" ||
        k === "young_population_confirmed"
      )
        list[0].push(k);
      else list[1].push(k);
      return list;
    },
    [[], []],
  );
  const groups = [
    ["病例字段", sections[0]],
    ["其他输入", sections[1]],
  ].filter(([, keys]) => keys.length);
  const show = (k) =>
    inputs[k] == null
      ? "未记录"
      : (phases[inputs[k]] ??
        (typeof inputs[k] === "boolean"
          ? inputs[k]
            ? "是"
            : "否"
          : inputs[k] + fields[k].unit));
  const content = [];
  const links = [];
  function block(id, kind, title, x, y, w, keys) {
    content.push({
      id,
      type: "clinical",
      position: { x, y },
      style: { width: w },
      data: { title, kind, keys, fields, missing, show, jump, selected },
    });
  }
  function connect(source, target, on = false) {
    const color = on ? "#0a897e" : "#aabdd2";
    links.push({
      id: source + "-" + target,
      source,
      target,
      type: "smoothstep",
      animated: on,
      style: { stroke: color, strokeWidth: on ? 3 : 1.4 },
      markerEnd: { type: MarkerType.ArrowClosed, color },
    });
  }
  block("start", "start", rule.id + "　病例输入", 122, 0, 196);
  let y = 76;
  groups.forEach(([label, keys], i) => {
    const id = "group" + i;
    block(id, "facts", label, 35, y, 370, keys);
    connect(i ? "group" + (i - 1) : "start", id);
    y += keys.length * 42 + 73;
  });
  block("logic", "logic", rule.module_label + " · 原版 DRL", 12, y, 416);
  connect("group" + (groups.length - 1), "logic");
  Object.entries(states).forEach(([status, title], i) => {
    block(
      status,
      "outcome " + (status === active ? "current" : ""),
      title,
      i * 112,
      y + 98,
      104,
    );
    connect("logic", status, status === active);
  });
  useEffect(() => {
    setNodes((old) =>
      content.map((node) => ({
        ...node,
        position: old.find((o) => o.id === node.id)?.position || node.position,
      })),
    );
  }, [rule.id, inputs, result, selected]);
  useEffect(() => {
    if (!flow) return;
    const el = flow.getViewport && document.getElementById("clinical-flow");
    const resize = new ResizeObserver(() =>
      flow.fitView({ padding: 0.07, maxZoom: 1.15 }),
    );
    if (el) resize.observe(el);
    return () => resize.disconnect();
  }, [flow]);
  return (
    <div className="hc-board">
      <div className="hc-caption">
        <b>规则画布</b>
        <small>字段分组示意 · 高亮为实际返回结果</small>
      </div>
      <div id="clinical-flow">
        <ReactFlow
          nodes={nodes}
          edges={links}
          nodeTypes={nodeTypes}
          onNodesChange={onNodesChange}
          onInit={setFlow}
          nodesConnectable={false}
          deleteKeyCode={null}
          minZoom={0.25}
          fitView
          fitViewOptions={{ padding: 0.07, maxZoom: 1.15 }}
        >
          <Background gap={16} color="#cbd8e5" />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <small>点击字段定位输入框，拖动节点可调整布局。</small>
    </div>
  );
}
