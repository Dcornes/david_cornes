import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { SkiPage } from './ski-page';

/** The page with the resorts the backend shows; every other request fails. */
async function render(answer: unknown, ok = true) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) =>
    url === '/api/snow/resorts' && ok ? new Response(JSON.stringify(answer)) : new Response('{}', { status: 404 })));
  TestBed.configureTestingModule({ providers: [provideRouter([])] });
  const fixture = TestBed.createComponent(SkiPage);
  for (let i = 0; i < 5; i++) {
    await new Promise((resolve) => setTimeout(resolve));
    fixture.detectChanges();
  }
  const el: HTMLElement = fixture.nativeElement;
  return { links: [...el.querySelectorAll('nav.resorts a')].map((a) => a.textContent!.trim()), note: el.querySelector('.pending')?.textContent };
}

describe('the resorts on show', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('lists only those, and says more are on the way', async () => {
    const page = await render({ shown: ['big-sky', 'jackson-hole'], more_pending: true });
    expect(page.links).toEqual(['All resorts', 'Big Sky', 'Jackson Hole']);
    expect(page.note).toContain('waiting on permission');
  });

  it('drops "All resorts" when there is only one', async () => {
    expect((await render({ shown: ['big-sky'], more_pending: true })).links).toEqual(['Big Sky']);
  });

  it('shows every resort, with no note, when all are on or the backend can’t say', async () => {
    const all = await render(null, false);
    expect(all.links.length).toBe(7);
    expect(all.note).toBeUndefined();
  });
});
