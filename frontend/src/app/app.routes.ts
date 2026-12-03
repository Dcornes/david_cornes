import { Routes } from '@angular/router';
import { ifOn } from './pages';
import { ResumePage } from './resume-page/resume-page';
import { SKI_ROUTES } from './ski-routes';

export const routes: Routes = [
  { path: '', component: ResumePage, title: 'David Cornes' },
  // The project pages only work while they're on (see pages.ts); otherwise their links go home.
  ...ifOn('markets', [{ path: 'markets', loadComponent: () => import('./markets-page/markets-page').then((m) => m.MarketsPage) }]),
  ...ifOn('predictions', [
    { path: 'predictions', loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage) },
  ]),
  ...SKI_ROUTES,
  { path: '**', redirectTo: '' },
];
