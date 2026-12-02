import { Random, SimulatedMarkets } from '../shared/markets/simulation';
import type { GameInfo } from './predictions-page';

/** Made-up platforms, fee rates, teams and games for the prediction page's simulated mode: none are real. */
export const SIMULATED_PLATFORMS = ['Platform A', 'Platform B'];
export const SIMULATED_RATES = { 'Platform A': 0.06, 'Platform B': 0.04 };

const GAMES: { id: string; away: string; home: string; start: number }[] = [
  { id: 'sim-1', away: 'Harbor City Herons', home: 'Pine Valley Pikes', start: 0.55 },
  { id: 'sim-2', away: 'Granite Falls Marmots', home: 'Coral Bay Cormorants', start: 0.38 },
  { id: 'sim-3', away: 'Silver Lake Lanterns', home: 'Ember Ridge Ibexes', start: 0.67 },
];

/** "Harbor City Herons" -> "Herons". */
const nickname = (team: string) => team.split(' ').at(-1)!;

export const SIMULATED_GAMES: GameInfo[] = GAMES.map(({ id, away, home }) => ({
  id,
  title: `${away} at ${home}`,
  start: null,
  symbol: `${nickname(away)} win`,
  teams: [
    { code: nickname(away).slice(0, 3).toUpperCase(), name: away },
    { code: nickname(home).slice(0, 3).toUpperCase(), name: home },
  ],
  links: {},
  fees: SIMULATED_RATES,
}));

export function simulatedGames(random?: Random): SimulatedMarkets {
  return new SimulatedMarkets(
    {
      venues: SIMULATED_PLATFORMS,
      instruments: GAMES.map(({ away, start }) => ({
        symbol: `${nickname(away)} win`,
        start,
        tick: 0.01,
        decimals: 2,
        volatility: 0.12,
        min: 0.01,
        max: 0.99,
      })),
      spreadTicks: [1, 3],
      offsetTicks: 0.9,
      sizes: [50, 25_000],
      sizeDecimals: 0,
      events: { games: SIMULATED_GAMES },
    },
    random,
  );
}
