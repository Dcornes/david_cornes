import { computed, signal } from '@angular/core';

/**
 * Which rows of a grouped table are open: all of them or none (Expand all / Collapse all), with any
 * row opened or closed on its own on top of that. New rows follow the last Expand or Collapse all.
 */
export class Expansion<K> {
  private readonly allOpen = signal(true);
  /** Rows set apart from allOpen. */
  private readonly flipped = signal<ReadonlySet<K>>(new Set());
  /** Whether every row is open / closed (nothing set apart). */
  readonly expanded = computed(() => this.allOpen() && !this.flipped().size);
  readonly collapsed = computed(() => !this.allOpen() && !this.flipped().size);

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
    this.allOpen.set(true);
    this.flipped.set(new Set());
  }

  collapseAll(): void {
    this.allOpen.set(false);
    this.flipped.set(new Set());
  }
}
