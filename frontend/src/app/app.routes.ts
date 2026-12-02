import { Routes } from '@angular/router';
import { LOCAL_ROUTES } from './local-pages';
import { ifOn } from './pages';
import { ResumePage } from './resume-page/resume-page';

export const routes: Routes = [
  { path: '', component: ResumePage, title: 'David Cornes' },
  // The project pages only work while they're on (see pages.ts); otherwise their links go home.
  ...ifOn('markets', [{ path: 'markets', loadComponent: () => import('./markets-page/markets-page').then((m) => m.MarketsPage) }]),
  ...ifOn('predictions', [
    { path: 'predictions', loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage) },
  ]),
  ...LOCAL_ROUTES,
  { path: '**', redirectTo: '' },
];
