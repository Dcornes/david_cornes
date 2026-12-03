import { TestBed } from '@angular/core/testing';
import { provideRouter, Route, Router, Routes } from '@angular/router';
import { routes } from './app.routes';
import { forgetPages, ifOn, loadPages, pageMode, projectLinks } from './pages';

/** Pretend the backend says this about the pages (or fails). */
function backendSays(modes: unknown, ok = true): string[] {
  const asked: string[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    asked.push(url);
    return { ok, json: async () => modes };
  });
  forgetPages();
  return asked;
}

describe('The project pages', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    forgetPages();
  });

  it('are on only as the backend says, asked once', async () => {
    const asked = backendSays({ markets: 'simulated', predictions: 'live', ski: 'on', other: 'simulated' });
    await Promise.all([loadPages(), loadPages()]);
    expect(asked).toEqual(['/api/pages']);
    expect([pageMode('markets'), pageMode('predictions'), pageMode('ski')]).toEqual(['simulated', 'live', undefined]);
    expect(projectLinks(['markets', 'predictions', 'ski'])()).toEqual([
      { path: '/markets', label: 'Markets (simulated)' },
      { path: '/predictions', label: 'Prediction markets' },
    ]);
  });

  for (const [why, modes, ok] of [
    ['the backend fails', { markets: 'simulated' }, false],
    ['the backend sends nonsense', ['markets'], true],
  ] as const) {
    it(`are all off if ${why}`, async () => {
      backendSays(modes, ok);
      await loadPages();
      expect(pageMode('markets')).toBeUndefined();
      expect(projectLinks(['markets'])()).toEqual([]);
    });
  }

  it('include Ski Stats in the normal build, open while it is live', async () => {
    backendSays({ ski: 'live' });
    expect(await goTo('/ski/big-sky/map')).toEqual(['/ski/big-sky/map', 'Ski Stats · David Cornes']);
    expect((await goTo('/heatmap'))[0]).toBe('/ski/big-sky/map');
    backendSays({});
    expect((await goTo('/ski'))[0]).toBe('/');
  });

  /** Where the app's routes (with stand-in pages) take a URL, and the tab's title. */
  async function goTo(url: string, extra: Routes = []): Promise<[string, string]> {
    class Page {}
    const standIn = (route: Route): Route => (route.loadComponent ? { ...route, loadComponent: undefined, component: Page } : route);
    const all = [...routes.slice(0, -1), ...extra, routes.at(-1)!].map(standIn);
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({ providers: [provideRouter(all)] });
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    await new Promise((resolve) => setTimeout(resolve));
    return [router.url, document.title];
  }

  it('only open while on, titled for how', async () => {
    backendSays({ markets: 'simulated', predictions: 'live' });
    expect(await goTo('/markets')).toEqual(['/markets', 'Markets (simulated) · David Cornes']);
    expect(await goTo('/predictions')).toEqual(['/predictions', 'Prediction markets · David Cornes']);

    backendSays({});
    expect((await goTo('/markets'))[0]).toBe('/');
    expect((await goTo('/predictions'))[0]).toBe('/');
  });

  it("send a page's old links home while it's off, and on to it while it's on", async () => {
    const ski = ifOn('ski', [{ path: 'ski', loadComponent: () => Promise.resolve(class {}) }, { path: 'snow', redirectTo: 'ski' }]);
    backendSays({});
    expect((await goTo('/snow', ski))[0]).toBe('/');
    backendSays({ ski: 'live' });
    expect((await goTo('/snow', ski))[0]).toBe('/ski');
  });
});
