import { Component, computed, inject } from '@angular/core';
import { RouterLink } from '@angular/router';
import { loadPages, pageMode, PageMode } from '../pages';
import { SiteNav } from '../site-nav/site-nav';
import { HeroMountains } from './hero-mountains';
import { RESUME } from '../resume';
import { Theme } from '../theme';

/** A project page's card: its title, description and what it's built with (in each mode, for those that differ). */
interface Project {
  page: string;
  title: Record<PageMode, string>;
  /** What the project does, in both modes (the badge says when it's simulated). No exchange or platform names. */
  description: string;
  /** What that mode uses (simulated pages make up prices in the browser, but FastAPI still serves them). */
  tags: Record<PageMode, string[]>;
  /** A screenshot that's the same in every mode and build (instead of projectImage's). */
  image?: string;
  /** The image is a map: Mapbox and OpenStreetMap ask for a credit beside it. */
  mapCredit?: boolean;
}

/**
 * The project pages with cards, shown only while they're on (see pages.ts). Ski data is under
 * UPCOMING instead while its page is off.
 */
const PROJECTS: Project[] = [
  {
    page: 'markets',
    title: { simulated: 'Markets', live: 'Live markets' },
    description: 'Crypto prices streaming from multiple exchanges, compared side by side in real time, with crossed markets flagged.',
    tags: {
      simulated: ['Angular', 'TypeScript', 'Python', 'FastAPI'],
      live: ['Angular', 'TypeScript', 'Python', 'FastAPI', 'WebSockets', 'Server-Sent Events'],
    },
  },
  {
    page: 'predictions',
    title: { simulated: 'Prediction markets', live: 'Prediction markets' },
    description: 'The same sports games on two prediction markets, compared live, with crossings and profit or loss after fees.',
    tags: {
      simulated: ['Angular', 'TypeScript', 'Python', 'FastAPI'],
      live: ['Angular', 'TypeScript', 'Python', 'FastAPI', 'WebSockets', 'Server-Sent Events'],
    },
  },
];

/**
 * Ski data: its image is a screenshot of the local ski page (public/projects/upcoming/ski.jpg): my
 * powder-day heatmap at Big Sky, from my own GPX days, summed (no single tracks or dates), on
 * Mapbox's map with OpenStreetMap's runs, so it carries their credit. It's the same in both themes,
 * like the map. A linked card while the ski page is on, under construction (UPCOMING) while it's off.
 */
const SKI = {
  title: 'Ski data',
  description: 'Snow reports, forecasts, lift stats and recommended runs for powder days at the resorts I ski, with 3D maps of the mountains.',
  tags: ['Angular', 'TypeScript', 'Python', 'FastAPI', 'PostgreSQL', 'Mapbox GL'],
  image: '/projects/upcoming/ski.jpg',
  mapCredit: true,
};
PROJECTS.push({ page: 'ski', title: { simulated: SKI.title, live: SKI.title }, description: SKI.description,
  tags: { simulated: SKI.tags, live: SKI.tags }, image: SKI.image, mapCredit: SKI.mapCredit });

/**
 * A card's screenshot. Simulated pages' are in public/projects/simulated (made-up data only, so
 * they can be on the live site), with a dark one for dark mode. Live pages' show real data, so
 * they're in frontend/local-assets, which only `npm run build:local` includes and is never
 * committed or deployed; they only come in light.
 */
export function projectImage(page: string, mode: PageMode, dark = false): string {
  return `/projects/${mode}/${page}${dark && mode === 'simulated' ? '-dark' : ''}.jpg`;
}

/** Projects that are under construction: shown, but not linked. A project page that's on moves to PROJECTS. */
const UPCOMING: { id: string; title: string; description: string; tags: string[]; image: string; mapCredit?: boolean; page?: string }[] = [
  { id: 'ski', page: 'ski', ...SKI },
];

@Component({
  imports: [HeroMountains, RouterLink, SiteNav],
  selector: 'app-resume-page',
  styleUrl: './resume-page.css',
  templateUrl: './resume-page.html',
})
export class ResumePage {
  private readonly theme = inject(Theme);

  /** A card for each project page that's on, for how it's on, with the screenshot for the theme. */
  protected readonly projects = computed(() => {
    const dark = this.theme.shown() === 'dark';
    return PROJECTS.flatMap(({ page, title, description, tags, image, mapCredit }) => {
      const mode = pageMode(page);
      return mode
        ? [{ path: `/${page}`, mode, title: title[mode], description, tags: tags[mode], image: image ?? projectImage(page, mode, dark), mapCredit }]
        : [];
    });
  });
  /** Under construction: those whose page isn't on. */
  protected readonly upcoming = computed(() => UPCOMING.filter((p) => !p.page || !pageMode(p.page)));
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
