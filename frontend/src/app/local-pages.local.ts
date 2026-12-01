import { Routes } from '@angular/router';

/**
 * Replaces local-pages.ts in `npm run build:local`. Don't deploy that build: Kalshi's and
 * Polymarket's terms limit showing their data to other people.
 */
export const LOCAL_ROUTES: Routes = [
  {
    path: 'predictions',
    loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage),
    title: 'Prediction markets (local) · David Cornes',
  },
];

export const LOCAL_LINKS: { path: string; label: string }[] = [{ path: '/predictions', label: 'Prediction markets' }];
