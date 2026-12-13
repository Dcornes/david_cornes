import { Component, computed, input, model } from '@angular/core';
import { INSTRUMENT_GROUPS } from './settings-view';

/** The instrument groups to pick from, with 'none' for fills whose group isn't known. */
const CHOICES = [...INSTRUMENT_GROUPS.map((g) => ({ id: g.id, name: g.name })), { id: 'none', name: 'Not known' }];

/**
 * A drop-down of instrument groups with a checkbox each, to show any several of them. Nothing
 * ticked means all of them. `counts`: how many there are in each group (shown beside it).
 */
@Component({
  selector: 'app-group-picker',
  template: `
    <details class="multi">
      <summary [attr.aria-label]="label()">{{ label() }}: {{ shown() }}</summary>
      <div class="menu" role="group" [attr.aria-label]="label()">
        @for (g of choices; track g.id) {
          <label><input type="checkbox" [checked]="selected().has(g.id)" (change)="toggle(g.id, $any($event.target).checked)" />
            {{ g.name }} ({{ counts().get(g.id) ?? 0 }})</label>
        }
        @if (selected().size) { <button type="button" class="clear" (click)="selected.set(empty)">All groups</button> }
      </div>
    </details>
  `,
  styles: `
    :host { display: inline-block; font-size: 0.75rem; color: var(--muted); }
    details.multi { position: relative; }
    details.multi summary { cursor: pointer; padding: 0.15rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); list-style: none; }
    details.multi .menu { position: absolute; z-index: 5; top: calc(100% + 2px); right: 0; display: grid; gap: 0.25rem; min-width: 12rem;
      padding: 0.5rem 0.6rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); box-shadow: 0 4px 12px rgb(0 0 0 / 0.15); }
    details.multi .menu label { white-space: nowrap; }
    button.clear { justify-self: start; margin-top: 0.15rem; font-size: inherit; }
  `,
})
export class GroupPicker {
  readonly label = input('Instrument groups');
  readonly counts = input<ReadonlyMap<string, number>>(new Map());
  /** The groups ticked; empty for all. */
  readonly selected = model<ReadonlySet<string>>(new Set());
  protected readonly choices = CHOICES;
  protected readonly empty: ReadonlySet<string> = new Set();
  protected readonly shown = computed(() => {
    const on = CHOICES.filter((g) => this.selected().has(g.id));
    return !on.length ? 'All' : on.length <= 2 ? on.map((g) => g.name).join(', ') : `${on.length} groups`;
  });

  protected toggle(id: string, on: boolean): void {
    const next = new Set(this.selected());
    if (on) {
      next.add(id);
    } else {
      next.delete(id);
    }
    this.selected.set(next);
  }
}

/** Whether a group is among those picked (none picked: all are). */
export function picked(selected: ReadonlySet<string>, group: string): boolean {
  return !selected.size || selected.has(group);
}
