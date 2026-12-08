import { Routes } from '@angular/router';
import { signedIn } from './auth';
import { ifOn, loadPages, pageMode } from './pages';
import { ResumePage } from './resume-page/resume-page';
import { SKI_ROUTES } from './ski-routes';

export const routes: Routes = [
  { path: '', component: ResumePage, title: 'David Cornes' },
  // The project pages only work while they're on (see pages.ts); otherwise their links go home.
  ...ifOn('markets', [{ path: 'markets', loadComponent: () => import('./markets-page/markets-page').then((m) => m.MarketsPage) }]),
  ...ifOn('predictions', [
    { path: 'predictions', loadComponent: () => import('./predictions-page/predictions-page').then((m) => m.PredictionsPage) },
  ]),
  // The spread trading screen: with live prediction markets locally, or (behind signing in) on the live site.
  { path: 'login', title: 'Sign in · David Cornes', loadComponent: () => import('./login-page/login-page').then((m) => m.LoginPage) },
  {
    path: 'trading',
    canMatch: [() => loadPages().then(() => pageMode('predictions') === 'live' || pageMode('trading') === 'live')],
    canActivate: [signedIn],
    title: 'Spread trading · David Cornes',
    loadComponent: () => import('./trading-page/trading-page').then((m) => m.TradingPage),
  },
  ...SKI_ROUTES,
  { path: '**', redirectTo: '' },
];
