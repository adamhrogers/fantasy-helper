// Asks Carter something and keeps the take it heard, against the real API and a pretend Claude.
import { expect, test } from '@playwright/test';
import { answerPhotos, signIn } from './app';

test('a message to Carter is answered, and what it heard can be saved as a take', async ({ page }) => {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(error.message));
  await answerPhotos(page);
  await signIn(page);
  await page.getByRole('button', { name: 'Carter', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: 'Carter' });
  const words = `He is too fragile, ${Date.now()}`; // another browser may have run this already
  await sheet.getByLabel('Message to Carter').fill(words);
  await sheet.getByRole('button', { name: 'Send' }).click();
  const turn = sheet.getByRole('listitem').filter({ hasText: words }).last();
  await expect(turn.getByText('Disagrees with you')).toBeVisible();
  await expect(turn.getByText('Add Joey Embleton, drop Ayo Dosanto')).toHaveCount(2); // first, and now
  await turn.getByRole('button', { name: 'Show the facts behind this' }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  // Read back from the server, not from memory.
  await page.reload();
  await page.getByRole('button', { name: 'Carter', exact: true }).click();
  await sheet.getByRole('button', { name: 'Save as a take' }).last().click();
  const takes = page.getByRole('dialog', { name: 'My takes' });
  await takes.getByRole('button', { name: 'Save take' }).click();
  await expect(takes.getByRole('listitem').filter({ hasText: words })).toBeVisible();
  expect(problems).toEqual([]);
});
