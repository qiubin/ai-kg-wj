import { lazy, Suspense, type ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Segmented, Space, Tag } from 'antd';

const ResearchData = lazy(() => import('./ResearchData'));

export function ResearchSwitch({ mode, children }: { mode: 'graph' | 'rules'; children: ReactNode }) {
  const [params, set] = useSearchParams();
  const active = params.get('source') === 'hcm-research';
  return (
    <>
      <Space wrap style={{ marginBottom: 10 }}>
        <Segmented
          value={active ? 'research' : 'normal'}
          options={[
            { label: '正式数据', value: 'normal' },
            { label: '预研数据 · 肥厚型心肌病', value: 'research' },
          ]}
          onChange={(v) => set(v === 'research' ? { source: 'hcm-research' } : {})}
        />
        {active && (
          <>
            <Tag color="orange">未经专家审核 · CDSS 仅模拟发布</Tag>
            <Link to={(mode === 'graph' ? '/rules' : '/knowledge-data/graph') + '?source=hcm-research'}>
              {mode === 'graph' ? '查看预研规则' : '查看预研图谱'}
            </Link>
          </>
        )}
      </Space>
      {active ? (
        <Suspense fallback="正在加载预研数据…">
          <ResearchData key={mode} mode={mode} />
        </Suspense>
      ) : (
        children
      )}
    </>
  );
}
