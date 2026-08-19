import { Card, Descriptions, Tag, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getConfig } from '../../api/config';

export function EnvSettings() {
  const [config, setConfig] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    setLoading(true);
    getConfig()
      .then(setConfig)
      .catch(() => message.error('系统配置读取失败'))
      .finally(() => setLoading(false));
  }, []);

  return (
    <div style={{ maxWidth: 900 }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 16 }}>
        系统基础运行参数概览。大模型与外部 Oracle 业务库支持在上方 Tab 标签页直接在线热修改；文档解析器与存储路径等基础参数由服务端启动环境变量（<Typography.Text code>.env</Typography.Text>）控制。
      </Typography.Paragraph>

      <Card title="运行环境与基础参数" size="small" loading={loading}>
        <Descriptions bordered column={{ xxl: 2, xl: 2, lg: 2, md: 1, sm: 1, xs: 1 }} size="small">
          <Descriptions.Item label="系统应用名称">
            <Typography.Text strong>{config.app_name || '专科知识生产'}</Typography.Text>
          </Descriptions.Item>
          <Descriptions.Item label="文档解析引擎">
            {config.parser_api_configured ? (
              <Tag color="success">云端解析 API (在线)</Tag>
            ) : (
              <Tag color="blue">本地解析引擎 (Docling + PyMuPDF)</Tag>
            )}
          </Descriptions.Item>
          <Descriptions.Item label="文档切片大小 (Chunk Size)">
            <Typography.Text code>{config.chunk_size ?? 900} 字符</Typography.Text>
          </Descriptions.Item>
          <Descriptions.Item label="切片重叠区间 (Overlap)">
            <Typography.Text code>{config.chunk_overlap ?? 120} 字符</Typography.Text>
          </Descriptions.Item>
          <Descriptions.Item label="默认检索召回数 (Top-K)">
            <Typography.Text code>{config.default_top_k ?? 5}</Typography.Text>
          </Descriptions.Item>
          <Descriptions.Item label="文件服务外链 (FILE_BASE_URL)">
            <Typography.Text>{config.file_base_url || '未配置（回退为本地存储路径）'}</Typography.Text>
          </Descriptions.Item>
          <Descriptions.Item label="数据存储目录 (DATA_DIR)" span={2}>
            <Typography.Text code>{config.data_dir || './data'}</Typography.Text>
          </Descriptions.Item>
        </Descriptions>
      </Card>
    </div>
  );
}

