import { Routes } from '@angular/router';
import { ifOn } from './pages';

/**
 * Ski Stats, on while SKI_PAGE is "public" (the live site, with the sources switched on there: see
 * backend/app/ski_sources.py) or "live" (your own computer, every source). The page is lazy-loaded,
 * so its code (and Mapbox's) is only downloaded when it's opened.
 */
export const SKI_ROUTES: Routes = ifOn('ski', [
  ...['ski', 'ski/:resort', 'ski/:resort/:feature'].map((path) => ({
    path,
    loadComponent: () => import('./ski-page/ski-page').then((m) => m.SkiPage),
  })),
  // The skiing pages were merged into /ski; old links still work.
  { path: 'snow', redirectTo: 'ski' },
  { path: 'lifts', redirectTo: 'ski' },
  { path: 'heatmap', redirectTo: 'ski/big-sky/map' },
]);
