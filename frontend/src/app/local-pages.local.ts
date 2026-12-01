import { computed, signal } from '@angular/core';
import { Route, Routes } from '@angular/router';

/** The pages that are on: each has its own setting on the backend (see backend/app/main.py). */
const pagesOn = signal<string[]>([]);

/** Asked once, as the site loads. If the backend can't say (they're all off, or it isn't running), none are on. */
const loaded: Promise<void> = fetch('/api/local-pages', { cache: 'no-store' })
  .then((response) => (response.ok ? response.json() : []))
  .then((pages) => pagesOn.set(pages))
  .catch(() => {});

/**
 * The page's routes, which only work if it's on. Otherwise, its links go home. Redirects can't have
 * canMatch, but they lead to one of the page's other routes, which do.
 */
const ifOn = (page: string, routes: Routes): Routes =>
  routes.map(
    (route): Route =>
      route.redirectTo === undefined ? { ...route, canMatch: [() => loaded.then(() => pagesOn().includes(page))] } : route,
  );

/**
 * Replaces local-pages.ts in `npm run build:local`. Don't deploy that build: these pages are off
 * the live site until each data provider's terms are known to allow them.
 */
export const LOCAL_ROUTES: Routes = [
  ...ifOn('markets', [
    {
      path: 'markets',
      loadComponent: () => import('./markets-page/markets-page').then((m) => m.MarketsPage),
      title: 'Live markets (local) · David Cornes',
    },
  ]),
  ...ifOn('predictions', [
    {
      path: 'predictions',
      loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage),
      title: 'Prediction markets (local) · David Cornes',
    },
  ]),
  ...ifOn('ski', [
    ...['ski', 'ski/:resort', 'ski/:resort/:feature'].map((path) => ({
      path,
      loadComponent: () => import('./ski-page/ski-page').then((m) => m.SkiPage),
      title: 'Ski Stats (local) · David Cornes',
    })),
    // The skiing pages were merged into /ski; old links still work.
    { path: 'snow', redirectTo: 'ski' },
    { path: 'lifts', redirectTo: 'ski' },
    { path: 'heatmap', redirectTo: 'ski/big-sky/map' },
  ]),
];

const LINKS = [
  { path: '/markets', label: 'Live markets' },
  { path: '/predictions', label: 'Prediction markets' },
  { path: '/ski', label: 'Ski Stats' },
];

export const LOCAL_LINKS = computed(() => LINKS.filter((link) => pagesOn().includes(link.path.slice(1))));
