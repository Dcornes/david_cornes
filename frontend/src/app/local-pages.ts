import { Signal, signal } from '@angular/core';
import { Routes } from '@angular/router';

/**
 * Pages only for running the site on your own computer: none in the normal build, so their code
 * isn't in it. `npm run build:local` uses local-pages.local.ts instead of this file.
 */
export const LOCAL_ROUTES: Routes = [];

/** Their links in the Projects menu. */
export const LOCAL_LINKS: Signal<{ path: string; label: string }[]> = signal([]);
