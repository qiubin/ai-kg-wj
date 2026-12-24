import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import App from './App';
import { appTheme } from './theme';
import 'antd/dist/reset.css';
import './styles.css';
import './workspace.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <ConfigProvider locale={zhCN} theme={appTheme} button={{ autoInsertSpace: false }}>
        <App />
      </ConfigProvider>
    </BrowserRouter>
  </React.StrictMode>
);
