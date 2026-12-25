// Checks on the files Cloudflare serves and the service worker, which only run in a browser on
// the deployed address: these pin the properties that matter, so a change can't lose them quietly.
import { describe, expect, it } from 'vitest';
import headers from '../headers.template?raw';
import config from '../vite.config.ts?raw';
import { PHOTO_ORIGIN } from './lib/players';
import look from './look/look.css?raw';
import worker from './sw.ts?raw';

describe('the service worker', () => {
  it('keeps the app shell and nothing else: no runtime caching, so no API response is ever stored', () => {
    expect(worker).toContain('precacheAndRoute(self.__WB_MANIFEST)');
    for (const strategy of ['CacheFirst', 'NetworkFirst', 'StaleWhileRevalidate', 'registerRoute(({', 'caches.open']) {
      expect(worker).not.toContain(strategy);
    }
    // The one extra route is the navigation fallback to the cached shell.
    expect(worker.match(/registerRoute\(/g)).toHaveLength(1);
    expect(worker).toContain('NavigationRoute');
  });

  it('shows a notification for every push, even one it can’t read: Safari on iOS drops apps that show none', () => {
    const handler = /addEventListener\('push'[\s\S]*?\n\}\);/.exec(worker)?.[0] ?? '';
    expect(handler).toContain('showNotification');
    expect(handler).toContain('describeNotification'); // which always gives something to show
    expect(handler).not.toMatch(/\breturn\b/); // nothing can leave the handler before it shows one
    expect(handler).not.toMatch(/\bif \(/); // and nothing decides not to
    expect(worker).not.toContain('userVisibleOnly: false');
  });

  it('opens the app on a tap, at its own address whatever the message says', () => {
    const handler = /addEventListener\('notificationclick'[\s\S]*?\n\}\);/.exec(worker)?.[0] ?? '';
    expect(handler).toContain('event.notification.close()');
    expect(handler).not.toContain('notification.data'); // nothing from the message is opened
    expect(worker).toContain('clients.openWindow(NOTIFICATION_PATH)');
    expect(worker).not.toMatch(/openWindow\((?!NOTIFICATION_PATH\))/);
  });

  it('is registered by the page, which decides when an update takes over', () => {
    expect(config).toContain("registerType: 'prompt'");
    expect(config).toContain("strategies: 'injectManifest'");
    expect(worker).toContain("'SKIP_WAITING'");
  });
});

describe('the headers Cloudflare sends', () => {
  it('lets only this app’s own files run, and only the two addresses the build supplies be called', () => {
    const csp = /Content-Security-Policy: (.*)/.exec(headers)?.[1] ?? '';
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("script-src 'self'");
    expect(csp).not.toContain('unsafe-inline');
    expect(csp).not.toContain('unsafe-eval');
    expect(csp).toContain("connect-src 'self' {{CONNECT_ORIGINS}};");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
  });

  it('names no project or wildcard host, and no address but ESPN’s photos: the build fills the two in', () => {
    expect(headers.match(/https?:\/\/[^\s;]+/g)).toEqual([PHOTO_ORIGIN]);
    expect(headers).not.toContain('*.run.app');
    expect(headers).not.toContain('*.supabase.co');
  });

  it('checks the service worker on every open, and keeps hashed files for a year', () => {
    expect(headers).toMatch(/\/sw\.js\s+Cache-Control: no-cache/);
    expect(headers).toMatch(/\/assets\/\*\s+Cache-Control: public, max-age=31536000, immutable/);
  });

  it('turns off browser features the app never uses, and sends no referrer', () => {
    expect(headers).toContain('Referrer-Policy: no-referrer');
    expect(headers).toContain('X-Content-Type-Options: nosniff');
    expect(headers).toContain('Permissions-Policy: camera=(), microphone=(), geolocation=()');
  });
});

describe('the lock card', () => {
  const rule = (selector: string) => look.split(`\n${selector} {`)[1]?.split('}')[0] ?? '';

  // Older Safari doesn't stretch what is inside a button, so a height of 100% there is no height at
  // all: on 2026-12-25 every photo on the iPhone vanished as it loaded. No layout runs in these
  // tests, so they hold the sizes that don't depend on it.
  it('gives the photo and the words beside it a height of their own', () => {
    expect(rule('.lk-lock-photo')).toContain('min-height: 116px');
    expect(rule('.lk-lock-info')).toContain('min-height: 116px');
  });

  it('lays the photo over its box instead of measuring 100% of it', () => {
    const face = rule('.lk-lock-photo .photo-face');
    expect(face).toContain('position: absolute');
    expect(face).toContain('inset: 0');
    expect(face).toContain('height: auto');
  });
});
