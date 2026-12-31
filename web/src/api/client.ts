import createClient from 'openapi-fetch';
import type { paths } from './schema';
import type { Chat, ChatBody, ChatTurn, LockOut, LockTarget, LocksOut, Me, PlayerNumbers, PlayersOut, PushKey, Recalculated, RecalculateBody, ReportKind, ReportsOut, SubscriptionBody, Take, TakeBody, TakesOut } from './types';

export type ApiErrorKind = 'unauthorized' | 'forbidden' | 'network' | 'server';

export interface ApiError {
  kind: ApiErrorKind;
  message: string;
  /** The server's answer, when it gave one that wasn't a success. */
  status?: number;
}

export type ApiResult<T> = { ok: true; data: T } | { ok: false; error: ApiError };

export interface Api {
  me(): Promise<ApiResult<Me>>;
  reports(kind: ReportKind): Promise<ApiResult<ReportsOut>>;
  /** The user's locks from the last two weeks: how a lock-or-pass card shows it was answered. */
  locks(): Promise<ApiResult<LocksOut>>;
  /** "I locked this": saves it (idempotent). Not tapping is the pass, so there is nothing else to send. */
  lock(target: LockTarget): Promise<ApiResult<LockOut>>;
  /** Undo a tap; there is no body to read in the answer. */
  unlock(target: LockTarget): Promise<ApiResult<null>>;
  /** The report's matchup worked out again, with the locks saved since and without some games. */
  recalculate(changes: RecalculateBody): Promise<ApiResult<Recalculated>>;
  /** All the user's takes, newest first, the replaced ones included. */
  takes(): Promise<ApiResult<TakesOut>>;
  /** Saves a take under an id the app made, so a retry of the same take saves it once. */
  saveTake(id: string, take: TakeBody): Promise<ApiResult<Take>>;
  /** Players whose name matches what was typed so far. */
  findPlayers(typed: string): Promise<ApiResult<PlayersOut>>;
  /** A player's averages so far, and what the app expects from here on. With a points league, his
   *  fantasy points in it too. */
  playerNumbers(id: string, leagueId?: string): Promise<ApiResult<PlayerNumbers>>;
  /** The latest talk with Carter about a league, with any answer still on its way as far as it got. */
  chat(leagueId: string): Promise<ApiResult<Chat>>;
  /** Sends Carter a message and waits for the answer, which can take minutes. PAID. The app makes
   *  the id, so the same message sent again is answered, and paid for, once. */
  say(id: string, message: ChatBody): Promise<ApiResult<ChatTurn>>;
  /** The server's public push key, which the browser needs to make a subscription. */
  pushPublicKey(): Promise<ApiResult<PushKey>>;
  /** Saves this device's subscription (idempotent: the same address replaces itself). */
  saveSubscription(subscription: SubscriptionBody): Promise<ApiResult<{ endpoint: string }>>;
  /** Forgets one device's subscription; there is no body to read in the answer. */
  removeSubscription(endpoint: string): Promise<ApiResult<null>>;
}

export interface ApiOptions {
  baseUrl: string;
  /** The signed-in user's access token, or null when nobody is signed in. */
  getToken: () => Promise<string | null>;
  fetch?: typeof fetch;
}

function failure(kind: ApiErrorKind, message: string): { ok: false; error: ApiError } {
  return { ok: false, error: { kind, message } };
}

function failureFor(status: number): { ok: false; error: ApiError } {
  if (status === 401) return failure('unauthorized', 'Your sign-in expired.');
  if (status === 403) return failure('forbidden', 'This sign-in isn’t set up for this app.');
  // Trying again won't change a refusal (for push: a browser whose push service isn't on the list).
  if (status === 404) return failure('server', 'The server couldn’t find that (status 404).');
  if (status === 422) return failure('server', 'The server didn’t accept this request (status 422).');
  if (status === 429) return failure('server', 'That was a lot at once. Try again in a minute.');
  return failure('server', `The server had a problem (status ${status}). Try again in a minute.`);
}

/** A typed client for the API (types come from openapi.json). The token goes in the
 *  Authorization header, per request, and nothing signed-in is stored by the browser's HTTP cache. */
export function createApi({ baseUrl, getToken, fetch: fetchImpl }: ApiOptions): Api {
  const client = createClient<paths>({
    baseUrl,
    cache: 'no-store',
    // openapi-fetch calls fetch with a ready-made Request; wrap the caller's fetch the same way.
    ...(fetchImpl ? { fetch: (request: Request) => fetchImpl(request) } : {}),
  });

  /** `empty` is the result of an answer that has no body (204): without it, no data is a failure. */
  async function call<T>(
    run: (headers: Record<string, string>) => Promise<{ data?: T; response: Response }>,
    empty?: T,
  ): Promise<ApiResult<T>> {
    let token: string | null;
    try {
      token = await getToken();
    } catch {
      // The sign-in service couldn't be reached to refresh the token: not the same as signed out.
      return failure('network', 'Couldn’t reach the server. Check your connection and try again.');
    }
    if (!token) return failure('unauthorized', 'Your sign-in expired.');
    try {
      const { data, response } = await run({ Authorization: `Bearer ${token}` });
      if (response.ok && data !== undefined) return { ok: true, data };
      if (response.ok && empty !== undefined) return { ok: true, data: empty };
      const failed = failureFor(response.status);
      return { ...failed, error: { ...failed.error, status: response.status } };
    } catch {
      return failure('network', 'Couldn’t reach the server. Check your connection and try again.');
    }
  }

  return {
    me: () => call((headers) => client.GET('/v1/me', { headers })),
    reports: (kind) =>
      call((headers) => client.GET('/v1/reports/{kind}', { params: { path: { kind } }, headers })),
    locks: () => call((headers) => client.GET('/v1/locks', { headers })),
    lock: (target) => call((headers) => client.PUT('/v1/locks', { body: target, headers })),
    unlock: (target) =>
      call<null>((headers) => client.DELETE('/v1/locks', { body: target, headers }), null),
    recalculate: (changes) => call((headers) => client.POST('/v1/recalculate', { body: changes, headers })),
    takes: () => call((headers) => client.GET('/v1/takes', { headers })),
    saveTake: (id, take) =>
      call((headers) => client.PUT('/v1/takes/{take_id}', { params: { path: { take_id: id } }, body: take, headers })),
    findPlayers: (typed) => call((headers) => client.GET('/v1/players', { params: { query: { q: typed } }, headers })),
    playerNumbers: (id, leagueId) =>
      call((headers) => client.GET('/v1/players/{player_id}/numbers', { params: { path: { player_id: id }, query: { league_id: leagueId } }, headers })),
    chat: (leagueId) => call((headers) => client.GET('/v1/chat', { params: { query: { league_id: leagueId } }, headers })),
    say: (id, message) =>
      call((headers) => client.PUT('/v1/chat/{turn_id}', { params: { path: { turn_id: id } }, body: message, headers })),
    pushPublicKey: () => call((headers) => client.GET('/v1/push/public-key', { headers })),
    saveSubscription: (subscription) =>
      call((headers) => client.PUT('/v1/push/subscriptions', { body: subscription, headers })),
    removeSubscription: (endpoint) =>
      call<null>((headers) => client.DELETE('/v1/push/subscriptions', { body: { endpoint }, headers }), null),
  };
}
