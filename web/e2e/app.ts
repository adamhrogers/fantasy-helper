// What every browser check starts from: made-up player photos, and signing in.
import { expect, type Page, type Route } from '@playwright/test';
import { crc32, deflateSync } from 'node:zlib';

const PHOTOS = 'https://a.espncdn.com/**';
const WIDTH = 176;
const HEIGHT = 128;

function chunk(type: string, data: Buffer): Buffer {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
  const [size, sum] = [Buffer.alloc(4), Buffer.alloc(4)];
  size.writeUInt32BE(data.length);
  sum.writeUInt32BE(crc32(body));
  return Buffer.concat([size, body, sum]);
}

/** A picture shaped like ESPN's: a see-through PNG with a head and shoulders in the middle. */
export function headshot(): Buffer {
  const rows: number[] = [];
  for (let y = 0; y < HEIGHT; y += 1) {
    rows.push(0); // no filter on this row
    for (let x = 0; x < WIDTH; x += 1) {
      const head = Math.hypot(x - WIDTH / 2, y - 48) < 34;
      const shoulders = Math.hypot((x - WIDTH / 2) / 1.6, y - HEIGHT) < 42;
      rows.push(...(head ? [226, 164, 120, 255] : shoulders ? [40, 90, 220, 255] : [0, 0, 0, 0]));
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(WIDTH, 0);
  header.writeUInt32BE(HEIGHT, 4);
  header.set([8, 6, 0, 0, 0], 8); // 8 bits a channel, with see-through
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.from(rows))),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

const PICTURE = headshot();

export const sendPhoto = (route: Route) => route.fulfill({ contentType: 'image/png', body: PICTURE });

/** Answers for ESPN's picture address, so the check needs no outside network. */
export async function answerPhotos(page: Page, answer: (route: Route) => Promise<void> = sendPhoto) {
  await page.route(PHOTOS, answer);
}

export async function signIn(page: Page) {
  await page.goto('/');
  await page.getByLabel('Email').fill('demo@example.com');
  await page.getByLabel('Password').fill('made-up');
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('button', { name: 'More', exact: true })).toBeVisible();
}

/** The names in the league menu. Leaves it closed. */
export async function leagueNames(page: Page): Promise<string[]> {
  await page.locator('.lk-pick').click();
  const names = await page.locator('.lk-league-name b').allTextContents();
  await page.keyboard.press('Escape');
  return names;
}

export async function openLeague(page: Page, name: string) {
  await page.locator('.lk-pick').click();
  await page.locator('.lk-league').filter({ hasText: name }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(name);
}
