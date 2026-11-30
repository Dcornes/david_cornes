import { TestBed } from '@angular/core/testing';
import { Theme } from './theme';

/** Pretend the device is set to light or dark; returns a function that changes it. */
function device(dark: boolean): (dark: boolean) => void {
  let changed: (event: { matches: boolean }) => void = () => {};
  globalThis.matchMedia = (() => ({
    matches: dark,
    addEventListener: (_: string, listener: typeof changed) => (changed = listener),
  })) as unknown as typeof matchMedia;
  return (nowDark) => changed({ matches: nowDark });
}

describe('Theme', () => {
  const original = globalThis.matchMedia;

  beforeEach(() => {
    localStorage.clear();
    delete document.documentElement.dataset['theme'];
  });

  afterEach(() => {
    globalThis.matchMedia = original;
  });

  it('follows the device until the visitor chooses', () => {
    const change = device(true);
    const theme = TestBed.inject(Theme);
    expect([theme.choice(), theme.shown()]).toEqual(['auto', 'dark']);
    expect(document.documentElement.dataset['theme']).toBeUndefined();
    change(false);
    expect(theme.shown()).toBe('light');
  });

  it('turns dark on the first click on a light device, and back on the next', () => {
    device(false);
    const theme = TestBed.inject(Theme);
    theme.toggle();
    expect(theme.shown()).toBe('dark');
    expect(document.documentElement.dataset['theme']).toBe('dark');
    expect(localStorage.getItem('theme')).toBe('dark');
    theme.toggle();
    expect([theme.choice(), theme.shown()]).toEqual(['auto', 'light']); // following the device again
    expect(document.documentElement.dataset['theme']).toBeUndefined();
    expect(localStorage.getItem('theme')).toBeNull();
  });

  it('turns light on the first click on a dark device', () => {
    device(true);
    const theme = TestBed.inject(Theme);
    theme.toggle();
    expect(theme.shown()).toBe('light');
    expect(document.documentElement.dataset['theme']).toBe('light');
  });

  it('changes on the first click from a saved choice, even one matching the device', () => {
    localStorage.setItem('theme', 'light');
    device(false);
    const theme = TestBed.inject(Theme);
    expect(document.documentElement.dataset['theme']).toBe('light');
    theme.toggle();
    expect(theme.shown()).toBe('dark');
  });

  it("works where the device's setting can't be read", () => {
    globalThis.matchMedia = undefined as unknown as typeof matchMedia;
    const theme = TestBed.inject(Theme);
    theme.toggle();
    expect(theme.shown()).toBe('dark');
  });
});
