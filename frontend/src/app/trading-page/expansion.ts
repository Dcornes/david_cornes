import { computed, signal } from '@angular/core';

/**
 * Which rows of a grouped table are open: all of them or none (Expand all / Collapse all), with any
 * row opened or closed on its own on top of that. New rows follow the last Expand or Collapse all.
 */
export class Expansion<K> {
  private readonly allOpen: ReturnType<typeof signal<boolean>>;
  /** Rows set apart from allOpen. */
  private readonly flipped = signal<ReadonlySet<K>>(new Set());
  /** Whether every row is open / closed (nothing set apart). */
  readonly expanded = computed(() => this.allOpen() && !this.flipped().size);
  readonly collapsed = computed(() => !this.allOpen() && !this.flipped().size);

  /**
   * @param open whether rows start open
   * @param storageKey if given, the last Expand all / Collapse all is kept in localStorage under it
   *   (and wins over `open`)
   */
  constructor(open = true, private readonly storageKey?: string) {
    const saved = storageKey ? readSaved(storageKey) : null;
    this.allOpen = signal(saved ?? open);
  }

  isOpen(key: K): boolean {
    return this.allOpen() !== this.flipped().has(key);
  }

  toggle(key: K): void {
    const next = new Set(this.flipped());
    if (!next.delete(key)) {
      next.add(key);
    }
    this.flipped.set(next);
  }

  open(key: K): void {
    if (!this.isOpen(key)) {
      this.toggle(key);
    }
  }

  expandAll(): void {
    this.setAll(true);
  }

  collapseAll(): void {
    this.setAll(false);
  }

  private setAll(open: boolean): void {
    this.allOpen.set(open);
    this.flipped.set(new Set());
    if (this.storageKey) {
      try {
        localStorage.setItem(this.storageKey, open ? 'open' : 'closed');
      } catch {
        // storage unavailable: kept for this visit only
      }
    }
  }
}

function readSaved(key: string): boolean | null {
  try {
    const value = localStorage.getItem(key);
    return value === 'open' ? true : value === 'closed' ? false : null;
  } catch {
    return null;
  }
}
