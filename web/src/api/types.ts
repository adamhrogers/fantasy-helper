// Names for the pieces of the API's schema the app uses. The schema itself (schema.d.ts) is
// generated from openapi.json by `npm run gen:api`; never edit it by hand.
import type { components } from './schema';

export type Me = components['schemas']['Me'];
export type League = components['schemas']['LeagueOut'];
export type ReportsOut = components['schemas']['ReportsOut'];
export type ReportDocument = components['schemas']['ReportDocument'];
export type Card = components['schemas']['Card'];
export type GameDay = components['schemas']['GameDay'];
export type ReportKind = 'daily' | 'weekly';
export type PushKey = components['schemas']['PushKey'];
/** What the API takes to save a device: only the address and the two keys, nothing else. */
export type SubscriptionBody = components['schemas']['SubscriptionIn'];
/** One player's game in one league: what the app sends to say it was locked, or to undo that. */
export type LockTarget = components['schemas']['LockIn'];
export type LockOut = components['schemas']['LockOut'];
export type LocksOut = components['schemas']['LocksOut'];
/** What the user thinks about a player, dated and never edited (ADR 0013). */
export type Take = components['schemas']['TakeOut'];
export type TakeBody = components['schemas']['TakeIn'];
export type TakesOut = components['schemas']['TakesOut'];
/** A game the user says a player won't play, and the matchup worked out again without it (ADR 0064). */
export type MissedGame = components['schemas']['MissedGame'];
export type RecalculateBody = components['schemas']['RecalculateIn'];
export type Recalculated = components['schemas']['RecalculateOut'];
export type PlayerAhead = components['schemas']['PlayerAhead'];
export type FoundPlayer = components['schemas']['PlayerOut'];
export type PlayersOut = components['schemas']['PlayersOut'];
/** His averages so far, and what the app expects from here on. */
export type PlayerNumbers = components['schemas']['PlayerNumbersOut'];
export type PerGame = components['schemas']['PerGameOut'];
/** A weekly overview's chart: both teams' running points, banked then projected. */
export type RunningTotals = components['schemas']['RunningTotals'];
/** What a league's main screen draws (ADR 0054): the same facts as the cards, as numbers. */
export type LeagueScreen = components['schemas']['LeagueScreen'];
/** The numbers were worked out again after the morning, because of these changes (ADR 0074). */
export type LiveUpdate = components['schemas']['LiveUpdate'];
export type LiveChange = components['schemas']['LiveChange'];
/** A player who may miss games, and what his playing changes (ADR 0065). */
export type Swing = components['schemas']['Swing'];
export type ScreenMove = components['schemas']['ScreenMove'];
export type SeasonMove = components['schemas']['SeasonMove'];
export type SeasonView = components['schemas']['SeasonView'];
/** The latest talk with Carter about one league, and what the chat has cost (ADR 0073). */
export type Chat = components['schemas']['ChatOut'];
export type ChatTurn = components['schemas']['ChatTurnOut'];
export type ChatFirst = components['schemas']['ChatFirstOut'];
export type ChatReply = components['schemas']['ChatReplyOut'];
export type ChatCall = components['schemas']['ChatCallOut'];
export type ChatTake = components['schemas']['ChatTakeOut'];
export type ChatBody = components['schemas']['ChatIn'];
/** A sentence or two from Carter, and the facts it rests on. */
export type SaidPart = components['schemas']['SaidPart'];
/** Carter's own add of the day, beside the numbers' (ADR 0067). */
export type AgentPick = components['schemas']['AgentPick'];
export type PickedPlayer = components['schemas']['PickedPlayer'];
export type PickWhy = components['schemas']['PickWhy'];
export type GamesLeft = components['schemas']['GamesLeft'];
export type LastNight = components['schemas']['LastNight'];
export type PlayerNight = components['schemas']['PlayerNight'];
export type RosterPlayer = components['schemas']['RosterPlayer'];
export type LockStarter = components['schemas']['LockStarter'];
export type LockGame = components['schemas']['LockGame'];
export type LockAdvice = components['schemas']['LockAdvice'];
export type CategoryBar = components['schemas']['CategoryBar'];
export type CategoryBoard = components['schemas']['CategoryBoard'];
export type Mark = components['schemas']['Mark'];
