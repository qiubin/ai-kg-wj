import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { ConfigProvider, theme } from 'antd';
import App from './App';
import 'antd/dist/reset.css';
import './styles.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <ConfigProvider
        theme={{
          token: {
            colorPrimary: '#0E7490', // Medical Teal / Deep Cyan
            borderRadius: 8, 
            colorBgContainer: '#ffffff',
            colorBgLayout: '#F8FAFC', 
            fontFamily: '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
            colorText: '#0F172A', 
            colorTextSecondary: '#64748B', 
            colorBorder: '#E2E8F0',
          },
          components: {
            Card: {
              boxShadowTertiary: '0 1px 3px 0 rgba(0, 0, 0, 0.1), 0 1px 2px -1px rgba(0, 0, 0, 0.1)',
              borderRadiusLG: 12,
            },
            Button: {
              borderRadius: 20, // More rounded (pill shape)
              controlHeight: 36, // Bigger buttons
            },
            Layout: {
              siderBg: '#ffffff',
              headerBg: '#ffffff',
            }
          },
        }}
      >
        <App />
      </ConfigProvider>
    </BrowserRouter>
  </React.StrictMode>
);
