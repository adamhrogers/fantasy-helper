// Writes a take the way a thumb would, against the real API, and reads it back.
import { expect, test } from '@playwright/test';
import { answerPhotos, signIn } from './app';

test('a take for the rest of the season is saved, read back and replaced', async ({ page }) => {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(error.message));
  await answerPhotos(page);
  await signIn(page);
  await page.locator('.lk-pick').click();
  await page.getByRole('button', { name: 'My takes' }).click();
  const sheet = page.getByRole('dialog', { name: 'My takes' });
  await sheet.getByRole('button', { name: 'New take' }).click();
  await sheet.getByLabel('Who?').fill('joey emb');
  await sheet.getByRole('button', { name: /^Joey Embleton/ }).click();
  const numbers = sheet.getByRole('table', { name: 'His numbers a game' });
  await expect(numbers.getByRole('row', { name: /^Expected/ })).toBeVisible();
  await expect(numbers.getByRole('columnheader', { name: 'FPTS' })).toBeVisible(); // the first league counts points
  await sheet.getByRole('button', { name: 'Better' }).click();
  await sheet.getByRole('button', { name: /^4 of 5/ }).click();
  const why = `He is healthy again, ${Date.now()}`; // another browser may have run this already
  await sheet.getByLabel('What’s your take?').fill(why);
  await sheet.getByRole('button', { name: 'Save take' }).click();
  const saved = sheet.getByRole('listitem').filter({ hasText: why });
  await expect(saved).toContainText('Better than expected');
  await expect(saved).toContainText('Rest of season');

  await saved.getByRole('button', { name: /^Change your mind/ }).click();
  await sheet.getByRole('button', { name: 'Worse' }).click();
  await sheet.getByRole('button', { name: '14 days' }).click();
  await sheet.getByRole('button', { name: 'Save take' }).click();
  await expect(saved).toHaveCount(1); // the old one is behind a tap
  await expect(saved).toContainText('Worse than expected');
  await expect(saved).toContainText('Until ');

  // Nothing is wider than the phone.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(problems).toEqual([]);
});
