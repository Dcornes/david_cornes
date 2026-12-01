import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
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

  it('has no project cards, Projects menu or links to the project pages', () => {
    const page = render();
    expect(page.querySelector('.projects')).toBeNull();
    expect(page.querySelector('.menu-button')).toBeNull();
    expect(page.querySelectorAll('img').length).toBe(0);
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
