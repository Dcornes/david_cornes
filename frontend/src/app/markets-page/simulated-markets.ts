import { Random, SimulatedMarkets } from '../shared/markets/simulation';

/** Made-up exchanges and assets for the markets page's simulated mode: none are real. */
export const SIMULATED_EXCHANGES = ['Exchange A', 'Exchange B', 'Exchange C'];

export function simulatedMarkets(random?: Random): SimulatedMarkets {
  return new SimulatedMarkets(
    {
      venues: SIMULATED_EXCHANGES,
      instruments: [
        { symbol: 'AAA-USD', start: 1250, tick: 0.01, decimals: 2, volatility: 6 },
        { symbol: 'BBB-USD', start: 42.5, tick: 0.001, decimals: 3, volatility: 6 },
      ],
      spreadTicks: [4, 30],
      offsetTicks: 3,
      sizes: [0.05, 12],
      sizeDecimals: 4,
    },
    random,
  );
}
