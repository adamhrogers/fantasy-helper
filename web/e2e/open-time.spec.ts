// The app opens in under 2 seconds (Adam's target, ADR 0059): the built app, opened again the way a
// phone does it, on a slow connection and a slow processor. Chromium only, because only it can slow
// both down. What a real open took is in the app's league menu.
import { expect, test, type Page } from '@playwright/test';
import { answerPhotos, signIn } from './app';

const TARGET_MS = 2000;
/** How long the sleeping server keeps every request waiting: well past the target, so the league can
 *  only be on time by not waiting for it. */
const ASLEEP_MS = 5000;
const API = 'http://localhost:8010/**';

test.use({ serviceWorkers: 'allow' }); // the phone opens the app from its own copy of the files

/** Slow 4G and a processor 4 times slower than this one, as Lighthouse does for a phone. */
async function slowPhone(page: Page) {
  const browser = await page.context().newCDPSession(page);
  await browser.send('Network.enable');
  await browser.send('Network.emulateNetworkConditions', {
    offline: false,
    latency: 150,
    downloadThroughput: 1_600_000 / 8,
    uploadThroughput: 750_000 / 8,
  });
  await browser.send('Emulation.setCPUThrottlingRate', { rate: 4 });
}

/** The state an open starts from: signed in, the app's files and the last report on the phone. */
async function usedBefore(page: Page) {
  await answerPhotos(page);
  await signIn(page);
  await page.evaluate(() => navigator.serviceWorker.ready);
  await expect.poll(() => page.evaluate(() => localStorage.getItem('fh-last-open') !== null)).toBe(true);
  await slowPhone(page);
}

/** As after an hour away: the sign-in has to be renewed before the server is asked for anything. */
async function signInRanOut(page: Page) {
  await page.evaluate(() => {
    const key = Object.keys(localStorage).find((name) => name.endsWith('-auth-token'))!;
    localStorage.setItem(key, JSON.stringify({ ...JSON.parse(localStorage.getItem(key)!), expires_at: 1 }));
  });
}

/** Opens the app; milliseconds until a league's screen is there, seen from outside the app. */
async function open(page: Page, what: string): Promise<number> {
  await page.reload({ waitUntil: 'commit' });
  await page.locator('.lk-screen').waitFor();
  const shown = Math.round(await page.evaluate(() => performance.now()));
  console.log(`${what}: a league after ${shown} ms`);
  return shown;
}

/** Milliseconds until the screen showed the server's own answer. */
async function upToDate(page: Page): Promise<number> {
  await page.waitForFunction(() => performance.getEntriesByName('fh-current').length > 0);
  return page.evaluate(() => Math.round(performance.getEntriesByName('fh-current')[0]!.startTime));
}

test('opens in time, and is up to date in time, when the server is awake', async ({ page }) => {
  await usedBefore(page);
  await signInRanOut(page);
  expect(await open(page, 'server awake')).toBeLessThan(TARGET_MS);
  expect(await upToDate(page)).toBeLessThan(TARGET_MS);
  await page.locator('.lk-pick').click(); // the same times, as Adam can read them on the phone
  await expect(page.getByText(/Opened in \d\.\d s, up to date in \d\.\d s/)).toBeAttached();
});

test('opens in time when the server is asleep, and catches up once it wakes', async ({ page }) => {
  await usedBefore(page);
  await signInRanOut(page);
  const wakes = Date.now() + ASLEEP_MS;
  await page.route(API, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, wakes - Date.now())));
    await route.continue();
  });
  expect(await open(page, 'server asleep')).toBeLessThan(TARGET_MS);
  expect(await upToDate(page)).toBeGreaterThan(TARGET_MS); // or the server wasn't asleep at all
});

test('opens in time with no saved report, as after an update', async ({ page }) => {
  await usedBefore(page);
  await page.evaluate(() => localStorage.removeItem('fh-last-open'));
  expect(await open(page, 'nothing saved')).toBeLessThan(TARGET_MS);
});
