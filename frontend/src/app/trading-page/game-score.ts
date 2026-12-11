/** A game's live score, from Kalshi's live data (trading/trading/game_scores.py on the server). */
export interface GameScore {
  status: string; // scheduled, inprogress, closed...
  away: string;
  home: string;
  away_points: number | null;
  home_points: number | null;
  period: string; // Q1..Q4, OT
  clock: string;
  situation: string; // e.g. "DAL 2nd & 7 at SEA 35", "MIA ball"
  last_play: string;
  winner: string;
  start: string | null;
}

/** Whether the game has started (has a score worth showing). */
export function started(score: GameScore | undefined | null): boolean {
  return !!score && score.status !== 'scheduled' && score.status !== '';
}

/** "DAL 7 – 3 SEA", or null before the game starts. */
export function scoreLine(score: GameScore | undefined | null): string | null {
  if (!started(score)) {
    return null;
  }
  return `${score!.away} ${score!.away_points ?? 0} – ${score!.home_points ?? 0} ${score!.home}`;
}

/** "Q2 4:12", "Final", or "" before the game starts. */
export function timeLine(score: GameScore | undefined | null): string {
  if (!started(score)) {
    return '';
  }
  if (['closed', 'complete', 'completed', 'final'].includes(score!.status)) {
    return 'Final';
  }
  return [score!.period, score!.clock].filter(Boolean).join(' ');
}
