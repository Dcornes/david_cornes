import { BestPrice, CrossPeak, ExchangeQuote, FeedStatus, HISTORY_MS, HistoryPoint, MarketSnapshot } from './market-stream';

/**
 * Made-up prices for the markets pages' simulated mode, worked out in the browser: nothing comes
 * from (or is based on) any real exchange or market. They're shaped like the server's messages,
 * so the pages show them just like live ones.
 */

/** A number from 0 (inclusive) to 1, like Math.random. */
export type Random = () => number;

/** The same numbers every time for a seed (mulberry32), for tests. */
export function seeded(seed: number): Random {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** One made-up instrument: a pair, or a game's contract. */
export interface SimulatedInstrument {
  symbol: string;
  /** Its price to start at. */
  start: number;
  /** The smallest price step, e.g. 0.01. */
  tick: number;
  /** Decimal places its prices are shown with. */
  decimals: number;
  /** How far its price typically moves each second, in ticks. */
  volatility: number;
  /** Prices stay within these, if set (e.g. 1¢ to 99¢ for a contract). */
  min?: number;
  max?: number;
}

export interface SimulationConfig {
  /** Made-up venue names (exchanges or platforms). */
  venues: string[];
  instruments: SimulatedInstrument[];
  /** Each venue's spread between its own bid and ask, in ticks: from, to. */
  spreadTicks: [number, number];
  /** How far a venue's prices typically sit from the others', in ticks (more crossings when larger). */
  offsetTicks: number;
  /** Bid and ask sizes: from, to, and their decimal places. */
  sizes: [number, number];
  sizeDecimals: number;
  /** Named messages sent once before the first prices, e.g. the prediction page's `games`. */
  events?: Record<string, unknown>;
}

/** What a simulation sends prices to: the page's MarketStream. */
export interface SimulationTarget {
  receive(snapshot: MarketSnapshot): void;
  feeds: { set(feeds: FeedStatus[]): void };
  history: { set(history: Record<string, HistoryPoint[]>): void };
  emit(event: string, data: unknown): void;
}

export interface Simulation {
  /** Start sending prices; returns a function that stops them. */
  start(target: SimulationTarget): () => void;
}

export const STEP_MS = 1000; // a new price each second
const PAST_STEP_MS = 10_000; // the past hour, filled in when the page opens, a point every 10 s
const MOVE_CHANCE = 0.7; // how often each venue's quote changes in a step
const SPREAD_CHANCE = 0.3; // ...and its spread, when it does
const OFFSET_KEEP = 0.85; // how much of a venue's offset carries over to the next step

interface Venue {
  offset: number; // ticks from the instrument's price
  spread: number; // ticks
  bid: number; // ticks
  ask: number;
  bidSize: string;
  askSize: string;
  at: number; // when it last changed (ms)
}

interface Instrument {
  config: SimulatedInstrument;
  price: number; // ticks, not rounded
  venues: Venue[];
}

export class SimulatedMarkets implements Simulation {
  private readonly instruments: Instrument[];
  /** symbol -> crossings in the past hour, for the largest. */
  private readonly crossings = new Map<string, CrossPeak[]>();

  constructor(
    private readonly config: SimulationConfig,
    private readonly random: Random = Math.random,
  ) {
    this.instruments = config.instruments.map((instrument) => ({
      config: instrument,
      price: instrument.start / instrument.tick,
      venues: config.venues.map(() => ({ offset: 0, spread: 0, bid: 0, ask: 0, bidSize: '', askSize: '', at: 0 })),
    }));
  }

  start(target: SimulationTarget): () => void {
    const now = Date.now();
    target.history.set(this.pastHour(now));
    for (const [event, data] of Object.entries(this.config.events ?? {})) {
      target.emit(event, data);
    }
    const since = new Date(now).toISOString();
    target.feeds.set(this.config.venues.map((exchange) => ({ exchange, state: 'live', message: '', since })));
    const send = () => this.step(Date.now()).forEach((snapshot) => target.receive(snapshot));
    send();
    const timer = setInterval(send, STEP_MS);
    return () => clearInterval(timer);
  }

  /**
   * The past hour, as chart points every 10 s, ending just before `now` (its crossings count
   * toward the largest of the hour too).
   */
  pastHour(now: number): Record<string, HistoryPoint[]> {
    const history: Record<string, HistoryPoint[]> = {};
    const scale = Math.sqrt(PAST_STEP_MS / STEP_MS); // as far as 10 one-second steps would go
    for (let t = now - HISTORY_MS + PAST_STEP_MS; t < now; t += PAST_STEP_MS) {
      for (const snapshot of this.step(t, scale)) {
        const quotes: HistoryPoint['quotes'] = {};
        for (const q of snapshot.exchanges) {
          quotes[q.exchange] = [Number(q.bid), Number(q.ask)];
        }
        (history[snapshot.symbol] ??= []).push({ t, quotes });
      }
    }
    return history;
  }

  /**
   * Move every instrument's prices on to time `at`; returns their snapshots. `scale` is how many
   * seconds' worth to move (squared): over that long, every venue would have quoted again.
   */
  step(at: number, scale = 1): MarketSnapshot[] {
    return this.instruments.map((instrument) => {
      this.move(instrument, scale);
      instrument.venues.forEach((venue) => {
        if (venue.at === 0 || scale > 1 || this.random() < MOVE_CHANCE) {
          this.moveVenue(instrument, venue, at);
        }
      });
      return this.snapshot(instrument, at);
    });
  }

  private move(instrument: Instrument, scale: number): void {
    const { volatility } = instrument.config;
    const [low, high] = this.bounds(instrument.config);
    const room = this.config.spreadTicks[1] + 2 * this.config.offsetTicks;
    let price = instrument.price + this.gaussian() * volatility * scale;
    // Bounce off the bounds, leaving room for the venues' spreads and offsets.
    if (price < low + room) price = 2 * (low + room) - price;
    if (price > high - room) price = 2 * (high - room) - price;
    instrument.price = Math.min(Math.max(price, low + room), high - room);
  }

  private moveVenue(instrument: Instrument, venue: Venue, at: number): void {
    const { offsetTicks, spreadTicks } = this.config;
    venue.offset = venue.offset * OFFSET_KEEP + this.gaussian() * offsetTicks * Math.sqrt(1 - OFFSET_KEEP ** 2);
    if (venue.at === 0 || this.random() < SPREAD_CHANCE) {
      venue.spread = spreadTicks[0] + Math.floor(this.random() * (spreadTicks[1] - spreadTicks[0] + 1));
    }
    const [low, high] = this.bounds(instrument.config);
    let bid = Math.floor(instrument.price + venue.offset - venue.spread / 2);
    bid = Math.min(Math.max(bid, low), high - venue.spread);
    venue.bid = bid;
    venue.ask = bid + venue.spread;
    venue.bidSize = this.size();
    venue.askSize = this.size();
    venue.at = at;
  }

  /** The instrument's lowest and highest prices, in ticks. */
  private bounds(instrument: SimulatedInstrument): [number, number] {
    const low = instrument.min === undefined ? 1 : Math.round(instrument.min / instrument.tick);
    const high = instrument.max === undefined ? Infinity : Math.round(instrument.max / instrument.tick);
    return [low, high];
  }

  private snapshot(instrument: Instrument, at: number): MarketSnapshot {
    const { symbol } = instrument.config;
    const price = (ticks: number) => (ticks * instrument.config.tick).toFixed(instrument.config.decimals);
    const exchanges: ExchangeQuote[] = instrument.venues.map((v, i) => ({
      exchange: this.config.venues[i],
      bid: price(v.bid),
      bid_quantity: v.bidSize,
      ask: price(v.ask),
      ask_quantity: v.askSize,
      timestamp: new Date(v.at).toISOString(),
    }));
    // Highest bid and lowest ask; on a tie, the larger size (as the server does).
    const pick = (better: (a: Venue, b: Venue) => boolean) =>
      instrument.venues.reduce((best, v) => (better(v, best) ? v : best));
    const bid = pick((a, b) => a.bid > b.bid || (a.bid === b.bid && Number(a.bidSize) > Number(b.bidSize)));
    const ask = pick((a, b) => a.ask < b.ask || (a.ask === b.ask && Number(a.askSize) > Number(b.askSize)));
    const name = (v: Venue) => this.config.venues[instrument.venues.indexOf(v)];
    const best_bid: BestPrice = { price: price(bid.bid), quantity: bid.bidSize, exchange: name(bid) };
    const best_ask: BestPrice = { price: price(ask.ask), quantity: ask.askSize, exchange: name(ask) };
    const crossed = bid.bid > ask.ask;
    if (crossed) {
      this.addCrossing(symbol, {
        gap: price(bid.bid - ask.ask),
        bid: best_bid.price,
        bid_exchange: best_bid.exchange,
        ask: best_ask.price,
        ask_exchange: best_ask.exchange,
        at: new Date(at).toISOString(),
      });
    }
    return {
      symbol,
      exchanges,
      best_bid,
      best_ask,
      spread: price(ask.ask - bid.bid),
      crossed,
      max_cross: this.largestCrossing(symbol, at),
    };
  }

  private addCrossing(symbol: string, crossing: CrossPeak): void {
    const list = this.crossings.get(symbol) ?? [];
    list.push(crossing);
    this.crossings.set(symbol, list);
  }

  /** The largest crossing in the hour before `at` (the earliest, on a tie), or null. */
  private largestCrossing(symbol: string, at: number): CrossPeak | null {
    const recent = (this.crossings.get(symbol) ?? []).filter((c) => Date.parse(c.at) > at - HISTORY_MS);
    this.crossings.set(symbol, recent);
    return recent.reduce<CrossPeak | null>((best, c) => (best && Number(best.gap) >= Number(c.gap) ? best : c), null);
  }

  /** A bid or ask size, spread evenly on a log scale between the config's two. */
  private size(): string {
    const [low, high] = this.config.sizes;
    return Math.exp(Math.log(low) + this.random() * (Math.log(high) - Math.log(low))).toFixed(this.config.sizeDecimals);
  }

  /** A normally distributed number (mean 0, standard deviation 1). */
  private gaussian(): number {
    const u = 1 - this.random(); // (0, 1], so the log is finite
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * this.random());
  }
}
