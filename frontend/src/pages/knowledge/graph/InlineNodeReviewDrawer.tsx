import { Alert, Button, Drawer, Form, Space, Spin, message } from 'antd';
import { useEffect, useRef, useState, type ComponentProps } from 'react';
import { getKgNodeDetail, resolveKgConflicts, updateKgNode } from '../../../api/knowledge';
import type { PropertyPatchItem } from '../NodeAiReview';
import { errorText } from './constants';
import { NodeInfoSection } from './NodeInfoSection';
import { adoptedAiPatchKeys, applyNodePropertyPatches, nodeReviewProperties, populateNodeReviewForm } from './nodeReviewForm';
import type { NodeTableRow } from './nodeTableColumns';

export interface InlineNodeReviewTarget {
  id: string;
  name?: string;
  propertyKey?: string;
  focusCode?: boolean;
  patches?: PropertyPatchItem[];
}

type NodeInfoProps = Pick<ComponentProps<typeof NodeInfoSection>,
  'nodeTypeOptions' | 'docMap' | 'propLabelMap' | 'openSourceView'>;

export function InlineNodeReviewDrawer({
  target,
  refreshKey,
  onClose,
  onChanged,
  onResolveExamBasis,
  onAiVerify,
  ...infoProps
}: NodeInfoProps & {
  target: InlineNodeReviewTarget;
  refreshKey: number;
  onClose: () => void;
  onChanged: (id: string) => void;
  onResolveExamBasis: (node: NodeTableRow) => void;
  onAiVerify: (node: NodeTableRow) => void;
}) {
  const [form] = Form.useForm();
  const [loaded, setLoaded] = useState<{ node: NodeTableRow; version: string }>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [saving, setSaving] = useState(false);
  const [adopting, setAdopting] = useState<string | null>(null);
  const [resolvingConflicts, setResolvingConflicts] = useState(false);
  const contentRef = useRef<HTMLDivElement>(null);
  const appliedPatches = useRef<PropertyPatchItem[] | undefined>(undefined);
  const { id, patches, propertyKey, focusCode } = target;
  const version = `${refreshKey}:${retry}`;
  const node = loaded?.version === version ? loaded.node : undefined;
  const busy = saving || Boolean(adopting) || resolvingConflicts;

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    getKgNodeDetail(id, controller.signal)
      .then(({ node: detail }) => {
        if (controller.signal.aborted) return;
        populateNodeReviewForm(form, detail);
        setLoaded({ node: detail, version });
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setLoaded(undefined);
          setError(errorText(err));
        }
      });
    return () => controller.abort();
  }, [form, id, version]);

  useEffect(() => {
    if (!node || !patches?.length || appliedPatches.current === patches) return;
    appliedPatches.current = patches;
    form.setFieldValue('properties', applyNodePropertyPatches(form.getFieldValue('properties') || [], patches));
    message.success(`已回填 ${patches.length} 项属性，请核对后保存`);
  }, [form, node, patches]);

  useEffect(() => {
    if (!node || (!propertyKey && !focusCode)) return;
    const frame = requestAnimationFrame(() => {
      const selector = propertyKey
        ? `[data-review-conflict=${CSS.escape(propertyKey)}]`
        : '[data-review-code]';
      contentRef.current?.querySelector(selector)?.scrollIntoView({ block: 'start' });
    });
    return () => cancelAnimationFrame(frame);
  }, [node, propertyKey, focusCode]);

  const save = async (conflict?: { key: string; value: string; sourceId: string; sourceLabel: string }) => {
    if (!node || busy) return;
    if (conflict) setAdopting(`${conflict.key}::${conflict.sourceId}`);
    else setSaving(true);
    try {
      const values = await form.validateFields();
      const properties = nodeReviewProperties(values.properties);
      if (conflict) properties[conflict.key] = conflict.value;
      // 回填后没被人工改动的 AI 建议字段：记 AI 血缘（多文档差异采纳不算）
      const adoptedAiFields = conflict ? [] : adoptedAiPatchKeys(patches, properties);
      await updateKgNode(id, {
        name: values.name,
        label: values.label,
        code: values.code,
        properties,
        ...(adoptedAiFields.length ? { ai_adopted_fields: adoptedAiFields } : {}),
        ...(conflict ? {
          resolved_conflict_keys: [conflict.key],
          ...(conflict.sourceId ? { adopted_property_sources: { [conflict.key]: conflict.sourceId } } : {}),
        } : node.status === 'pending' ? { status: 'active' } : {}),
      });
      onChanged(id);
      if (conflict) message.success(`已采纳「${conflict.sourceLabel}」的属性值`);
      else {
        message.success(node.status === 'pending' ? '已保存并确认' : '保存成功');
        onClose();
      }
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) {
        message.error(`保存失败：${errorText(err)}`);
      }
    } finally {
      setAdopting(null);
      setSaving(false);
    }
  };

  const handleAiResolveConflicts = async () => {
    if (!node || busy) return;
    setResolvingConflicts(true);
    try {
      const res = await resolveKgConflicts({ node_ids: [id], force: true });
      if (res.skipped_reason) {
        message.warning(`未执行 AI 融合：${res.skipped_reason}`);
      } else if (res.resolved_properties > 0) {
        const extra = res.unresolved_properties > 0 ? `，另有 ${res.unresolved_properties} 项实质分歧保留供人工确认` : '';
        message.success(`AI 已自动确认 ${res.resolved_properties} 项属性差异${extra}`);
      } else if (res.unresolved_properties > 0) {
        message.info(`AI 判定 ${res.unresolved_properties} 项存在实质医学分歧，已保留理由供人工确认`);
      } else {
        message.info('当前节点没有待消解的多文档属性差异');
      }
      onChanged(id);
      setRetry((count) => count + 1);
    } catch (err) {
      message.error(`AI 融合确认失败：${errorText(err)}`);
    } finally {
      setResolvingConflicts(false);
    }
  };

  return (
    <Drawer
      open
      title={`审核节点 · ${node?.name || target.name || id}`}
      width="min(900px, 100vw)"
      zIndex={1100}
      onClose={() => { if (!busy) onClose(); }}
      closable={!busy}
      footer={<Space>
        <Button disabled={busy} onClick={onClose}>关闭</Button>
        <Button type="primary" loading={saving} disabled={!node || Boolean(adopting)} onClick={() => void save()}>
          {node?.status === 'pending' ? '保存并确认' : '保存'}
        </Button>
        {node?.label === 'ExamBasis' && !node.dict_term_code && (
          <Button disabled={busy} onClick={() => onResolveExamBasis(node)}>补字典</Button>
        )}
      </Space>}
    >
      {node ? (
        <div ref={contentRef}>
          <NodeInfoSection
            {...infoProps}
            selectedNode={node}
            drawerForm={form}
            formName={`inline-node-review-${id}`}
            onAiVerifyProperties={() => onAiVerify(node)}
            onAdoptConflict={(key, value, sourceId, sourceLabel) => save({ key, value, sourceId, sourceLabel })}
            adoptingConflictKey={adopting}
            onAiResolveConflicts={handleAiResolveConflicts}
            resolvingConflicts={resolvingConflicts}
          />
        </div>
      ) : error ? (
        <Alert type="error" showIcon message="加载节点详情失败" description={error}
          action={<Button onClick={() => setRetry((count) => count + 1)}>重试</Button>} />
      ) : <div className="kg-review-loading"><Spin /></div>}
    </Drawer>
  );
}
