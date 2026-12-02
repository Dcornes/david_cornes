import { computed, signal } from '@angular/core';
import { Route, Routes } from '@angular/router';

/**
 * Which project pages are on, and how: each has its own setting on the backend (MARKETS_PAGE,
 * PREDICTIONS_PAGE and SKI_PAGE, see backend/app/main.py), and the site asks once as it loads.
 * - simulated: made-up prices worked out in the browser, from made-up exchanges (the only way
 *   they can be on the live site);
 * - live: real prices from the backend, only when running the site on your own computer.
 * A page that isn't listed is off: its links are hidden and its address goes home.
 */
export type PageMode = 'simulated' | 'live';

const MODES: readonly string[] = ['simulated', 'live'] satisfies PageMode[];
const modes = signal<Record<string, PageMode>>({});
let loading: Promise<void> | undefined;

/** Ask the backend once. If it can't say (an older version, or it isn't running), every page is off. */
export function loadPages(): Promise<void> {
  loading ??= fetch('/api/pages', { cache: 'no-store' })
    .then((response) => (response.ok ? response.json() : {}))
    .then((data: unknown) => {
      const entries = Object.entries(data && typeof data === 'object' ? data : {});
      modes.set(Object.fromEntries(entries.filter(([, mode]) => MODES.includes(mode))) as Record<string, PageMode>);
    })
    .catch(() => {});
  return loading;
}

/** Start again, for tests. */
export function forgetPages(): void {
  loading = undefined;
  modes.set({});
}

/** How a page is on, or undefined if it's off (or not known yet: see loadPages). */
export function pageMode(page: string): PageMode | undefined {
  return modes()[page];
}

/** Each page's name, in the menu and the browser tab. */
const NAMES: Record<string, Record<PageMode, string>> = {
  markets: { live: 'Live markets', simulated: 'Markets (simulated)' },
  predictions: { live: 'Prediction markets', simulated: 'Prediction markets (simulated)' },
  ski: { live: 'Ski Stats', simulated: 'Ski Stats' },
};

/**
 * A page's routes, which only work while it's on (its links go home otherwise), titled for how
 * it's on. Redirects can't have canMatch or titles, but lead to the page's other routes, which do.
 */
export function ifOn(page: string, routes: Routes): Routes {
  return routes.map(
    (route): Route =>
      route.redirectTo !== undefined
        ? route
        : {
            ...route,
            canMatch: [() => loadPages().then(() => pageMode(page) !== undefined)],
            title: () => loadPages().then(() => `${NAMES[page][pageMode(page) ?? 'live']}${local(page)} · David Cornes`),
          },
  );
}

/** "(local)" in the tab's title for a live page, since those only run on your own computer. */
function local(page: string): string {
  return pageMode(page) === 'live' ? ' (local)' : '';
}

/** The Projects menu's links: the pages that are on, of those this build has. */
export function projectLinks(pages: string[]) {
  return computed(() =>
    pages.flatMap((page) => {
      const mode = pageMode(page);
      return mode ? [{ path: `/${page}`, label: NAMES[page][mode] }] : [];
    }),
  );
}
