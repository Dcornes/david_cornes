import { Component } from '@angular/core';

/**
 * Open-Meteo's credit. Its licence (CC BY 4.0) asks for a link next to its data wherever it's
 * shown, a link to the licence, and a note of any changes.
 */
@Component({
  selector: 'app-forecast-credit',
  styles: `
    p {
      margin: 0.25rem 0 0;
      color: var(--muted);
      font-size: 0.75rem;
      line-height: 1.5;
    }

    a {
      text-decoration: underline;
    }
  `,
  template: `
    <p>
      <a href="https://open-meteo.com/" target="_blank" rel="noopener">Weather data by Open-Meteo.com</a>
      (<a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener">CC BY 4.0</a>), changed:
      numbers are rounded, snow is added up for the 7 days, and the freezing level is each day's highest hourly one.
    </p>
  `,
})
export class ForecastCredit {}
