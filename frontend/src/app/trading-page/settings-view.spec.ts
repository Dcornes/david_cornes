import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { TradingOptions } from '../predictions-page/paper';
import { SettingsView } from './settings-view';

describe('SettingsView', () => {
  const options: TradingOptions = { paper_delay_on: false, paper_delay_ms: 250, cushion_cents: null, cushion_default: 2 };

  function render(o: TradingOptions = options) {
    const fixture = TestBed.createComponent(SettingsView);
    fixture.componentRef.setInput('options', o);
    fixture.detectChanges();
    return fixture;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('shows paper latency and the live cushion, with its default when none is set', () => {
    const text = (render().nativeElement as HTMLElement).textContent ?? '';
    expect(text).toContain('Paper latency');
    expect(text).toContain('Now 2¢ a leg (the default)');
    expect(text).not.toContain('Now 1.5¢');
    expect((render({ ...options, cushion_cents: 1.5 }).nativeElement as HTMLElement).textContent).toContain('Now 1.5¢ a leg.');
  });

  it('saves a change with the other settings as they are', async () => {
    const state = { orders: [], fills: [] };
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, cushion_cents: 3 });
    const emitted: unknown[] = [];
    fixture.componentInstance.changed.subscribe((s) => emitted.push(s));
    const box = (fixture.nativeElement as HTMLElement).querySelector('input[role=switch]') as HTMLInputElement;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(fetchMock).toHaveBeenCalledWith('/api/predictions/trading/options', expect.objectContaining({ method: 'PUT' }));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ paper_delay_on: true, paper_delay_ms: 250, cushion_cents: 3 });
    expect(emitted).toEqual([state]);
  });

  it('puts a control back if the server refuses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 422, json: () => Promise.resolve({ detail: 'the cushion must be 0 to 10 cents' }) }));
    const fixture = render();
    const field = (fixture.nativeElement as HTMLElement).querySelectorAll('input[type=number]')[1] as HTMLInputElement;
    field.value = '12';
    field.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    fixture.detectChanges();
    expect(field.value).toBe('');
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('the cushion must be 0 to 10 cents');
  });
});
