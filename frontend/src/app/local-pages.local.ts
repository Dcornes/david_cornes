import { Routes } from '@angular/router';

/**
 * Replaces local-pages.ts in `npm run build:local`. Don't deploy that build: these pages are off
 * the live site until each data provider's terms are known to allow them.
 */
export const LOCAL_ROUTES: Routes = [
  {
    path: 'markets',
    loadComponent: () => import('./markets-page/markets-page').then((m) => m.MarketsPage),
    title: 'Live markets (local) · David Cornes',
  },
  {
    path: 'predictions',
    loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage),
    title: 'Prediction markets (local) · David Cornes',
  },
  ...['ski', 'ski/:resort', 'ski/:resort/:feature'].map((path) => ({
    path,
    loadComponent: () => import('./ski-page/ski-page').then((m) => m.SkiPage),
    title: 'Ski Stats (local) · David Cornes',
  })),
  // The skiing pages were merged into /ski; old links still work.
  { path: 'snow', redirectTo: 'ski' },
  { path: 'lifts', redirectTo: 'ski' },
  { path: 'heatmap', redirectTo: 'ski/big-sky/map' },
];

export const LOCAL_LINKS: { path: string; label: string }[] = [
  { path: '/markets', label: 'Live markets' },
  { path: '/predictions', label: 'Prediction markets' },
  { path: '/ski', label: 'Ski Stats' },
];
