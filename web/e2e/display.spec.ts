// Opens every league and every tab and looks at what is drawn: no empty photo circle, and a usual
// range for everyone who played (Adam's screenshot, 2026-12-28: Joel Embiid had no bar and Paolo
// Banchero's circle was empty).
import { expect, test, type Locator, type Page } from '@playwright/test';
import { answerPhotos, leagueNames, openLeague, sendPhoto, signIn } from './app';

test.describe.configure({ mode: 'parallel' });

/** The one made-up player ESPN has no number for (NO_PHOTO in demo.py). */
const NO_PHOTO = 'AD';

/** How much of a circle's middle isn't its background: read from a real screenshot, so a picture
 *  the page believes it drew but didn't counts as empty. */
async function drawn(page: Page, face: Locator): Promise<number> {
  // In the middle of the screen: at its edge the bar that holds More would cover the circle.
  await face.evaluate((element) => element.scrollIntoView({ block: 'center' }));
  const shot = await face.screenshot({ animations: 'disabled' });
  return page.evaluate(async (base64) => {
    const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
    const picture = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
    const canvas = document.createElement('canvas');
    const [w, h] = [picture.width, picture.height];
    [canvas.width, canvas.height] = [w, h];
    const context = canvas.getContext('2d');
    if (!context) throw new Error('no canvas');
    context.drawImage(picture, 0, 0);
    // Inside the circle, clear of its edge and of the badge on its corner.
    const { data } = context.getImageData(Math.round(w * 0.2), Math.round(h * 0.2), Math.round(w * 0.5), Math.round(h * 0.5));
    const counts = new Map<string, number>();
    for (let i = 0; i < data.length; i += 4) {
      const color = `${(data[i] ?? 0) >> 3},${(data[i + 1] ?? 0) >> 3},${(data[i + 2] ?? 0) >> 3}`;
      counts.set(color, (counts.get(color) ?? 0) + 1);
    }
    // A flat circle is one color. Initials or a face bring at least one more.
    return 1 - Math.max(...counts.values()) / (data.length / 4);
  }, shot.toString('base64'));
}

/** Every circle on the screen shows a photo or initials, and only NO_PHOTO is left with initials. */
async function checkFaces(page: Page, where: string, photos = true) {
  const faces = page.locator('.lk-over .photo-face, .lk:not(:has(.lk-over)) .photo-face');
  if (photos) await expect(page.locator('.photo-waiting'), `${where}: photos still waiting`).toHaveCount(0);
  const count = await faces.count();
  for (let i = 0; i < count; i += 1) {
    const face = faces.nth(i);
    if (!(await face.isVisible())) continue;
    const initials = (await face.textContent()) ?? '';
    if (photos) expect(initials === '' || initials === NO_PHOTO, `${where}: "${initials}" has no photo`).toBe(true);
    expect(await drawn(page, face), `${where}: circle ${i + 1} (${initials || 'photo'}) is empty`).toBeGreaterThan(0.03);
  }
  return count;
}

/** Every roster row with a score has a bar of some width, a dot on its line, and a mark. */
async function checkRanges(page: Page, where: string) {
  const rows = page.locator('.lk-roster-row');
  const count = await rows.count();
  for (let i = 0; i < count; i += 1) {
    const row = rows.nth(i);
    const label = `${where}: ${await row.getAttribute('aria-label')}`;
    await expect(row.locator('.lk-badge-above, .lk-badge-normal, .lk-badge-below'), `${label} has no mark`).toHaveCount(1);
    await expect(row.locator('.lk-range'), `${label} has no range bar`).toBeVisible();
    const [line, bar, dot] = await Promise.all(['.lk-range', '.lk-range-usual', '.lk-range-dot'].map((part) => row.locator(part).boundingBox()));
    if (!line || !bar || !dot) throw new Error(`${label}: part of the bar isn't drawn`);
    expect(bar.width, `${label}: the bar has no width`).toBeGreaterThan(4);
    for (const part of [bar, dot]) {
      expect(part.x, label).toBeGreaterThanOrEqual(line.x - 8);
      expect(part.x + part.width, label).toBeLessThanOrEqual(line.x + line.width + 8);
    }
  }
  return count;
}

test('every league and tab: no empty photo, and a range for everyone who played', async ({ page }) => {
  test.setTimeout(120_000);
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(error.message));
  await answerPhotos(page);
  await signIn(page);
  const leagues = await leagueNames(page);
  expect(leagues.length).toBeGreaterThanOrEqual(6);
  const seen = { faces: 0, ranges: 0, season: 0, agent: 0 };
  for (const league of leagues) {
    await openLeague(page, league);
    seen.faces += await checkFaces(page, league);
    seen.season += await page.getByRole('region', { name: 'Rest of season' }).count();
    seen.agent += await page.getByRole('region', { name: 'Claude’s own add' }).count();
    const more = page.getByRole('button', { name: 'More', exact: true });
    if (!(await more.isVisible())) continue;
    await more.click();
    const sheet = page.getByRole('dialog', { name: 'More' });
    const tabs = sheet.getByRole('group', { name: 'Sections' }).getByRole('button');
    for (const tab of await tabs.allTextContents()) {
      await tabs.filter({ hasText: tab }).click();
      seen.faces += await checkFaces(page, `${league}, ${tab}`);
      if (tab === 'Roster') seen.ranges += await checkRanges(page, league);
    }
    await sheet.getByRole('button', { name: 'Close' }).click();
  }
  // An app that drew nothing would pass the loops above.
  expect(seen.faces).toBeGreaterThan(50);
  expect(seen.ranges).toBeGreaterThan(10);
  expect(seen.season).toBe(4); // the busy, quiet, lock-in and categories leagues, not the held one
  expect(seen.agent).toBe(2); // the busy and categories leagues: the others have no pick today
  expect(problems).toEqual([]);
});

const roster = async (page: Page) => {
  await page.getByRole('button', { name: 'More', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Roster' }).click();
};

test('a player nobody expected to play has a range like everyone else', async ({ page }) => {
  await answerPhotos(page);
  await signIn(page);
  await openLeague(page, 'Nine Cat Night Shift');
  await roster(page);
  const row = page.getByRole('button', { name: /^Joey Embleton/ });
  await expect(row.locator('.lk-range')).toBeVisible();
  await row.click();
  await expect(page.getByText('No game was projected for him, but his usual one is')).toBeVisible();
});

test('players who are out or day to day are labeled in moves and on the roster', async ({ page }) => {
  await answerPhotos(page);
  await signIn(page);
  await openLeague(page, 'Hardwood Regulars of the Northeast');
  await expect(page.getByRole('region', { name: 'Moves' }).getByText('Day to day')).toHaveCount(2);
  await expect(page.getByRole('region', { name: 'Moves' }).getByText('Out', { exact: true })).toHaveCount(1);
  await roster(page);
  await expect(page.getByRole('dialog').getByText('Day to day')).toHaveCount(2);
  await expect(page.getByRole('dialog').getByText('Out', { exact: true })).toHaveCount(3);
});

test('photos that never come leave initials, never an empty circle', async ({ page }) => {
  await answerPhotos(page, async (route) => {
    const id = Number(/(\d+)\.png/.exec(route.request().url())?.[1] ?? 0);
    if (id % 3 === 0) await route.abort();
    else if (id % 3 === 1) await route.fulfill({ contentType: 'image/png', body: 'not a picture' });
    // The rest are never answered.
  });
  await signIn(page);
  await openLeague(page, 'Nine Cat Night Shift');
  await roster(page);
  expect(await checkFaces(page, 'no photos', false)).toBeGreaterThan(4);
  await expect(page.locator('.lk-over .photo-face').first()).toHaveText(/\S/);
});

test('a photo that loads but isn’t ready to draw keeps its initials', async ({ page }) => {
  // What Safari does at times, made to happen every time: loaded, and never decoded.
  await page.addInitScript(() => {
    HTMLImageElement.prototype.decode = () => new Promise(() => {});
  });
  await answerPhotos(page);
  await signIn(page);
  await openLeague(page, 'Nine Cat Night Shift');
  await roster(page);
  for (const text of await page.locator('.lk-over .photo-face').allTextContents()) expect(text).toMatch(/\S/);
});

test('a photo that fails once is asked for again', async ({ page }) => {
  const failed = new Set<string>();
  await answerPhotos(page, async (route) => {
    const url = route.request().url();
    if (failed.has(url)) return sendPhoto(route);
    failed.add(url);
    return route.abort();
  });
  await signIn(page);
  await openLeague(page, 'Nine Cat Night Shift');
  await roster(page);
  await expect(page.locator('.lk-over .photo-face:not(:has(img:not(.photo-waiting)))')).toHaveCount(0);
  await checkFaces(page, 'second try');
});

test('how a matchup could end: the projection sits inside its range, and the unsure players open', async ({ page }) => {
  await answerPhotos(page);
  await signIn(page);
  for (const [league, player] of [
    ['Hardwood Regulars of the Northeast', 'Devonte Bookman (day to day)'],
    ['Lock City Dynasty Association', 'Jaylen Bruntson (day to day)'],
  ] as const) {
    await openLeague(page, league);
    const card = page.getByRole('region', { name: 'How it could end' });
    for (const row of await card.locator('.lk-end-row').all()) {
      const bar = await row.locator('.lk-end-likely').boundingBox();
      const dot = await row.locator('.lk-end-dot').boundingBox();
      expect(bar && dot && dot.x + dot.width / 2 > bar.x && dot.x + dot.width / 2 < bar.x + bar.width, league).toBe(true);
    }
    await card.getByRole('button', { name: /may not play$/ }).click();
    await expect(card.getByRole('listitem', { name: player })).toContainText('76% to play');
    await checkFaces(page, league);
  }
});

test('an update during the day says when, and a tap says why', async ({ page }) => {
  await answerPhotos(page);
  await signIn(page);
  await openLeague(page, 'Hardwood Regulars of the Northeast');
  const line = page.getByRole('button', { name: /^Updated at \d+:\d\d\s[AP]M: Darius Garlander is out/ });
  await line.click();
  await expect(page.getByText(/^Vic Wembley joined another team/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
