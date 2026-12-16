import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { forgetPages, loadPages } from '../pages';
import { ResumePage } from './resume-page';
import { RESUME } from '../resume';

describe('ResumePage', () => {
  function render(): HTMLElement {
    const fixture = TestBed.createComponent(ResumePage);
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
  }

  beforeEach(async () => {
    await TestBed.configureTestingModule({ imports: [ResumePage], providers: [provideRouter([])] }).compileComponents();
  });

  it('renders the name, title, summary and contact links', () => {
    const page = render();
    expect(page.querySelector('h1')?.textContent).toContain(RESUME.name);
    expect(page.querySelector('h1')?.textContent).toContain(RESUME.title);
    expect(page.querySelector('.summary')?.textContent).toContain(RESUME.summary);
    expect(page.querySelector(`a[href="mailto:${RESUME.email}"]`)).toBeTruthy();
    expect(page.querySelector('a[href="/resume.pdf"]')).toBeTruthy();
    expect(page.querySelector('a[href^="tel:"]')).toBeNull(); // no phone number on the public site
    expect(page.querySelector(`a[href="${RESUME.linkedin}"]`)?.getAttribute('target')).toBe('_blank');
  });

  it('renders every job with its bullet points', () => {
    const page = render();
    const jobs = page.querySelectorAll('.job');
    expect(jobs.length).toBe(RESUME.experience.length);

    RESUME.experience.forEach((job, i) => {
      expect(jobs[i].querySelector('h3')?.textContent).toContain(job.title);
      expect(jobs[i].textContent).toContain(job.company);
      expect(jobs[i].querySelectorAll('.bullets li').length).toBe(job.bullets.length);
    });
  });

  /** Pretend the backend says this about the project pages. */
  async function pagesAre(modes: Record<string, string>): Promise<void> {
    vi.stubGlobal('fetch', async () => ({ ok: true, json: async () => modes }));
    forgetPages();
    await loadPages();
  }

  afterEach(() => {
    vi.unstubAllGlobals();
    forgetPages();
  });

  /** Each linked card: its link, image, badge and title. */
  function cards(page: HTMLElement) {
    return [...page.querySelectorAll('a.project')].map((card) => ({
      href: card.getAttribute('href'),
      image: card.querySelector('img')?.getAttribute('src'),
      badge: card.querySelector('.live')?.textContent?.trim(),
      title: card.querySelector('.project-title')?.textContent?.replace(/\s+/g, ' ').trim(),
    }));
  }

  it('describes each project the same way in both modes, without naming exchanges or platforms', async () => {
    const descriptions = async (modes: Record<string, string>) => {
      await pagesAre(modes);
      const page = render();
      TestBed.resetTestingModule();
      await TestBed.configureTestingModule({ imports: [ResumePage], providers: [provideRouter([])] }).compileComponents();
      return [...page.querySelectorAll('a.project .project-description')].map((d) => d.textContent?.trim());
    };
    const simulated = await descriptions({ markets: 'simulated', predictions: 'simulated' });
    expect(simulated).toEqual(await descriptions({ markets: 'live', predictions: 'live' }));
    expect(simulated[0]).toContain('multiple exchanges');
    expect(simulated.join(' ')).not.toMatch(/kalshi|polymarket|binance|kraken|crypto\.com|coinbase|okx/i);
  });

  it('lists what each project is built with, for how it is on', async () => {
    await pagesAre({ markets: 'simulated', predictions: 'live' });
    const tags = [...render().querySelectorAll('a.project .project-tags')];
    expect(tags.map((t) => [...t.querySelectorAll('.tag')].map((tag) => tag.textContent?.trim()))).toEqual([
      ['Angular', 'TypeScript', 'Python', 'FastAPI'],
      ['Angular', 'TypeScript', 'Python', 'FastAPI', 'WebSockets', 'Server-Sent Events'],
    ]);
    expect(tags[0].getAttribute('aria-label')).toBe('Built with Angular, TypeScript, Python, FastAPI');
  });

  it('shows dark screenshots of simulated pages in dark mode (live pages only have light ones)', async () => {
    localStorage.setItem('theme', 'dark');
    try {
      await pagesAre({ markets: 'simulated', predictions: 'live' });
      expect(cards(render()).map((c) => c.image)).toEqual(['/projects/simulated/markets-dark.jpg', '/projects/live/predictions.jpg']);
    } finally {
      localStorage.removeItem('theme');
      delete document.documentElement.dataset['theme'];
    }
  });

  it('shows simulated pages with their simulated screenshots, marked as simulated', async () => {
    await pagesAre({ markets: 'simulated', predictions: 'simulated' });
    expect(cards(render())).toEqual([
      { href: '/markets', image: '/projects/simulated/markets.jpg', badge: 'Simulated data', title: 'Markets Simulated data' },
      { href: '/predictions', image: '/projects/simulated/predictions.jpg', badge: 'Simulated data', title: 'Prediction markets Simulated data' },
    ]);
  });

  it('shows live pages (only ever on your own computer) with their real screenshots', async () => {
    await pagesAre({ markets: 'live', predictions: 'simulated', ski: 'live' });
    expect(cards(render())).toEqual([
      { href: '/markets', image: '/projects/live/markets.jpg', badge: 'Live', title: 'Live markets Live' },
      { href: '/predictions', image: '/projects/simulated/predictions.jpg', badge: 'Simulated data', title: 'Prediction markets Simulated data' },
      { href: '/ski', image: '/projects/upcoming/ski.jpg', badge: 'Live', title: 'Ski data Live' },
    ]);
  });

  it('links Ski data as live while its page is on, with the map credit beside the card, not in its link', async () => {
    await pagesAre({ ski: 'live' });
    const page = render();
    const card = page.querySelector('a.project[href="/ski"]')!;
    expect(card.querySelectorAll('a').length).toBe(0);
    const credit = card.parentElement!.querySelector('.map-credit')!;
    expect(credit.textContent?.replace(/\s+/g, ' ').trim()).toBe('Map © Mapbox © OpenStreetMap contributors');
    expect([...page.querySelectorAll('.project.upcoming')].map((c) => c.textContent)).not.toContain(expect.stringContaining('Ski data'));
    expect(page.querySelectorAll('.project.upcoming').length).toBe(0);
  });

  it('shows Ski data as under construction while its page is off, with its map screenshot, a map credit and no card link', async () => {
    const settings: Record<string, string>[] = [{}, { markets: 'simulated', predictions: 'simulated' }];
    for (const modes of settings) {
      await pagesAre(modes);
      const card = render().querySelector('.project.upcoming')!;
      expect(card.tagName).toBe('DIV');
      expect(card.closest('a')).toBeNull();
      expect(card.querySelector('img')?.getAttribute('src')).toBe('/projects/upcoming/ski.jpg');
      expect([...card.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual([
        'https://www.mapbox.com/about/maps',
        'https://www.openstreetmap.org/copyright',
      ]); // only the map credit's links: the card itself goes nowhere
      expect(card.querySelector('.map-credit')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Map © Mapbox © OpenStreetMap contributors');
      expect(card.querySelector('.live')?.textContent?.trim()).toBe('Under construction');
      expect(card.querySelector('.project-title')?.textContent).toContain('Ski data');
      expect([...card.querySelectorAll('.tag')].map((t) => t.textContent?.trim())).toEqual(['Angular', 'TypeScript', 'Python', 'FastAPI', 'PostgreSQL', 'Mapbox GL']);
      TestBed.resetTestingModule();
      await TestBed.configureTestingModule({ imports: [ResumePage], providers: [provideRouter([])] }).compileComponents();
    }
  });

  it("shows Ski data's screenshot in dark mode too (the map looks the same)", async () => {
    localStorage.setItem('theme', 'dark');
    try {
      await pagesAre({});
      expect(render().querySelector('.upcoming img')?.getAttribute('src')).toBe('/projects/upcoming/ski.jpg');
    } finally {
      localStorage.removeItem('theme');
      delete document.documentElement.dataset['theme'];
    }
  });

  it('has no linked project cards, Projects menu or links to the project pages while they are off', async () => {
    await pagesAre({});
    const page = render();
    expect(page.querySelectorAll('a.project').length).toBe(0);
    expect(page.querySelector('.menu-button')).toBeNull();
    expect(page.querySelectorAll('img').length).toBe(1); // just Ski data's screenshot
    const links = [...page.querySelectorAll('a')].map((link) => link.getAttribute('href') ?? '');
    expect(links.filter((href) => /markets|predictions|ski/.test(href))).toEqual([]);
  });

  it('renders skills and education', () => {
    const page = render();
    expect(page.querySelectorAll('.skill').length).toBe(RESUME.skills.length);
    expect(page.querySelector('.skill-items')?.textContent).toContain('Python');
    expect(page.querySelectorAll('.school').length).toBe(RESUME.education.length);
  });
});
