import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Api } from './api/client';
import type { AuthClient } from './auth/types';
import { LoadProblem, NotSetUp } from './components/Notices';
import type { NotificationsProps } from './components/Notifications';
import { SignIn } from './components/SignIn';
import { useTheme, type Theme } from './look/device';
import { Home } from './look/Home';
import { useNotificationOpens } from './useNotificationOpens';
import { useAuthStatus } from './useAuthStatus';
import { useDashboard } from './useDashboard';
import { useNow } from './useNow';

export interface AppProps {
  auth: AuthClient;
  api: Api;
  codeSignIn: boolean;
  /** For tests: the browser's push support and the phone, in place of the real ones. */
  push?: Pick<NotificationsProps, 'platform' | 'device'>;
}

export function App({ auth, api, codeSignIn, push }: AppProps) {
  const status = useAuthStatus(auth);
  const [theme, flipTheme] = useTheme();
  const [notice, setNotice] = useState<string | null>(null);

  const expired = useCallback(() => {
    setNotice('Your sign-in expired. Please sign in again.');
    void auth.signOut();
  }, [auth]);
  const signOut = useCallback(() => {
    setNotice(null);
    void auth.signOut();
  }, [auth]);

  if (status === 'loading') return <p className="splash">Loading…</p>;
  if (status === 'signed-out') return <SignIn auth={auth} codeSignIn={codeSignIn} notice={notice} />;
  return <SignedIn api={api} theme={theme} onFlipTheme={flipTheme} onExpired={expired} onSignOut={signOut} push={push} />;
}

interface SignedInProps {
  api: Api;
  theme: Theme;
  onFlipTheme: () => void;
  onExpired: () => void;
  onSignOut: () => void;
  push: AppProps['push'];
}

function SignedIn({ api, theme, onFlipTheme, onExpired, onSignOut, push }: SignedInProps) {
  const dashboard = useDashboard(api);
  const now = useNow();
  const { me, daily, refresh } = dashboard;
  const lockActions = useMemo(
    () => ({ locks: dashboard.locks, lock: dashboard.lock, unlock: dashboard.unlock }),
    [dashboard.locks, dashboard.lock, dashboard.unlock],
  );

  // Tapping a notification while the app is open: show the report it announced.
  useNotificationOpens(refresh);

  const signInLost = [me, daily].some((resource) => resource.error?.kind === 'unauthorized');
  useEffect(() => {
    if (signInLost) onExpired();
  }, [signInLost, onExpired]);

  if (signInLost) return <p className="splash">Signing you out…</p>;
  if (me.error?.kind === 'forbidden') return <NotSetUp onSignOut={onSignOut} />;
  if (me.data === null) {
    return me.error ? (
      <main className="screen">
        <h1>Fantasy Helper</h1>
        <LoadProblem error={me.error} onRetry={dashboard.refresh} />
      </main>
    ) : (
      <p className="splash">Loading…</p>
    );
  }

  return (
    <Home
      api={api}
      me={me.data}
      daily={daily}
      now={now}
      theme={theme}
      onFlipTheme={onFlipTheme}
      lockActions={lockActions}
      refreshing={dashboard.refreshing}
      onRefresh={refresh}
      onSignOut={onSignOut}
      push={push}
    />
  );
}
