import { FileTextOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Input, List, Skeleton, Space, Tag, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { deletePromptConfig, getPromptConfigs, savePromptConfigs } from '../../api/prompts';

/** 全局提示词配置：GET /api/prompts 读取 key/描述/当前值，textarea 编辑后批量保存。
 *  configs 是页面保存过的全局覆盖值；defaults 是代码内置默认（用于「恢复默认」与未覆盖时的回显）。 */
export function PromptSettings() {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [entries, setEntries] = useState<{ key: string; description: string }[]>([]);
  // key -> 编辑中的值（初始化为已保存的覆盖值，否则为默认值）
  const [values, setValues] = useState<Record<string, string>>({});
  const [defaults, setDefaults] = useState<Record<string, string>>({});
  const [selectedKey, setSelectedKey] = useState<string>();

  const load = async () => {
    setLoading(true);
    try {
      const data = await getPromptConfigs();
      const nextValues: Record<string, string> = {};
      const nextEntries: { key: string; description: string }[] = [];
      // 以 defaults 为全集（含所有可用提示词 key），configs 覆盖其上
      const keys = [...new Set([...Object.keys(data.defaults || {}), ...Object.keys(data.configs || {})])];
      for (const key of keys) {
        nextValues[key] = data.configs?.[key]?.value ?? data.defaults?.[key] ?? '';
        nextEntries.push({ key, description: data.configs?.[key]?.description ?? '' });
      }
      nextEntries.sort((a, b) => a.key.localeCompare(b.key));
      setEntries(nextEntries);
      setValues(nextValues);
      setDefaults(data.defaults || {});
      setSelectedKey(nextEntries[0]?.key);
    } catch {
      message.error('提示词配置读取失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const selected = entries.find((e) => e.key === selectedKey);
  const currentValue = selectedKey ? values[selectedKey] ?? '' : '';
  const isOverridden = selectedKey
    ? currentValue !== (defaults[selectedKey] ?? '')
    : false;

  const save = async () => {
    // 只提交改过的 key：与默认相同的视为「未覆盖」，恢复默认值生效
    const changed: Record<string, string> = {};
    for (const [key, value] of Object.entries(values)) {
      if (value !== (defaults[key] ?? '')) changed[key] = value;
    }
    setSaving(true);
    try {
      await savePromptConfigs(changed);
      message.success(`已保存 ${Object.keys(changed).length} 项提示词配置`);
      await load();
    } catch {
      message.error('提示词配置保存失败');
    } finally {
      setSaving(false);
    }
  };

  // 恢复默认：删除当前选中 key 的 DB 覆盖行后重载，避免刷新后旧覆盖值回弹
  const resetToDefault = async () => {
    if (!selectedKey) return;
    setSaving(true);
    try {
      await deletePromptConfig(selectedKey);
      message.success(`已恢复 ${selectedKey} 为默认值`);
      await load();
    } catch {
      message.error('恢复默认值失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card size="small">
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        全局提示词配置。图谱模板上可再按模板覆盖（模板级覆盖优先于全局值）；与默认值相同即视为未覆盖，保存后仅提交修改过的项。
      </Typography.Paragraph>
      {loading ? (
        <Skeleton active paragraph={{ rows: 6 }} />
      ) : (
        <Space align="start" style={{ display: 'flex' }}>
          <List
            size="small"
            style={{ width: 280, borderInlineEnd: '1px solid #f0f0f0', maxHeight: 520, overflowY: 'auto' }}
            dataSource={entries}
            renderItem={(item) => {
              const overridden = (values[item.key] ?? '') !== (defaults[item.key] ?? '');
              return (
                <List.Item
                  style={{ cursor: 'pointer', padding: '6px 12px', background: item.key === selectedKey ? '#e6f4ff' : undefined }}
                  onClick={() => setSelectedKey(item.key)}
                >
                  <Space size={4}>
                    <FileTextOutlined style={{ color: '#1677ff' }} />
                    <Typography.Text strong={item.key === selectedKey}>{item.key}</Typography.Text>
                    {overridden && <Tag color="orange" bordered={false}>已覆盖</Tag>}
                  </Space>
                </List.Item>
              );
            }}
          />
          <div style={{ flex: 1, minWidth: 320 }}>
            {selected ? (
              <>
                <Space direction="vertical" style={{ width: '100%' }} size={6}>
                  <Typography.Text strong>{selected.key}</Typography.Text>
                  {selected.description && (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{selected.description}</Typography.Text>
                  )}
                  {isOverridden && (
                    <Alert type="warning" showIcon message="当前为全局覆盖值；单个图谱模板若配置了自己的提示词，将优先使用模板级值。" />
                  )}
                </Space>
                <Input.TextArea
                  style={{ marginTop: 8 }}
                  rows={16}
                  value={currentValue}
                  onChange={(e) => selectedKey && setValues((prev) => ({ ...prev, [selectedKey]: e.target.value }))}
                />
                <Space style={{ marginTop: 8 }}>
                  <Button type="primary" loading={saving} onClick={save}>保存全部修改</Button>
                  <Button onClick={resetToDefault}>恢复默认值</Button>
                  <Button onClick={load}>放弃修改并刷新</Button>
                </Space>
              </>
            ) : (
              <Typography.Text type="secondary">请选择左侧提示词项</Typography.Text>
            )}
          </div>
        </Space>
      )}
    </Card>
  );
}
