import React, { useState } from "react";
import ReactFlow, { Background, Controls, MarkerType } from "reactflow";

export default function ConditionFlow({
  draft,
  fields,
  phases,
  states,
  result,
  open,
  recommendations,
  onEditRecommend,
}) {
  const [positions, move] = useState({});
  const nodes = [],
    edges = [];
  function node(id, x, y, label, kind, type = "default") {
    nodes.push({
      id,
      position: { x, y },
      ...positions[id],
      type,
      className: "cf-" + kind,
      style: { width: 276, padding: 0 },
      data: { label },
    });
  }
  function link(source, target) {
    edges.push({
      id: source + "-" + target,
      source,
      target,
      type: "smoothstep",
      style: { stroke: "#5086ac", strokeWidth: 2 },
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color: "#5086ac",
        width: 18,
        height: 18,
      },
    });
  }
  let column = 0;
  function plot(g, path) {
    const groups = [],
      rows = [];
    g.children.forEach((child, i) => {
      const id = path + "." + i;
      if (child.children) groups.push(plot(child, id));
      else {
        const { field, operator, value } = child,
          f = fields[field];
        const line = f
          ? f.label +
            " " +
            operator +
            " " +
            (value === ""
              ? "待填写"
              : (phases[value] ??
                { true: "是", false: "否" }[value] ??
                value)) +
            (f.unit || "")
          : "请选择条件";
        rows.push(
          <span key={id} title={line}>
            <span className="cf-field">{f?.label || line}</span>
            {f && <b>{line.slice(f.label.length)}</b>}
          </span>,
        );
      }
    });
    const x = groups.length
      ? (groups[0].x + groups.at(-1).x) / 2
      : column++ * 310;
    const y = groups.length
      ? Math.max(...groups.map((c) => c.bottom)) + 64
      : 100;
    node(
      path,
      x,
      y,
      <>
        <div className="cf-head">
          {path === "0"
            ? "根条件组"
            : "组 " +
              path
                .split(".")
                .slice(1)
                .map((i) => Number(i) + 1)
                .join(".")}
          　{g.gate.toUpperCase()}　{states[result?.branches?.[path]]}
        </div>
        <button className="nodrag" onClick={() => open(path)}>
          {rows}
          <strong>编辑 / 新增条件</strong>
        </button>
      </>,
      g.gate === "and" ? "scope" : "trigger",
    );
    if (groups.length) groups.forEach((c) => link(c.path, path));
    else link("input", path);
    return { path, x, bottom: y + 80 + rows.length * 30 };
  }
  const root = plot(draft.tree, "0"),
    y = root.bottom + 64;
  node("input", root.x, 0, "病例输入", "terminal", "input");
  const showRec = Array.isArray(recommendations);
  node(
    "action",
    showRec ? root.x - 160 : root.x,
    y,
    <div title={draft.action}>
      {states[result?.status] || "命中动作"} · {draft.action || "待配置"}
    </div>,
    "terminal",
    "output",
  );
  link("0", "action");
  if (showRec) {
    node(
      "recommend",
      root.x + 160,
      y,
      <>
        <div className="cf-head cf-rec-head">
          推荐动作（{recommendations.length}）
        </div>
        <button
          className="nodrag"
          onClick={() => onEditRecommend?.()}
        >
          {recommendations.length ? (
            recommendations.map((r, i) => (
              <span key={i} title={r.name + (r.note ? " · " + r.note : "")}>
                <span className="cf-rec-pill">{r.dictLabel}</span>
                <span className="cf-field">{r.name}</span>
              </span>
            ))
          ) : (
            <span className="cf-empty">未配置推荐动作</span>
          )}
          <strong>编辑 / 添加推荐动作</strong>
        </button>
      </>,
      "rec",
      "output",
    );
    link("0", "recommend");
  }
  return (
    <div className="cf-board">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={(changes) =>
          move((old) => {
            const next = { ...old };
            for (const c of changes)
              if (c.type === "dimensions" && c.dimensions)
                next[c.id] = { ...next[c.id], ...c.dimensions };
              else if (c.type === "position" && c.position)
                next[c.id] = { ...next[c.id], position: c.position };
            return next;
          })
        }
        fitView
        fitViewOptions={{ padding: 0.12, maxZoom: 1.1 }}
        minZoom={0.08}
        nodesConnectable={false}
        deleteKeyCode={null}
      >
        <Background gap={16} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
