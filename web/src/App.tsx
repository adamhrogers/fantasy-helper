import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Api } from './api/client';
import type { AuthClient } from './auth/types';
import { LoadProblem, NotSetUp } from './components/Notices';
import { SignIn } from './components/SignIn';
import { forget } from './lib/saved';
import { useTheme, type Theme } from './look/device';
import { Home } from './look/Home';
import { useNotificationOpens } from './useNotificationOpens';
import { useAuthStatus } from './useAuthStatus';
import { useDashboard } from './useDashboard';
import { useNow } from './useNow';
import type { PushSetup } from './usePush';

export interface AppProps {
  auth: AuthClient;
  api: Api;
  codeSignIn: boolean;
  /** For tests: the browser's push support and the phone, in place of the real ones. */
  push?: PushSetup;
}

export function App({ auth, api, codeSignIn, push }: AppProps) {
  const checked = useAuthStatus(auth);
  // Signing out can wait on a slow connection. The screen and the saved report don't wait for it.
  const [leaving, setLeaving] = useState(false);
  if (leaving && checked === 'signed-out') setLeaving(false);
  const status = leaving ? 'signed-out' : checked;
  const [theme, flipTheme] = useTheme();
  const [notice, setNotice] = useState<string | null>(null);

  const expired = useCallback(() => {
    setNotice('Your sign-in expired. Please sign in again.');
    setLeaving(true);
    void auth.signOut();
  }, [auth]);
  const signOut = useCallback(() => {
    setNotice(null);
    setLeaving(true);
    void auth.signOut();
  }, [auth]);

  // Nobody signed in here any more: their report doesn't stay on the phone.
  useEffect(() => {
    if (status === 'signed-out') forget();
  }, [status]);

  // Checking the sign-in can take a trip to the server. Someone this phone still holds a sign-in for
  // sees their last report meanwhile; if the sign-in turns out to be over, they're signed out.
  if (status === 'loading' && !auth.remembersSignIn()) return <p className="splash">Loading…</p>;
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

  const notOurs = me.error?.kind === 'forbidden';
  useEffect(() => {
    if (notOurs) forget();
  }, [notOurs]);

  const signInLost = [me, daily].some((resource) => resource.error?.kind === 'unauthorized');
  useEffect(() => {
    if (signInLost) onExpired();
  }, [signInLost, onExpired]);

  if (signInLost) return <p className="splash">Signing you out…</p>;
  if (notOurs) return <NotSetUp onSignOut={onSignOut} />;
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
      current={dashboard.current}
      onRefresh={refresh}
      onSignOut={onSignOut}
      push={push}
    />
  );
}
