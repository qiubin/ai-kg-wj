import { RobotOutlined } from '@ant-design/icons';
import { Alert, Card, Space, Switch, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import {
  getUiConfigs,
  saveUiConfigs,
  UI_CONFIG_CHANGED_EVENT,
} from '../../api/sysConfig';

/**
 * 界面偏好：AI 助手悬浮球的总开关。
 * 状态持久化到后端 sys_configs；关闭后悬浮球完全隐藏，这里可随时重新打开。
 */
export function AssistantSettings() {
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getUiConfigs()
      .then((cfg) => setEnabled(Boolean(cfg.ai_assistant_enabled)))
      .catch(() => message.error('界面偏好读取失败'))
      .finally(() => setLoading(false));
  }, []);

  const change = async (next: boolean) => {
    setSaving(true);
    try {
      await saveUiConfigs(next);
      setEnabled(next);
      window.dispatchEvent(
        new CustomEvent(UI_CONFIG_CHANGED_EVENT, { detail: { ai_assistant_enabled: next } }),
      );
      message.success(next ? 'AI 助手悬浮球已开启' : 'AI 助手悬浮球已关闭');
    } catch {
      message.error('保存失败，请重试');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card loading={loading}>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <div>
          <Typography.Title level={5} style={{ marginBottom: 4 }}>
            <RobotOutlined /> AI 助手悬浮球
          </Typography.Title>
          <Typography.Text type="secondary">
            开启后全页面右下角显示 AI 助手入口；可拖动悬浮球与对话面板，位置自动记忆。
          </Typography.Text>
        </div>
        <Space>
          <Switch
            checked={enabled}
            loading={saving}
            onChange={change}
            checkedChildren="开"
            unCheckedChildren="关"
          />
          <Typography.Text>{enabled ? '已开启' : '已关闭'}</Typography.Text>
        </Space>
        {!enabled && (
          <Alert
            type="info"
            showIcon
            message="当前为关闭状态，页面上不会出现 AI 助手悬浮球。在此开启即可重新显示。"
          />
        )}
      </Space>
    </Card>
  );
}
