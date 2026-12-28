import { AuthApiError, AuthRetryableFetchError } from '@supabase/supabase-js';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { failureFor, sessionKey, supabaseAuth } from './supabase';

describe('failureFor', () => {
  it('knows a wrong password', () => {
    expect(failureFor(new AuthApiError('Invalid login credentials', 400, 'invalid_credentials'))).toBe('bad_credentials');
  });

  it('knows an email with no user, when a code is requested and sign-ups are off', () => {
    expect(failureFor(new AuthApiError('Signups not allowed for otp', 422, 'otp_disabled'))).toBe('not_a_user');
  });

  it('knows a wrong or expired code', () => {
    expect(failureFor(new AuthApiError('Token has expired or is invalid', 403, 'otp_expired'))).toBe('bad_code');
  });

  it('knows a rate limit', () => {
    expect(failureFor(new AuthApiError('rate limit', 429, 'over_email_send_rate_limit'))).toBe('rate_limited');
  });

  it('knows when the service could not be reached', () => {
    expect(failureFor(new AuthRetryableFetchError('Failed to fetch', 0))).toBe('network');
  });

  it('has an answer for anything else', () => {
    expect(failureFor(new AuthApiError('something new', 500, 'unexpected_failure'))).toBe('other');
  });
});

describe('the sign-in kept on this phone', () => {
  const URL_ = 'https://demo.supabase.test';
  const RAN_OUT = {
    access_token: 'old',
    refresh_token: 'refresh',
    token_type: 'bearer',
    expires_in: 3600,
    expires_at: 1,
    user: { id: 'u', aud: 'authenticated', email: 'me@example.test' },
  };
  beforeEach(() => window.localStorage.setItem(sessionKey(URL_), JSON.stringify(RAN_OUT)));
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.localStorage.clear();
  });
  const firstStatus = (auth: ReturnType<typeof supabaseAuth>) => new Promise<boolean>((resolve) => auth.watch(resolve));

  it('is where Supabase itself looks for it, so nobody is signed out by the app naming the place', () => {
    expect(sessionKey('https://abcd.supabase.co')).toBe('sb-abcd-auth-token');
  });

  it('is known before anything has been checked, and gone when there is none', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => undefined))); // no answer yet
    expect(supabaseAuth(URL_, 'key').remembersSignIn()).toBe(true);
    window.localStorage.clear();
    expect(supabaseAuth(URL_, 'key').remembersSignIn()).toBe(false);
  });

  it('is kept when Supabase can’t be reached to renew it: offline is not signed out', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Load failed'))));
    vi.useFakeTimers();
    try {
      const auth = supabaseAuth(URL_, 'key');
      const status = firstStatus(auth);
      await vi.advanceTimersByTimeAsync(60_000); // Supabase tries for about half a minute first
      expect(await status).toBe(true);
      expect(auth.remembersSignIn()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('is over, and forgotten, when Supabase refuses to renew it', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const refused = { code: 'refresh_token_not_found', message: 'Invalid Refresh Token' };
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(refused), { status: 400 })));
    const auth = supabaseAuth(URL_, 'key');
    expect(await firstStatus(auth)).toBe(false);
    expect(auth.remembersSignIn()).toBe(false);
  });
});
