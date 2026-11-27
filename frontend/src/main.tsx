import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import { applyAppearanceSettings, loadCachedAppearance } from './lib/theme';
import './styles.css';

applyAppearanceSettings(loadCachedAppearance());

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
