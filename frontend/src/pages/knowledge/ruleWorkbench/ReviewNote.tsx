import { ExclamationCircleOutlined } from '@ant-design/icons';
import { Tag, Tooltip } from 'antd';
import { STATUS_META, reviewSource } from './shared';

interface ReviewNoteProps {
  status: string;
  reviewedBy?: string | null;
  blockingReasons?: string[];
  blocked?: boolean;
  /** 圆角胶囊样式（图谱页内嵌表沿用） */
  pill?: boolean;
}

/** 紧凑的状态展示：把拦截原因收进悬浮提示与小徽标，防止占宽挤占条件列。 */
export function ReviewNote({ status, reviewedBy, blockingReasons = [], blocked, pill }: ReviewNoteProps) {
  const source = reviewSource(reviewedBy);
  const tagStyle = pill
    ? { margin: 0, borderRadius: 99, whiteSpace: 'normal' as const, height: 'auto' }
    : { margin: 0, whiteSpace: 'normal' as const, height: 'auto' };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 4 }}>
      <Tag color={STATUS_META[status]?.color || 'default'} bordered={pill} style={tagStyle}>
        {STATUS_META[status]?.label || status}
      </Tag>
      {source && (
        <Tag color={source.color} bordered={false} style={{ ...tagStyle, fontSize: 11 }}>
          {source.label}
        </Tag>
      )}
      {blockingReasons.length > 0 && (
        <Tooltip
          title={
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <div style={{ fontWeight: 600 }}>{blocked ? '需修正后才能通过或同步' : '同步前需人工确认'}</div>
              {blockingReasons.map((r) => (
                <div key={r}>• {r}</div>
              ))}
            </div>
          }
        >
          <Tag
            color={blocked ? 'error' : 'warning'}
            icon={<ExclamationCircleOutlined />}
            style={{ ...tagStyle, fontSize: 11, cursor: 'help' }}
          >
            {blocked ? '已拦截' : '待确认'} ({blockingReasons.length})
          </Tag>
        </Tooltip>
      )}
    </div>
  );
}
