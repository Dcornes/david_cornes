import { computed, Injectable, signal } from '@angular/core';

/** auto: follow the device's light/dark setting; light or dark: the visitor's own choice. */
export type ThemeChoice = 'auto' | 'light' | 'dark';

const KEY = 'theme'; // also read by the script in index.html, so the page draws in the right theme

/**
 * The visitor's light/dark choice. "auto" leaves it to the device (prefers-color-scheme); light
 * or dark sets data-theme on <html>, which the colour tokens in styles.css follow. Remembered in
 * this browser only.
 */
@Injectable({ providedIn: 'root' })
export class Theme {
  readonly choice = signal<ThemeChoice>(load());
  /** The device's own setting (light where that can't be read). */
  private readonly device = signal<'light' | 'dark'>('light');
  /** What the page looks like now. */
  readonly shown = computed(() => {
    const choice = this.choice();
    return choice === 'auto' ? this.device() : choice;
  });

  constructor() {
    apply(this.choice());
    const dark = globalThis.matchMedia?.('(prefers-color-scheme: dark)');
    if (dark) {
      this.device.set(dark.matches ? 'dark' : 'light');
      dark.addEventListener('change', (event) => this.device.set(event.matches ? 'dark' : 'light'));
    }
  }

  /** Switch between light and dark, so every click changes the page. Back on the device's own
   *  setting, the page follows the device again. */
  toggle(): void {
    const wanted = this.shown() === 'dark' ? 'light' : 'dark';
    this.set(wanted === this.device() ? 'auto' : wanted);
  }

  set(choice: ThemeChoice): void {
    this.choice.set(choice);
    apply(choice);
    try {
      if (choice === 'auto') {
        localStorage.removeItem(KEY);
      } else {
        localStorage.setItem(KEY, choice);
      }
    } catch {
      // Storage can be unavailable (private mode, blocked); the choice lasts for this visit.
    }
  }
}

function load(): ThemeChoice {
  try {
    const saved = localStorage.getItem(KEY);
    return saved === 'light' || saved === 'dark' ? saved : 'auto';
  } catch {
    return 'auto';
  }
}

function apply(choice: ThemeChoice): void {
  const root = document.documentElement;
  if (choice === 'auto') {
    delete root.dataset['theme'];
  } else {
    root.dataset['theme'] = choice;
  }
}
