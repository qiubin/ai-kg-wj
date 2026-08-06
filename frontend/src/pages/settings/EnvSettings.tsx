import { Card, Descriptions, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getConfig } from '../../api/config';

export function EnvSettings() {
  const [config, setConfig] = useState<Record<string, unknown>>({});

  useEffect(() => {
    getConfig().then(setConfig).catch(() => message.error('配置读取失败'));
  }, []);

  return (
    <div style={{ maxWidth: 900 }}>
      <Typography.Title level={3}>系统与环境变量</Typography.Title>
      <Card style={{ marginTop: 16 }}>
        <Typography.Paragraph>
          后端复制 <Typography.Text code>backend/.env.example</Typography.Text> 为 <Typography.Text code>backend/.env</Typography.Text>。
          配置 <Typography.Text code>PARSER_API_URL</Typography.Text> 后会调用云端解析 API；不配置时使用本地 fallback，方便先跑通闭环。
        </Typography.Paragraph>
        <Typography.Paragraph>
          <Typography.Text code>LLM_API_URL</Typography.Text> 与 <Typography.Text code>EMBEDDING_API_URL</Typography.Text> 都是可选的；不配置时系统会使用本地抽取式回答和确定性 hash embedding。
        </Typography.Paragraph>

        <Card title="当前生效配置概览" style={{ marginTop: 16 }} size="small">
          <Descriptions bordered column={1} size="small">
            {Object.entries(config).map(([key, value]) => (
              <Descriptions.Item key={key} label={key}>{String(value)}</Descriptions.Item>
            ))}
          </Descriptions>
        </Card>
      </Card>
    </div>
  );
}
