import { Component } from '@angular/core';

/**
 * The credit OpenStreetMap's licence (ODbL) asks for, wherever its data is shown: the lift lines
 * and runs on the maps, and the runs my GPS tracks are matched to. Inline, to sit in a sentence.
 */
@Component({
  selector: 'app-osm-credit',
  template: `Map data ©
    <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>
    <span> contributors</span>`,
  styles: `
    :host { display: inline; }
    a { color: inherit; text-decoration: underline; }
  `,
})
export class OsmCredit {}
