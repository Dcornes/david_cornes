import { Routes } from '@angular/router';
import { LOCAL_ROUTES } from './local-pages';
import { ResumePage } from './resume-page/resume-page';

export const routes: Routes = [
  { path: '', component: ResumePage, title: 'David Cornes' },
  // The project pages are off the live site for now (see local-pages.ts); their links go home.
  ...LOCAL_ROUTES,
  { path: '**', redirectTo: '' },
];
