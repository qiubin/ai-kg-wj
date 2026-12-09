import { Table } from 'antd';
import type { TableProps } from 'antd';
import { useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../utils/tablePagination';

/**
 * Table + 首列「序号」。
 * - 受控分页（传了 pagination.current，如服务端分页）直接用调用方的页码算偏移；
 * - 非受控分页由本组件接管页码，翻页时序号跨页连续；
 * - pagination={false} 时按 1..N 编号。
 */
export function SeqTable<T extends object>({ columns, pagination, dataSource, ...rest }: TableProps<T>) {
  const initialPageSize =
    pagination
      ? pagination.pageSize ?? pagination.defaultPageSize ?? DEFAULT_TABLE_PAGE_SIZE
      : DEFAULT_TABLE_PAGE_SIZE;
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(initialPageSize);

  if (pagination === false) {
    return (
      <Table<T>
        {...rest}
        dataSource={dataSource}
        columns={[
          { title: '序号', width: 48, align: 'center', render: (_v, _r, index) => index + 1 },
          ...(columns ?? [])
        ]}
        pagination={false}
      />
    );
  }

  const controlled = pagination?.current != null;
  const effectivePageSize = pagination?.pageSize ?? pageSize;
  const total = pagination?.total ?? dataSource?.length ?? 0;
  const maxPage = Math.max(1, Math.ceil(total / effectivePageSize));
  const effectivePage = Math.min(controlled ? pagination!.current! : page, maxPage);
  const offset = (effectivePage - 1) * effectivePageSize;

  return (
    <Table<T>
      {...rest}
      dataSource={dataSource}
      columns={[
        { title: '序号', width: 48, align: 'center', render: (_v, _r, index) => offset + index + 1 },
        ...(columns ?? [])
      ]}
      pagination={{
        ...(pagination ?? {}),
        current: effectivePage,
        pageSize: effectivePageSize,
        onChange: (nextPage, nextSize) => {
          if (!controlled) {
            setPage(nextSize !== effectivePageSize ? 1 : nextPage);
            setPageSize(nextSize);
          }
          pagination?.onChange?.(nextPage, nextSize);
        }
      }}
    />
  );
}
