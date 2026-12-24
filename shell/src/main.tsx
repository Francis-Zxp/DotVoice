import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { inTauri, shell } from './lib/bridge';
import { installRest } from './lib/rest';
import './styles.css';

if (inTauri) installRest(() => { shell.viewDrawn().catch(() => {}); });

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
