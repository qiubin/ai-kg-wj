import { Alert, Button, Card, Form, Input, Space, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getDatabaseConfig, saveDatabaseConfig, testDatabaseConnection } from '../../api/sysConfig';
import { DictManager } from './DictManager';

// 默认值对应 HIS_CDSS Oracle 数据库（默认账号 system/oracle）
const DEFAULT_CONFIG: Record<string, string> = {
  oracle_host: '192.168.5.200',
  oracle_port: '1521',
  oracle_service: 'hiscdss',
  oracle_user: 'system',
  oracle_password: 'oracle',
};

const FIELDS: { key: string; label: string; placeholder: string; isPassword?: boolean }[] = [
  { key: 'oracle_host', label: '主机 (HOST)', placeholder: '例如: 192.168.5.200' },
  { key: 'oracle_port', label: '端口 (PORT)', placeholder: '例如: 1521' },
  { key: 'oracle_service', label: '服务名 (SERVICE_NAME)', placeholder: '例如: hiscdss' },
  { key: 'oracle_user', label: '用户名', placeholder: '例如: system' },
  { key: 'oracle_password', label: '密码', placeholder: '例如: oracle', isPassword: true },
];

export function DatabaseConfig({ showTitle = false }: { showTitle?: boolean }) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);

  useEffect(() => {
    getDatabaseConfig()
      .then((data) => {
        const merged: Record<string, string> = { ...DEFAULT_CONFIG };
        const stored = data.configs as unknown as Record<string, string>;
        for (const key of Object.keys(DEFAULT_CONFIG)) {
          if (stored[key]) {
            merged[key] = stored[key];
          }
        }
        form.setFieldsValue(merged);
      })
      .catch(() => message.error('数据库配置读取失败'));
  }, []);

  const getValues = () => {
    const raw = form.getFieldsValue();
    const configs: Record<string, string> = {};
    for (const f of FIELDS) {
      configs[f.key] = String(raw[f.key] ?? '').trim();
    }
    return configs;
  };

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      await form.validateFields();
      const res = await testDatabaseConnection(getValues());
      setTestResult(res);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '测试请求失败');
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      await form.validateFields();
      await saveDatabaseConfig(getValues());
      message.success('数据库配置保存成功');
    } catch {
      message.error('保存失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ maxWidth: 900 }}>
      {showTitle && <Typography.Title level={3}>数据库配置</Typography.Title>}
      <Card style={{ marginTop: showTitle ? 16 : 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
          <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
            配置外部 Oracle 数据库连接（如 HIS_CDSS）。配置保存在系统表 sys_configs 中，
            不读取环境变量，保存后即时生效。
          </Typography.Paragraph>
          <Space>
            <Button loading={testing} onClick={handleTest}>测试连接</Button>
            <Button type="primary" loading={saving} onClick={handleSave}>保存配置</Button>
          </Space>
        </div>

        {testResult && (
          <Alert
            style={{ marginBottom: 16 }}
            type={testResult.success ? 'success' : 'error'}
            showIcon
            message={testResult.message}
          />
        )}

        <Form form={form} layout="vertical">
          {FIELDS.map((field) => (
            <Form.Item key={field.key} name={field.key} label={field.label} style={{ maxWidth: 480 }}>
              {field.isPassword ? (
                <Input.Password placeholder={field.placeholder} autoComplete="new-password" />
              ) : (
                <Input placeholder={field.placeholder} />
              )}
            </Form.Item>
          ))}
        </Form>
      </Card>
      <DictManager />
    </div>
  );
}
