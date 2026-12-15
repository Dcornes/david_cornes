import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, inject, signal } from '@angular/core';
import { TimeZonePipe } from '../shared/time-zone.pipe';

/** A recording (trading/trading/recorder.py): a game's winner markets, or a Bitcoin group's markets one after another. */
export interface Recording {
  id: number;
  kind: 'game' | 'btc';
  kalshi_id: string | null;
  polymarket_id: string | null;
  label: string | null;
  start_at: string | null;
  created_at: string;
  stopped_at: string | null;
  ended_at: string | null;
  /** "recording", "starts <time>", "not found yet", "waiting for its next market", "done" or "stopped". */
  status: string;
  rows: number;
  /** Added by the recorder for a group recorded automatically, not by a Record button. */
  auto?: boolean;
  last_at: string | null;
  markets: string[];
}

/** An event the tab offers to record: a game starting in the next 2 days (or under way), or a Bitcoin group. */
export interface UpcomingEvent {
  kind: 'game' | 'btc';
  group: string;
  group_name: string;
  kalshi: string;
  polymarket: string | null;
  title: string;
  start: string | null;
  recording: { id: number; status: string; auto?: boolean } | null;
}

/** A group of games and whether each of its games is recorded automatically. */
export interface AutoGroup {
  group: string;
  name: string;
  on: boolean;
}

export interface RecorderState {
  recordings: Recording[];
  upcoming: UpcomingEvent[];
  auto?: AutoGroup[];
  auto_lead_minutes?: number;
}

const REFRESH_MS = 10_000;

/** A column the recordings can be ordered by. */
export type RecordingSort = 'what' | 'status' | 'markets' | 'rows' | 'last' | 'added';

/** The columns, each with its heading and what it orders by. */
export const RECORDING_COLUMNS: { key: RecordingSort; label: string; value: (r: Recording) => string | number }[] = [
  { key: 'what', label: 'What', value: (r) => (r.label || r.kalshi_id || r.polymarket_id || '').toLowerCase() },
  { key: 'status', label: 'Status', value: (r) => r.status },
  { key: 'markets', label: 'Markets now', value: (r) => r.markets.length },
  { key: 'rows', label: 'Rows saved', value: (r) => r.rows },
  { key: 'last', label: 'Last saved', value: (r) => r.last_at ?? '' },
  { key: 'added', label: 'Added', value: (r) => r.created_at },
];

/** The recordings ordered by a column (ties: newest added first); those never saved to (no time) last either way for times. */
export function sortRecordings(list: Recording[], key: RecordingSort, descending: boolean): Recording[] {
  const column = RECORDING_COLUMNS.find((c) => c.key === key) ?? RECORDING_COLUMNS[5];
  return [...list].sort((a, b) => {
    const x = column.value(a), y = column.value(b);
    if (x === '' && y !== '') return 1;
    if (y === '' && x !== '') return -1;
    const order = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y));
    return (descending ? -order : order) || b.id - a.id;
  });
}
const URL = '/api/predictions/trading/recordings';

/** "starts 2026-12-14T18:00:00+00:00" → "starts Dec 14, 12:00 PM" (local time); other statuses as they are. */
export function statusText(status: string): string {
  const m = /^starts (.+)$/.exec(status);
  if (!m) {
    return status;
  }
  const when = new Date(m[1]);
  return isNaN(when.getTime()) ? status
    : `starts ${when.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })}`;
}

/**
 * The recorder tab: order books saved for backtesting (book_history). Lists the games coming up in the next
 * 2 days (and under way) by instrument group, and Bitcoin's groups, each with a Record button; and the
 * recordings, with what each is doing and a Stop button.
 */
@Component({
  selector: 'app-recorder-view',
  imports: [DatePipe, DecimalPipe, TimeZonePipe],
  template: `
    <div class="recorder">
      @if (error()) {
        <p class="error" role="alert">{{ error() }}</p>
      }
      <section aria-labelledby="auto-title">
        <h3 id="auto-title">Record automatically</h3>
        <p class="muted">Every game of a ticked group is recorded from {{ state()?.auto_lead_minutes ?? 60 }} minutes before its start until it's over
          (its markets gone for 5 minutes, or 6 hours past its start). A game stopped by hand isn't started again; after a restart, a game under way is recorded from then on.</p>
        <div class="auto">
          @for (a of state()?.auto ?? []; track a.group) {
            <label><input type="checkbox" [checked]="a.on" [disabled]="busy()" (change)="setAuto(a, $any($event.target).checked)" /> {{ a.name }}</label>
          }
        </div>
      </section>
      <section aria-labelledby="recordings-title">
        <h3 id="recordings-title">Recordings</h3>
        @if (recordings().length) {
          <table class="list">
            <thead><tr>
              @for (c of columns; track c.key) {
                <th scope="col" [attr.aria-sort]="sortKey() === c.key ? (descending() ? 'descending' : 'ascending') : null">
                  <button type="button" class="sort" [class.sorted]="sortKey() === c.key" (click)="sortBy(c.key)"
                          [attr.aria-label]="'Order by ' + c.label">{{ c.label }}<span class="arrow" aria-hidden="true">{{ sortKey() === c.key ? (descending() ? '▼' : '▲') : '' }}</span></button>
                </th>
              }
              <th scope="col"></th>
            </tr></thead>
            <tbody>
              @for (r of recordings(); track r.id) {
                <tr [class.finished]="!!(r.stopped_at || r.ended_at)">
                  <td>{{ r.label || r.kalshi_id || r.polymarket_id }}@if (r.auto) { <span class="tag">auto</span> }</td>
                  <td [class.on]="r.status === 'recording'" [class.warn]="r.status === 'ended, nothing recorded'">{{ status(r.status) }}</td>
                  <td [title]="r.markets.join(', ')">{{ r.markets.length }}</td>
                  <td>{{ r.rows | number }}</td>
                  <td>{{ r.last_at ? (r.last_at | date: 'MMM d, h:mm:ss a') + ' ' + (r.last_at | timeZone) : '–' }}</td>
                  <td class="when">{{ (r.created_at | date: 'MMM d, h:mm a') + ' ' + (r.created_at | timeZone) }}</td>
                  <td>
                    @if (!r.stopped_at && !r.ended_at) {
                      <button type="button" class="stop" [disabled]="busy()" (click)="stop(r)" [attr.aria-label]="'Stop recording ' + (r.label || r.kalshi_id)">Stop</button>
                    }
                  </td>
                </tr>
              }
            </tbody>
          </table>
        } @else {
          <p class="muted">Nothing recorded yet: pick an event below.</p>
        }
      </section>

      <section aria-labelledby="upcoming-title">
        <h3 id="upcoming-title">Events in the next 2 days</h3>
        <p class="muted">A game's winner markets (and the draw, in soccer) are recorded on both platforms from its start until it's over;
          a Bitcoin group, each of its markets as it opens, until stopped. Only changes are saved: each best price at once, its size at most
          20 times a second, deeper levels once a second; with Bitcoin's spot price beside Bitcoin's, and each game's score and play beside a game's.</p>
        @for (g of grouped(); track g.group) {
          <h4>{{ g.name }}</h4>
          <table class="list">
            <tbody>
              @for (e of g.events; track e.kind + e.kalshi) {
                <tr>
                  <td>{{ e.title }}</td>
                  <td class="when">{{ e.start ? (e.start | date: 'EEE MMM d, h:mm a') + ' ' + (e.start | timeZone) : '' }}</td>
                  <td class="act">
                    @if (e.recording) {
                      <span class="on">{{ status(e.recording.status) }}</span>
                      <button type="button" class="stop" [disabled]="busy()" (click)="stopId(e.recording.id)" [attr.aria-label]="'Stop recording ' + e.title">Stop</button>
                    } @else {
                      <button type="button" class="record" [disabled]="busy()" (click)="record(e)" [attr.aria-label]="'Record ' + e.title">Record</button>
                    }
                  </td>
                </tr>
              }
            </tbody>
          </table>
        } @empty {
          <p class="muted">{{ loaded() ? 'No events listed in the next 2 days.' : 'Loading…' }}</p>
        }
      </section>
    </div>
  `,
  styles: `
    .recorder { display: grid; gap: 1.2rem; padding: 0.5rem 0; }
    h3 { margin: 0 0 0.4rem; font-size: 0.95rem; }
    h4 { margin: 0.8rem 0 0.2rem; font-size: 0.82rem; color: var(--muted); }
    table.list { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
    table.list th, table.list td { padding: 0.25rem 0.5rem; text-align: left; border-bottom: 1px solid var(--outline); }
    table.list td.when { white-space: nowrap; color: var(--muted); width: 12rem; }
    table.list td.act { white-space: nowrap; width: 14rem; text-align: right; }
    tr.finished td { color: var(--muted); }
    .on { color: var(--accent); font-weight: 600; margin-right: 0.5rem; }
    .auto { display: flex; flex-wrap: wrap; gap: 0.4rem 1.2rem; font-size: 0.8rem; }
    .auto label { display: inline-flex; align-items: center; gap: 0.3rem; cursor: pointer; }
    .tag { font-size: 0.68rem; color: var(--muted); border: 1px solid var(--outline); border-radius: 4px; padding: 0 0.3rem; margin-left: 0.4rem; }
    .muted { color: var(--muted); font-size: 0.78rem; margin: 0.2rem 0; }
    .error { color: var(--warn); }
    button.sort { font: inherit; font-weight: 600; background: none; border: 0; padding: 0; cursor: pointer; color: inherit; white-space: nowrap; }
    button.sort.sorted { color: var(--accent); }
    .arrow { font-size: 0.65rem; margin-left: 0.25rem; }
    td.warn { color: var(--warn); }
    button.record, button.stop { font: inherit; font-size: 0.75rem; padding: 0.15rem 0.6rem; cursor: pointer; }
  `,
})
export class RecorderView {
  protected readonly state = signal<RecorderState | null>(null);
  protected readonly loaded = computed(() => this.state() !== null);
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  protected readonly columns = RECORDING_COLUMNS;
  protected readonly sortKey = signal<RecordingSort>('added');
  protected readonly descending = signal(true);
  protected readonly recordings = computed(() => sortRecordings(this.state()?.recordings ?? [], this.sortKey(), this.descending()));
  /** The upcoming events by instrument group, in the server's order. */
  protected readonly grouped = computed(() => {
    const groups: { group: string; name: string; events: UpcomingEvent[] }[] = [];
    for (const e of this.state()?.upcoming ?? []) {
      let g = groups.find((x) => x.group === e.group);
      if (!g) {
        g = { group: e.group, name: e.group_name, events: [] };
        groups.push(g);
      }
      g.events.push(e);
    }
    return groups;
  });
  protected readonly status = statusText;

  constructor() {
    void this.load();
    const timer = setInterval(() => void this.load(), REFRESH_MS);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  protected async load(): Promise<void> {
    try {
      const response = await fetch(URL);
      if (response.ok) {
        this.state.set(await response.json());
      }
    } catch {
      // the next refresh tries again
    }
  }

  /** Order by a column; again, the other way. Numbers and times start biggest/newest first, names A to Z. */
  protected sortBy(key: RecordingSort): void {
    if (this.sortKey() === key) {
      this.descending.update((d) => !d);
    } else {
      this.sortKey.set(key);
      this.descending.set(key !== 'what' && key !== 'status');
    }
  }

  protected record(e: UpcomingEvent): Promise<void> {
    return this.send(URL, { kind: e.kind, kalshi: e.kalshi, polymarket: e.polymarket });
  }

  protected setAuto(a: AutoGroup, on: boolean): Promise<void> {
    return this.send(`${URL}/auto`, { group: a.group, on });
  }

  protected stop(r: Recording): Promise<void> {
    return this.stopId(r.id);
  }

  protected stopId(id: number): Promise<void> {
    return this.send(`${URL}/${id}/stop`, null);
  }

  private async send(url: string, body: unknown): Promise<void> {
    this.busy.set(true);
    this.error.set('');
    try {
      const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body == null ? undefined : JSON.stringify(body) });
      const json = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.error.set(typeof json.detail === 'string' ? json.detail : `Couldn't do that (HTTP ${response.status})`);
        return;
      }
      this.state.set(json);
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }
}
