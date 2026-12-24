import { Table } from 'antd';
import type { TableProps } from 'antd';

/**
 * Table + 首列「序号」。
 * 序号按当前页从 1 开始编号；分页、排序、选择等全部沿用 antd Table 原行为。
 */
export function SeqTable<T extends object>({ columns, ...rest }: TableProps<T>) {
  return (
    <Table<T>
      {...rest}
      columns={[
        { title: '序号', className: 'seq-number', width: 48, align: 'center', render: (_v, _r, index) => index + 1 },
        ...(columns ?? [])
      ]}
    />
  );
}
