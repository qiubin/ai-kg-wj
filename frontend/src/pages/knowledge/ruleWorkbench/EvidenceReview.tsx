import { useEffect, useState } from 'react';
import { Alert, Button, Drawer, Empty, Space, Spin, Tag, Typography } from 'antd';
import { listUnusedRuleEvidence, type GeneratedRule, type RuleCategory, type UnusedRuleEvidence } from '../../../api/knowledge';
import type { DiseaseBucket } from './shared';

export function EvidenceReview({ disease, category, rules }: {
  disease: DiseaseBucket;
  category: RuleCategory;
  rules: GeneratedRule[];
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<UnusedRuleEvidence[]>();
  const [failure, setFailure] = useState('');
  const differential = category === 'differential';
  useEffect(() => {
    if (!open && !differential) return;
    let cancelled = false;
    setFailure('');
    setItems(undefined);
    listUnusedRuleEvidence(disease.diseaseCode, category)
      .then(rows => { if (!cancelled) setItems(rows); })
      .catch(error => { if (!cancelled) setFailure(error?.message || '读取依据失败，请关闭后重试'); });
    return () => { cancelled = true; };
  }, [open, differential, disease.diseaseCode, category, rules]);
  const urgent = items?.filter(item => item.urgent).length || 0;
  return <>
    <Button size="small" danger={urgent > 0} onClick={() => setOpen(true)}>
      未采用依据{urgent ? ` · 优先复核 ${urgent}` : items ? ` (${items.length})` : ''}
    </Button>
    <Drawer open={open} onClose={() => setOpen(false)} width={560}
      title={`${disease.diseaseName} · 未采用依据`}>
      <Alert showIcon type="info" title="仅列出尚未被本类待审或启用规则引用的图谱依据。优先复核标记仅供审核，不触发临床提示。" />
      {failure ? <Alert type="error" title={failure} /> : !items ? <Spin /> :
        items.length === 0 ? <Empty description="暂无未采用依据" /> : items.map(item =>
          <div key={item.edge_id} style={{ paddingBlock: 16, borderBottom: '1px solid #e2e8f0' }}>
            <Space size={4} wrap>
              {item.urgent && <Tag color="red">优先复核</Tag>}
              <Tag>{item.kind}</Tag><Typography.Text strong>{item.name}</Typography.Text>
              {item.status === 'pending' && <Tag color="orange">图谱待审</Tag>}
            </Space>
            <Typography.Paragraph style={{ marginBlock: 6 }}>{item.reason}</Typography.Paragraph>
            {item.sources.map(({ quote, title }, index) => <div key={index}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>{title}</Typography.Text>
              {quote && <Typography.Paragraph type="secondary" ellipsis={{ rows: 4, expandable: true, symbol: '展开原文' }}>
                {quote}
              </Typography.Paragraph>}
            </div>)}
          </div>)}
    </Drawer>
  </>;
}
