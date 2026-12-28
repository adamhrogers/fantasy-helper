import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { createApi } from './api/client';
import { supabaseAuth } from './auth/supabase';
import { ConfigProblem } from './components/Notices';
import { ErrorBoundary } from './components/ErrorBoundary';
import { readConfig } from './config';
import { startServiceWorker } from './pwa';
import './styles.css';

const root = createRoot(document.getElementById('root')!);
const result = readConfig(import.meta.env);

if (result.ok) {
  const { config } = result;
  // First of all, wake the server (it sleeps when nobody uses it) and open the connection the real
  // requests will use, while the phone is still checking the sign-in. The answer doesn't matter.
  void fetch(`${config.apiUrl}/livez`, { cache: 'no-store' }).catch(() => undefined);
  const auth = supabaseAuth(config.supabaseUrl, config.supabasePublishableKey);
  const api = createApi({ baseUrl: config.apiUrl, getToken: () => auth.accessToken() });
  root.render(
    <StrictMode>
      <ErrorBoundary>
        <App auth={auth} api={api} codeSignIn={config.codeSignIn} />
      </ErrorBoundary>
    </StrictMode>,
  );
  startServiceWorker();
} else {
  root.render(<ConfigProblem problems={result.problems} />);
}
