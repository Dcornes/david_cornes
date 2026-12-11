import { Component, input, output, signal } from '@angular/core';
import { PaperState, TradingOptions } from '../predictions-page/paper';

/** The server's limits (backend/app/auto_trader.py MAX_DELAY_MS, live_orders.py MAX_CUSHION_CENTS). */
export const MAX_LATENCY_MS = 5000;
export const MAX_CUSHION_CENTS = 10;

/** The trading screen's settings tab: paper latency and the live cushion, kept on the server (so they apply to the auto
 * trader too, and last across restarts). Each change is saved at once. */
@Component({
  selector: 'app-settings-view',
  template: `
    <div class="settings-tab">
      @if (options(); as o) {
        @if (!live()) {
        <section class="setting" aria-labelledby="latency-title">
          <h2 id="latency-title">Paper latency</h2>
          <p class="muted">
            New paper orders (yours and the auto trader’s) reach the paper book this much later, and fill against the prices
            then, as a real order reaches an exchange. Slippage is measured from the price when it was sent. Live orders are
            never held back: they have real latency, and turning live trading on switches this off.
          </p>
          <div class="controls">
            <label class="switch" [class.on]="o.paper_delay_on">
              <input #latencyBox type="checkbox" role="switch" [checked]="o.paper_delay_on" [disabled]="saving()"
                (change)="save({ paper_delay_on: latencyBox.checked }, latencyBox, 'paper_delay_on')" />
              {{ o.paper_delay_on ? 'On' : 'Off' }}
            </label>
            <label>Delay
              <input #msBox type="number" class="num" min="0" [max]="maxLatency" step="50" [value]="o.paper_delay_ms" [disabled]="saving()"
                (change)="save({ paper_delay_ms: +msBox.value }, msBox, 'paper_delay_ms')" /> ms
            </label>
            <span class="muted">0 to {{ maxLatency }} ms. Around 100–300 ms is typical from a home connection.</span>
          </div>
        </section>
        } @else {
        <section class="setting" aria-labelledby="cushion-title">
          <h2 id="cushion-title">Live cushion</h2>
          <p class="muted">
            When a live order fills, each leg goes to its platform as an immediate-or-cancel limit order at the price seen, plus
            this cushion: a buy may fill up to this much dearer, a sell this much cheaper. Whatever can’t fill within it at
            once is cancelled. Both legs together can cost up to twice this on the spread.
          </p>
          <div class="controls">
            <label>Cushion
              <input #cushionBox type="number" class="num" min="0" [max]="maxCushion" step="0.5"
                [value]="o.cushion_cents ?? ''" [placeholder]="o.cushion_default" [disabled]="saving()"
                (change)="save({ cushion_cents: cushionBox.value === '' ? null : +cushionBox.value }, cushionBox, 'cushion_cents')" /> ¢
            </label>
            <span class="muted">
              Now {{ o.cushion_cents ?? o.cushion_default }}¢ a leg{{ o.cushion_cents == null ? ' (the default)' : '' }}.
              0 to {{ maxCushion }}¢; leave it empty for the default ({{ o.cushion_default }}¢).
            </span>
          </div>
        </section>
        }
        <p class="muted">{{ live() ? 'Live mode: paper latency is set in paper mode.' : 'Paper mode: the live cushion is set in live mode.' }}</p>
        @if (error()) {
          <p class="error" role="alert">{{ error() }}</p>
        }
      } @else {
        <p class="muted">Loading the settings…</p>
      }
    </div>
  `,
  styles: `
    .settings-tab { display: grid; gap: 1rem; max-width: 52rem; padding: 0.5rem 0; }
    .setting { border: 1px solid var(--line); border-radius: 8px; padding: 0.9rem 1rem; }
    h2 { margin: 0 0 0.3rem; font-size: 1rem; }
    p { margin: 0 0 0.7rem; font-size: 0.85rem; line-height: 1.45; }
    .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.6rem 1rem; font-size: 0.85rem; }
    .controls .muted { font-size: 0.78rem; }
    .num { width: 5rem; padding: 0.15rem 0.35rem; font: inherit; }
    .switch { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.2rem 0.7rem; border: 1px solid var(--line); border-radius: 999px; font-weight: 600; }
    .switch.on { border-color: var(--accent); color: var(--accent); }
    .error { color: var(--down); }
  `,
})
export class SettingsView {
  readonly options = input<TradingOptions | null>(null);
  /** Live mode shows the live cushion; paper mode, the paper latency. */
  readonly live = input(false);
  /** The server's new state once a change is saved. */
  readonly changed = output<PaperState>();

  protected readonly maxLatency = MAX_LATENCY_MS;
  protected readonly maxCushion = MAX_CUSHION_CENTS;
  protected readonly saving = signal(false);
  protected readonly error = signal('');

  /** Save a change (the rest as they are). On failure, put its control (`control`, showing `key`) back as it was. */
  protected async save(change: Partial<TradingOptions>, control: HTMLInputElement, key: keyof TradingOptions): Promise<void> {
    const current = this.options();
    if (!current) {
      return;
    }
    const next = { ...current, ...change };
    this.error.set('');
    this.saving.set(true);
    try {
      const response = await fetch('/api/predictions/trading/options', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ paper_delay_on: next.paper_delay_on, paper_delay_ms: next.paper_delay_ms, cushion_cents: next.cushion_cents }),
      });
      if (response.ok) {
        this.changed.emit(await response.json());
        return;
      }
      const body = await response.json().catch(() => ({}));
      this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't save the setting (HTTP ${response.status})`);
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.saving.set(false);
    }
    if (key === 'paper_delay_on') {
      control.checked = current.paper_delay_on;
    } else {
      control.value = String(current[key] ?? '');
    }
  }
}
