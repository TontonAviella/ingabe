import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import { init } from '@mundi/ee';
import App from './App';
import { initAnalytics, trackError } from './lib/analytics';
import { reportBrowserError, watchBrowserErrors } from './lib/browserErrors';
import { watchMissingFiles } from './lib/lazyPage';

// Errors in this browser go to the Ingabe Health page (see browserErrors.ts).
watchBrowserErrors();
watchMissingFiles();

try {
  initAnalytics();
} catch (e: unknown) {
  console.error('[Analytics] init failed', e);
}

init()
  .then(() => {
    createRoot(document.getElementById('root')!).render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
  })
  .catch((e: unknown) => {
    // eslint-disable-next-line no-console
    console.error('[EE] init failed', e);
    trackError('app_init_failed', e);
    reportBrowserError('app_init_failed', e);
    const rootEl = document.getElementById('root')!;
    createRoot(rootEl).render(
      <StrictMode>
        <div style={{ padding: 24 }}>
          <h1>Initialization error</h1>
          <p>Authentication/EE initialization failed. Please refresh the page. If the issue persists, contact support.</p>
        </div>
      </StrictMode>,
    );
  });
