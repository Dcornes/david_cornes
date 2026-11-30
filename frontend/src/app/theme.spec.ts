import { TestBed } from '@angular/core/testing';
import { next, Theme } from './theme';

describe('Theme', () => {
  beforeEach(() => {
    localStorage.clear();
    delete document.documentElement.dataset['theme'];
  });

  it('follows the device until the visitor chooses', () => {
    const theme = TestBed.inject(Theme);
    expect(theme.choice()).toBe('auto');
    expect(document.documentElement.dataset['theme']).toBeUndefined();
  });

  it('cycles auto, light, dark and back, setting data-theme and remembering it', () => {
    const theme = TestBed.inject(Theme);
    theme.cycle();
    expect(theme.choice()).toBe('light');
    expect(document.documentElement.dataset['theme']).toBe('light');
    expect(localStorage.getItem('theme')).toBe('light');
    theme.cycle();
    expect(document.documentElement.dataset['theme']).toBe('dark');
    theme.cycle();
    expect(theme.choice()).toBe('auto');
    expect(document.documentElement.dataset['theme']).toBeUndefined();
    expect(localStorage.getItem('theme')).toBeNull();
  });

  it('starts from the saved choice', () => {
    localStorage.setItem('theme', 'dark');
    expect(TestBed.inject(Theme).choice()).toBe('dark');
    expect(document.documentElement.dataset['theme']).toBe('dark');
  });

  it('orders the choices', () => {
    expect([next('auto'), next('light'), next('dark')]).toEqual(['light', 'dark', 'auto']);
  });
});
