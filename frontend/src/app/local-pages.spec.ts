import { TestBed } from '@angular/core/testing';
import { provideRouter, Route, Router } from '@angular/router';
import { LOCAL_LINKS, LOCAL_ROUTES } from './local-pages';

describe('The project pages', () => {
  it('are not in the normal build', () => {
    expect(LOCAL_ROUTES).toEqual([]);
    expect(LOCAL_LINKS()).toEqual([]);
  });

  it('are only in the local build if the backend says they are on', async () => {
    const original = globalThis.fetch;
    const asked: unknown[] = [];
    globalThis.fetch = (async (url: unknown) => {
      asked.push(url);
      return { ok: true, json: async () => ['predictions'] };
    }) as unknown as typeof fetch;
    try {
      const local = await import('./local-pages.local');
      // The same rules, without loading the real pages (which would connect to the backend).
      class Page {}
      const routes = local.LOCAL_ROUTES.map(
        (route): Route => (route.loadComponent ? { path: route.path, canMatch: route.canMatch, component: Page } : route),
      );
      TestBed.configureTestingModule({
        providers: [provideRouter([{ path: '', component: Page }, ...routes, { path: '**', redirectTo: '' }])],
      });
      const router = TestBed.inject(Router);
      const goesTo = async (url: string) => {
        await router.navigateByUrl(url);
        return router.url;
      };
      expect(await goesTo('/predictions')).toBe('/predictions');
      for (const off of ['/markets', '/ski', '/ski/big-sky', '/ski/big-sky/map', '/snow', '/lifts', '/heatmap']) {
        expect(await goesTo(off)).toBe('/');
      }
      expect(local.LOCAL_LINKS().map((link) => link.path)).toEqual(['/predictions']);
      expect(asked).toEqual(['/api/local-pages']);
    } finally {
      globalThis.fetch = original;
    }
  });
});
