/** Paper trading on the spread between Kalshi and Polymarket: shared types and helpers. */
import { MarketSnapshot } from '../shared/markets/market-stream';

/** The two spread books: buying one buys YES on its first platform and sells YES on the second. */
export const BOOKS = [
  { id: 'Kalshi-Polymarket', label: 'Kalshi − Polymarket', first: 'Kalshi', second: 'Polymarket' },
  { id: 'Polymarket-Kalshi', label: 'Polymarket − Kalshi', first: 'Polymarket', second: 'Kalshi' },
] as const;

export type BookId = (typeof BOOKS)[number]['id'];

export interface PaperOrder {
  id: number;
  symbol: string;
  book: BookId;
  side: 'buy' | 'sell';
  price: number;
  quantity: number;
  filled: number;
  status: 'open' | 'filled' | 'cancelled' | 'expired';
  placed: string;
}

export interface PaperLeg {
  platform: string;
  action: 'buy' | 'sell';
  price: number;
  /** Estimated taker fee in dollars, or null if the platform's rate wasn't known. */
  fee: number | null;
}

export interface PaperFill {
  order_id: number;
  symbol: string;
  book: BookId;
  side: 'buy' | 'sell';
  price: number;
  quantity: number;
  legs: PaperLeg[];
  fees: number;
  fees_known: boolean;
  gross_pnl: number;
  /** After fees; the two legs cancel out at settlement, so this is locked in. */
  net_pnl: number;
  /** Net P/L of every fill up to this one. */
  total_pnl: number;
  at: string;
}

/** A platform's paper account: positions are YES contracts by symbol (below zero: NO). */
export interface PaperAccount {
  start: number;
  cash: number;
  fees: number;
  positions: Record<string, number>;
}

export interface PaperState {
  orders: PaperOrder[];
  fills: PaperFill[];
  accounts: Record<string, PaperAccount>;
  total_pnl: number;
}


export interface SpreadSide {
  price: number | null;
  quantity: number | null;
}

/**
 * A spread book's bid and ask from a snapshot (as the backend works them out, app/paper_trading.py):
 * its bid is selling the first platform at its bid and buying the second at its ask; its ask is
 * buying the first at its ask and selling the second at its bid. Sizes are what both legs offer.
 */
export function spreadBook(snapshot: MarketSnapshot, first: string, second: string): { bid: SpreadSide; ask: SpreadSide } {
  const quote = (name: string) => snapshot.exchanges.find((q) => q.exchange === name);
  const a = quote(first);
  const b = quote(second);
  const side = (priceA?: string | null, sizeA?: string | null, priceB?: string | null, sizeB?: string | null): SpreadSide => {
    if (priceA == null || priceB == null || sizeA == null || sizeB == null) {
      return { price: null, quantity: null };
    }
    return { price: Math.round((Number(priceA) - Number(priceB)) * 1e6) / 1e6, quantity: Math.min(Number(sizeA), Number(sizeB)) };
  };
  return {
    bid: side(a?.bid, a?.bid_quantity, b?.ask, b?.ask_quantity),
    ask: side(a?.ask, a?.ask_quantity, b?.bid, b?.bid_quantity),
  };
}

/** Dollars as signed cents, e.g. -0.035 -> "−3.5¢", 0.02 -> "+2¢". */
export function signedCents(dollars: number | null | undefined): string {
  if (dollars == null) {
    return '–';
  }
  const value = Math.round(dollars * 1000) / 10;
  const text = Number.isInteger(value) ? String(Math.abs(value)) : Math.abs(value).toFixed(1);
  return `${value < 0 ? '−' : value > 0 ? '+' : ''}${text}¢`;
}

