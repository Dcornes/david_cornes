import { afterNextRender, Component, effect, ElementRef, inject, OnDestroy, viewChild } from '@angular/core';
import { Theme } from '../theme';
import type { MountainColours } from './mountain-scene';

const COLOURS: Record<'light' | 'dark', MountainColours> = {
  light: { snow: '#ffffff', rock: '#9fb2bd', forest: '#5f8a80' },
  dark: { snow: '#d6e2e8', rock: '#3d5764', forest: '#24463f' },
};

/** Whether to draw it: a wide enough screen, WebGL, and no data saver. */
export function shouldDraw(width: number, webgl: boolean, saveData: boolean): boolean {
  return width >= 768 && webgl && !saveData;
}

/**
 * A slowly turning 3D mountain range behind the home page's header (Three.js, loaded only when
 * it's drawn). Purely decorative: hidden from screen readers, and left out on phones, without
 * WebGL or with a data saver on. With reduced motion it's drawn still.
 */
@Component({
  selector: 'app-hero-mountains',
  template: `<div #host class="host" aria-hidden="true"></div>`,
  styles: `
    :host {
      position: absolute;
      inset: 0;
      z-index: -1;
      pointer-events: none;
    }

    .host {
      position: absolute;
      inset: 0 0 0 30%;
      opacity: 0;
      transition: opacity 1.2s ease;
      /* Fades out to the left, so the name stays clear. */
      mask-image: linear-gradient(to right, transparent, #000 35%), linear-gradient(to top, transparent, #000 30%);
      mask-composite: intersect;
    }

    .host.shown {
      opacity: 1;
    }
  `,
})
export class HeroMountains implements OnDestroy {
  private readonly host = viewChild.required<ElementRef<HTMLElement>>('host');
  private readonly theme = inject(Theme);
  private scene: { recolour(c: MountainColours): void; dispose(): void } | null = null;
  private destroyed = false;

  constructor() {
    afterNextRender(() => void this.draw());
    effect(() => {
      const colours = COLOURS[this.theme.shown()];
      this.scene?.recolour(colours);
    });
  }

  private async draw(): Promise<void> {
    const saveData = !!(navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData;
    let webgl = false;
    try {
      webgl = !!document.createElement('canvas').getContext('webgl2');
    } catch {
      webgl = false;
    }
    if (!shouldDraw(window.innerWidth, webgl, saveData)) return;
    const { createMountains } = await import('./mountain-scene');
    if (this.destroyed) return;
    const host = this.host().nativeElement;
    try {
      this.scene = createMountains(host, COLOURS[this.theme.shown()], matchMedia('(prefers-reduced-motion: reduce)').matches);
      requestAnimationFrame(() => host.classList.add('shown'));
    } catch {
      // No WebGL after all: the header stays plain.
    }
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.scene?.dispose();
  }
}
