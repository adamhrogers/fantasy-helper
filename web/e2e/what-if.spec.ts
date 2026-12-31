// Asks for the chance to win again, against the real API: after a lock, and without a game.
import { expect, test, type Page } from '@playwright/test';
import { answerPhotos, openLeague, signIn } from './app';

const chance = (page: Page) => page.getByRole('img', { name: /chance to win$/ }).first().getAttribute('aria-label');

test.beforeEach(async ({ page }) => {
  await answerPhotos(page);
  await signIn(page);
});

test('a player taken out of his games lowers my chance, and putting him back restores it', async ({ page }) => {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(error.message));
  await openLeague(page, 'Hardwood Regulars of the Northeast');
  const before = await chance(page);
  await page.getByRole('button', { name: 'Who won’t play?' }).click();
  const sheet = page.getByRole('dialog', { name: 'Who won’t play?' });
  await expect(sheet.getByRole('region', { name: 'Rim Protectors United' }).getByRole('listitem')).toHaveCount(8);
  for (const game of await sheet.getByRole('button', { name: /^Devonte Bookman won’t play/ }).all()) await game.click();
  await sheet.getByRole('button', { name: 'Recalculate' }).click();
  await expect(sheet.getByRole('button', { name: 'Recalculate' })).toBeDisabled();
  await sheet.getByRole('button', { name: 'Close' }).click();
  await expect(page.getByText(/^It was \d+% at the last update\. Without Bookman /)).toBeVisible();
  expect(parseInt((await chance(page)) ?? '', 10)).toBeLessThan(parseInt(before ?? '', 10));
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  await page.getByRole('button', { name: 'Who won’t play?' }).click();
  await sheet.getByRole('button', { name: 'Everyone plays' }).click();
  await sheet.getByRole('button', { name: 'Close' }).click();
  expect(await chance(page)).toBe(before);
  expect(problems).toEqual([]);
});

test('a lock can be counted in the chance to win, and then the button goes away', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'the browsers share one made-up account, so only one of them taps this lock');
  await openLeague(page, 'Lock City Dynasty Association');
  const button = page.getByRole('button', { name: 'Recalculate' });
  await expect(button).toHaveCount(0);
  await page.getByRole('button', { name: 'I locked Jason Tatham' }).click();
  await button.click();
  await expect(page.getByText(/^It was \d+% in the report\.$/)).toBeVisible();
  await expect(button).toHaveCount(0);
  // As it was, for the other checks.
  await page.getByRole('button', { name: /^Jason Tatham, .* 46\.0$/ }).click();
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByRole('button', { name: 'I locked Jason Tatham' })).toBeVisible();
});
