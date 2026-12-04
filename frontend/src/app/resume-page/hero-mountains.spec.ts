import { TestBed } from '@angular/core/testing';
import { HeroMountains, shouldDraw } from './hero-mountains';

describe('the home page mountains', () => {
  it('are only drawn on wide screens with WebGL and no data saver', () => {
    expect(shouldDraw(1280, true, false)).toBe(true);
    expect(shouldDraw(767, true, false)).toBe(false); // phones
    expect(shouldDraw(1280, false, false)).toBe(false);
    expect(shouldDraw(1280, true, true)).toBe(false);
  });

  it('are hidden from screen readers and leave the header plain without WebGL', async () => {
    const fixture = TestBed.createComponent(HeroMountains);
    fixture.detectChanges();
    await fixture.whenStable();
    const host: HTMLElement = fixture.nativeElement.querySelector('.host');
    expect(host.getAttribute('aria-hidden')).toBe('true');
    expect(host.querySelector('canvas')).toBeNull();
  });
});
