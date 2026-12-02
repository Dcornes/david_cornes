import { Component, computed } from '@angular/core';
import { RouterLink } from '@angular/router';
import { loadPages, pageMode, PageMode } from '../pages';
import { SiteNav } from '../site-nav/site-nav';
import { RESUME } from '../resume';

/** A project page's card: its title and description in each mode. */
interface Project {
  page: string;
  title: Record<PageMode, string>;
  description: Record<PageMode, string>;
}

/**
 * The project pages with cards, shown only while they're on (see pages.ts). Ski Stats has none:
 * its old screenshot showed Strava data.
 */
const PROJECTS: Project[] = [
  {
    page: 'markets',
    title: { simulated: 'Markets', live: 'Live markets' },
    description: {
      simulated: 'Made-up crypto prices from three made-up exchanges, compared live, with crossed markets flagged.',
      live: 'Crypto prices streaming from several exchanges, compared live, with crossed markets flagged.',
    },
  },
  {
    page: 'predictions',
    title: { simulated: 'Prediction markets', live: 'Prediction markets' },
    description: {
      simulated: 'Made-up sports games on two made-up platforms: crossings, profit or loss after fees, a log and adjustable fees.',
      live: 'The same sports games on two real prediction markets, compared live, with crossings and profit or loss after fees.',
    },
  },
];

/**
 * A card's screenshot. Simulated pages' are in public/projects/simulated (made-up data only, so
 * they can be on the live site). Live pages' show real data, so they're in frontend/local-assets,
 * which only `npm run build:local` includes and is never committed or deployed.
 */
export function projectImage(page: string, mode: PageMode): string {
  return `/projects/${mode}/${page}.jpg`;
}

@Component({
  imports: [RouterLink, SiteNav],
  selector: 'app-resume-page',
  styleUrl: './resume-page.css',
  templateUrl: './resume-page.html',
})
export class ResumePage {
  /** A card for each project page that's on, for how it's on. */
  protected readonly projects = computed(() =>
    PROJECTS.flatMap(({ page, title, description }) => {
      const mode = pageMode(page);
      return mode ? [{ path: `/${page}`, mode, title: title[mode], description: description[mode], image: projectImage(page, mode) }] : [];
    }),
  );
  protected readonly resume = RESUME;
  protected readonly year = new Date().getFullYear();

  constructor() {
    void loadPages();
  }

  /** A live card's screenshot is missing from builds other than the local one: leave it out. */
  protected hideImage(event: Event): void {
    (event.target as HTMLImageElement).hidden = true;
  }
}
