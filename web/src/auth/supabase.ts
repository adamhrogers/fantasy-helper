import { createClient, isAuthRetryableFetchError, type AuthError } from '@supabase/supabase-js';
import { forgetItem, remembered } from '../look/device';
import type { AuthClient, AuthFailure, AuthResult } from './types';

/** Turns Supabase's error into one of the few reasons the screen has words for. */
export function failureFor(error: AuthError): AuthFailure {
  if (isAuthRetryableFetchError(error) || error.status === 0) return 'network';
  const code = 'code' in error && typeof error.code === 'string' ? error.code : '';
  const message = error.message.toLowerCase();
  if (error.status === 429 || code.startsWith('over_')) return 'rate_limited';
  if (code === 'invalid_credentials' || message.includes('invalid login credentials')) {
    return 'bad_credentials';
  }
  // A code requested for an email with no user: sign-ups are off, so Supabase refuses.
  if (code === 'otp_disabled' || code === 'signup_disabled' || code === 'user_not_found') return 'not_a_user';
  if (message.includes('signups not allowed')) return 'not_a_user';
  if (code === 'otp_expired' || message.includes('expired or is invalid')) return 'bad_code';
  return 'other';
}

/** Where Supabase keeps the session on this phone: its own default, named here so the app can look.
 *  Changing it would sign everyone out. */
export function sessionKey(url: string): string {
  return `sb-${new URL(url).hostname.split('.')[0]}-auth-token`;
}

export function supabaseAuth(url: string, publishableKey: string): AuthClient {
  const storageKey = sessionKey(url);
  const remembersSignIn = () => remembered(storageKey) !== null;
  const client = createClient(url, publishableKey, {
    auth: {
      storageKey,
      persistSession: true,
      autoRefreshToken: true,
      // Nothing signs in through a link: a tapped link would open Safari, not the installed app.
      detectSessionInUrl: false,
    },
  });

  const result = (error: AuthError | null): AuthResult =>
    error ? { ok: false, reason: failureFor(error) } : { ok: true };

  return {
    watch(onChange) {
      // Never call back into Supabase from this callback (it can deadlock): only report.
      const { data } = client.auth.onAuthStateChange((event, session) => {
        // The first event has no session when the token ran out and the service couldn't be reached.
        // Supabase keeps the sign-in then (it deletes one that is really over), so the person is
        // offline, not signed out.
        onChange(session !== null || (event === 'INITIAL_SESSION' && remembersSignIn()));
      });
      return () => data.subscription.unsubscribe();
    },
    remembersSignIn,
    async accessToken() {
      const { data, error } = await client.auth.getSession();
      // A token that ran out and couldn't be refreshed because the service was unreachable is not
      // a dead sign-in: reject, so the caller says "couldn't reach the server" and keeps the
      // session (a null here would sign the person out for being offline).
      if (error && (isAuthRetryableFetchError(error) || error.status === 0)) throw error;
      return data.session?.access_token ?? null;
    },
    async signInWithPassword(email, password) {
      const { error } = await client.auth.signInWithPassword({ email, password });
      return result(error);
    },
    async sendCode(email) {
      const { error } = await client.auth.signInWithOtp({ email, options: { shouldCreateUser: false } });
      return result(error);
    },
    async verifyCode(email, code) {
      const { error } = await client.auth.verifyOtp({ email, token: code, type: 'email' });
      return result(error);
    },
    async signOut() {
      // This device only (and no network needed, so it works offline): Supabase's default ends the
      // person's sessions on every device.
      const done = client.auth.signOut({ scope: 'local' });
      // It first waits for a token refresh that is under way, for up to half a minute on a bad
      // connection. Closing the app meanwhile must not leave the person signed in.
      const slow = setTimeout(() => forgetItem(storageKey), 1000);
      await done.finally(() => clearTimeout(slow));
    },
  };
}
