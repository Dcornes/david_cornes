import { Component, computed, input } from '@angular/core';

/** A freely licensed photo (Wikimedia Commons), and who to credit for it. */
export interface ResortPhoto {
  src: string;
  page: string; // its Commons page
  author: string;
  license: string; // e.g. 'CC BY-SA 4.0', or 'Public domain'
}

/** The deed for a Creative Commons licence named like 'CC BY-SA 4.0' (null for anything else). */
export function licenseUrl(license: string): string | null {
  const m = /^CC (BY(?:-SA|-NC|-ND|-NC-SA|-NC-ND)?) (\d\.\d)$/.exec(license.trim());
  return m ? `https://creativecommons.org/licenses/${m[1].toLowerCase()}/${m[2]}/` : null;
}

/**
 * The credit Creative Commons licences ask for, shown wherever a photo is: the author, linked
 * to the photo's source page, and the licence, linked to its deed.
 */
@Component({
  selector: 'app-photo-credit',
  template: `Photo:
    <a [href]="photo().page" target="_blank" rel="noopener">{{ photo().author }}</a>,
    @if (license(); as url) {
      <a [href]="url" target="_blank" rel="noopener license">{{ photo().license }}</a>
    } @else {
      {{ photo().license }}
    }
    <span class="via"> via Wikimedia Commons</span>`,
  styles: `
    :host { display: block; font-size: 0.625rem; line-height: 1.3; color: var(--muted); overflow-wrap: anywhere; }
    a { color: inherit; }
    a:hover { text-decoration: underline; }
  `,
})
export class PhotoCredit {
  readonly photo = input.required<ResortPhoto>();
  protected readonly license = computed(() => licenseUrl(this.photo().license));
}
