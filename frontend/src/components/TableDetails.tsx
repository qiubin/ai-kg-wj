import { EyeOutlined } from '@ant-design/icons';
import { Modal, type TableColumnType } from 'antd';
import { useState, type ReactNode } from 'react';

interface TableDetailOptions<Row> {
  label: string;
  title: (row: Row) => ReactNode;
  content: (row: Row) => ReactNode;
  available?: (row: Row) => boolean;
  width?: number;
}

function TableDetailButton({ label, title, content, width }: {
  label: string;
  title: ReactNode;
  content: () => ReactNode;
  width?: number;
}) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <button
        type="button"
        className="table-details-trigger"
        aria-haspopup="dialog"
        onClick={event => {
          event.stopPropagation();
          setOpen(true);
        }}
      >
        <EyeOutlined aria-hidden="true" />
        查看{label}
      </button>
      <Modal
        open={open}
        title={title}
        onCancel={() => setOpen(false)}
        footer={null}
        destroyOnHidden
        width={width ?? 640}
        styles={{ body: { maxHeight: '65vh', overflowY: 'auto', overflowWrap: 'anywhere' } }}
      >
        {content()}
      </Modal>
    </>
  );
}

export function tableDetailColumn<Row>(options: TableDetailOptions<Row>): TableColumnType<Row> {
  return {
    key: 'details',
    title: '详情',
    width: 104,
    align: 'center',
    render: (_, row) => !options.available || options.available(row) ? (
      <TableDetailButton
        label={options.label}
        title={options.title(row)}
        content={() => options.content(row)}
        width={options.width}
      />
    ) : null,
  };
}
