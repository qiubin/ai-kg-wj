import { Space, Tag, Tooltip, Typography } from 'antd';
import { STATUS_META, reviewSource } from './shared';

interface ReviewNoteProps {
  status: string;
  reviewedBy?: string | null;
  blockingReasons?: string[];
  /** 圆角胶囊样式（图谱页内嵌表沿用） */
  pill?: boolean;
}

/** 状态 + 谁通过的 + 没有自动通过的原因。
 *
 * 同步前系统会自动确认过得了质量闸的条目；被拦下的留在待审，原因要让人一眼看到要处理什么。
 */
export function ReviewNote({ status, reviewedBy, blockingReasons = [], pill }: ReviewNoteProps) {
  const source = reviewSource(reviewedBy);
  const tagStyle = pill ? { margin: 0, borderRadius: 99 } : { margin: 0 };
  return (
    <Space orientation="vertical" size={2}>
      <Space size={4} wrap>
        <Tag color={STATUS_META[status]?.color || 'default'} bordered={pill} style={tagStyle}>
          {STATUS_META[status]?.label || status}
        </Tag>
        {source && (
          <Tag color={source.color} bordered={false} style={tagStyle}>
            {source.label}
          </Tag>
        )}
      </Space>
      {blockingReasons.map((reason) => (
        <Tooltip key={reason} title="同步时不会自动通过，也不会推送到业务库；人工通过后才会推送">
          <Typography.Text type="warning" style={{ fontSize: 12 }}>
            待人工确认：{reason}
          </Typography.Text>
        </Tooltip>
      ))}
    </Space>
  );
}
