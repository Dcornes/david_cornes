import { Routes } from '@angular/router';
import { ifOn } from './pages';

/**
 * Replaces local-pages.ts in `npm run build:local`. Don't deploy that build: Ski Stats is off the
 * live site until each data provider's terms are known to allow it. It only has a live mode, which
 * only works on your own computer (SKI_PAGE=live).
 */
export const LOCAL_ROUTES: Routes = ifOn('ski', [
  ...['ski', 'ski/:resort', 'ski/:resort/:feature'].map((path) => ({
    path,
    loadComponent: () => import('./ski-page/ski-page').then((m) => m.SkiPage),
  })),
  // The skiing pages were merged into /ski; old links still work.
  { path: 'snow', redirectTo: 'ski' },
  { path: 'lifts', redirectTo: 'ski' },
  { path: 'heatmap', redirectTo: 'ski/big-sky/map' },
]);

export const LOCAL_PAGES = ['ski'];
