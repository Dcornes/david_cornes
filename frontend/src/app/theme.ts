import { Injectable, signal } from '@angular/core';

/** auto: follow the device's light/dark setting; light or dark: the visitor's own choice. */
export type ThemeChoice = 'auto' | 'light' | 'dark';

const KEY = 'theme'; // also read by the script in index.html, so the page draws in the right theme
const ORDER: ThemeChoice[] = ['auto', 'light', 'dark'];

/**
 * The visitor's light/dark choice. "auto" leaves it to the device (prefers-color-scheme); light
 * or dark sets data-theme on <html>, which the colour tokens in styles.css follow. Remembered in
 * this browser only.
 */
@Injectable({ providedIn: 'root' })
export class Theme {
  readonly choice = signal<ThemeChoice>(load());

  constructor() {
    apply(this.choice());
  }

  /** Auto → light → dark → auto. */
  cycle(): void {
    this.set(next(this.choice()));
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

export function next(choice: ThemeChoice): ThemeChoice {
  return ORDER[(ORDER.indexOf(choice) + 1) % ORDER.length];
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
