import { DatabaseOutlined, InfoCircleOutlined, RobotOutlined, SettingOutlined } from '@ant-design/icons';
import { Tabs, Typography } from 'antd';
import { useSearchParams } from 'react-router-dom';
import { AssistantSettings } from './AssistantSettings';
import { DatabaseConfig } from './DatabaseConfig';
import { EnvSettings } from './EnvSettings';
import { ModelSettings } from './ModelSettings';

export function SystemSettings() {
  const [searchParams, setSearchParams] = useSearchParams();
  const currentTab = searchParams.get('tab') || 'model';

  const handleTabChange = (key: string) => {
    setSearchParams({ tab: key }, { replace: true });
  };

  const tabItems = [
    {
      key: 'model',
      label: (
        <span>
          <SettingOutlined />
          模型配置
        </span>
      ),
      children: <ModelSettings />,
    },
    {
      key: 'database',
      label: (
        <span>
          <DatabaseOutlined />
          数据库配置
        </span>
      ),
      children: <DatabaseConfig />,
    },
    {
      key: 'env',
      label: (
        <span>
          <InfoCircleOutlined />
          系统与运行环境
        </span>
      ),
      children: <EnvSettings />,
    },
    {
      key: 'assistant',
      label: (
        <span>
          <RobotOutlined />
          AI 助手
        </span>
      ),
      children: <AssistantSettings />,
    },
  ];

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <Typography.Title level={3} style={{ marginBottom: 16 }}>系统配置</Typography.Title>
      <Tabs
        activeKey={['model', 'database', 'env', 'assistant'].includes(currentTab) ? currentTab : 'model'}
        onChange={handleTabChange}
        items={tabItems}
        style={{ flex: 1 }}
      />
    </div>
  );
}
