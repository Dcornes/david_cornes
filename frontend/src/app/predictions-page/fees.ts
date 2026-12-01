import { BestPrice, HistoryPoint } from '../shared/markets/market-stream';

/** Each platform's taker fee rate, or null if it isn't known. */
export type TakerRates = Record<string, number | null>;

/** A taker's estimated fee per contract, in dollars: highest at 50¢ and the same at 30¢ as at 70¢. */
export function takerFee(price: number, rate: number): number {
  return rate * price * (1 - price);
}

/**
 * What's left per contract (in dollars, negative for a loss) when selling at one platform's bid and
 * buying at another's ask, after both estimated taker fees. Null if either rate isn't known.
 */
export function afterFees(
  bid: number,
  bidRate: number | null | undefined,
  ask: number,
  askRate: number | null | undefined,
): number | null {
  if (bidRate == null || askRate == null) {
    return null;
  }
  return bid - ask - takerFee(bid, bidRate) - takerFee(ask, askRate);
}

/**
 * A chart point after fees: what selling at its best bid would bring in and what buying at its best
 * ask would cost, each with its own platform's fee. These are the same two trades as without fees
 * (when platforms tie, the one with the lower fee), so when they're crossed they're on different
 * platforms, and ask minus bid is below zero only if the crossing more than covers both fees.
 * Sides whose platform's rate isn't known are left out.
 */
export function pointAfterFees(point: HistoryPoint, rates: TakerRates): HistoryPoint {
  let bid: { venue: string; price: number; net: number | null } | null = null;
  let ask: { venue: string; price: number; net: number | null } | null = null;
  for (const [venue, [b, a]] of Object.entries(point.quotes)) {
    const rate = rates[venue];
    if (b != null) {
      const net = rate == null ? null : b - takerFee(b, rate);
      if (!bid || b > bid.price || (b === bid.price && (net ?? -Infinity) > (bid.net ?? -Infinity))) {
        bid = { venue, price: b, net };
      }
    }
    if (a != null) {
      const net = rate == null ? null : a + takerFee(a, rate);
      if (!ask || a < ask.price || (a === ask.price && (net ?? Infinity) < (ask.net ?? Infinity))) {
        ask = { venue, price: a, net };
      }
    }
  }
  const quotes: HistoryPoint['quotes'] = {};
  if (bid) {
    quotes[bid.venue] = [bid.net, null];
  }
  if (ask) {
    quotes[ask.venue] = [quotes[ask.venue]?.[0] ?? null, ask.net];
  }
  return { ...point, quotes };
}

/** The prices (in cents) in the fee schedule. A fee is the same at 10¢ as at 90¢, so half are enough. */
export const SCHEDULE_PRICES = [1, 5, 10, 20, 30, 40, 50];

/**
 * A taker's fee for one contract, e.g. "1.75¢", to a hundredth of a cent. Kalshi rounds up to that
 * for accounts held directly with it (docs.kalshi.com/getting_started/fee_rounding); Polymarket's
 * own rounding is finer, so its fee is just shown to the nearest one.
 */
export function oneContractFee(platform: string, price: number, rate: number): string {
  const hundredths = takerFee(price, rate) * 10_000;
  // (The tiny amount taken off stops float noise, like 63.00000000000001, being rounded up.)
  const rounded = platform === 'Kalshi' ? Math.ceil(hundredths - 1e-6) : Math.round(hundredths);
  return `${(rounded / 100).toFixed(2)}¢`;
}

/** What a crossing's whole tradeable amount would make (or lose, if negative), in dollars. */
export interface CrossProfit {
  /** Contracts that can be both sold at the best bid and bought at the best ask: the smaller size. */
  amount: number;
  withoutFees: number;
  /** After both estimated taker fees, or null if either platform's rate isn't known. */
  withFees: number | null;
}

/** A crossing's profit or loss, or null if either size isn't known. */
export function crossProfit(bid: BestPrice, ask: BestPrice, rates: TakerRates = {}): CrossProfit | null {
  if (bid.quantity == null || ask.quantity == null) {
    return null;
  }
  const amount = Math.min(Number(bid.quantity), Number(ask.quantity));
  const [sell, buy] = [Number(bid.price), Number(ask.price)];
  const left = afterFees(sell, rates[bid.exchange], buy, rates[ask.exchange]);
  return { amount, withoutFees: amount * (sell - buy), withFees: left === null ? null : amount * left };
}
