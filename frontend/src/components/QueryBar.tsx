import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Space } from 'antd';
import { useState, type ReactNode } from 'react';

type Fields = Record<string, string | boolean | number | undefined>;

function sameValues<T extends Fields>(left: T, right: T) {
  return Object.keys({ ...left, ...right }).every(key => left[key] === right[key]);
}

// 只有提交后的条件用于分页、刷新和批量操作。外部导航或快捷筛选改变条件时同步草稿。
export function useQueryDraft<T extends Fields>(applied: T, defaults: NoInfer<T>, onApply: (next: T, reset: boolean) => void) {
  const [base, setBase] = useState(applied);
  const [draft, setDraft] = useState(applied);
  if (!sameValues(base, applied)) {
    setBase(applied);
    setDraft(applied);
  }

  function submit(reset: boolean) {
    const next = reset ? defaults : draft;
    setDraft(applied);
    onApply(next, reset);
  }

  const dirty = !sameValues(draft, applied);
  return {
    draft, dirty,
    update: (patch: Partial<T>) => setDraft(current => ({ ...current, ...patch })),
    bar: { dirty, onQuery: () => submit(false), onReset: () => submit(true) },
  };
}

export function QueryBar({ children, dirty, onQuery, onReset, small, loading }: {
  children: ReactNode;
  dirty: boolean;
  onQuery: () => void;
  onReset: () => void;
  small?: boolean;
  loading?: boolean;
}) {
  const size = small ? 'small' : 'middle';
  return (
    <div className="query-bar" role="search" aria-label="列表筛选" onKeyDown={event => {
      // 选择器中的回车用于选项确认，中文输入法的回车用于确认候选词。
      if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.defaultPrevented) return;
      if (!(event.target instanceof HTMLInputElement) || !['text', 'search'].includes(event.target.type)) return;
      if (event.target.closest('.ant-select')) return;
      event.preventDefault();
      if (!loading) onQuery();
    }}>
      {children}
      <Space size={8} className="query-actions">
        <Button size={size} type="primary" icon={<SearchOutlined />} loading={loading}
          className={dirty ? 'query-pending' : undefined} title={dirty ? '筛选条件已修改，点击查询后生效' : '查询'}
          onClick={onQuery}>查询</Button>
        <Button size={size} icon={<ReloadOutlined />} onClick={onReset}>重置</Button>
      </Space>
    </div>
  );
}
