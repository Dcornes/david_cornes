"""Backtests of resting orders on recorded books and trades (trading/backtest.py), on made-up recordings."""

from dataclasses import replace

import json

import pytest

from trading import auto_trader, backtest
from trading.backtest import Delays, Market, Print, Unit

T0 = 1_800_000_000.0


def book(bid: float, ask: float, size: float = 100.0) -> dict:
    return {"bids": [[bid, size]], "asks": [[ask, size]]}


def unit(ticks: list[tuple], final: float | None = None) -> Unit:
    market = Market("KX-MIA", "Miami win", "football", "football.college", "Miami", None, final)
    return Unit("1", "Miami game", "football", "football.college", "football", T0, {"KX-MIA": market},
                [(T0 + at, "KX-MIA", k, p) for at, k, p in ticks])


def trade(at: float, price: float, quantity: float, taker: str) -> tuple:
    return (at, None, Print(price, quantity, taker))


OPTIONS = replace(auto_trader.Options(), order_type="rest", rest_edge_cents=1, worst_hedge_cents=2, unhedged_cap=10,
                  min_rest_ms=1000, fast_move_cents=None)
K = book(0.60, 0.61)  # Kalshi: 60 bid, 61 ask
P = book(0.50, 0.70)  # Polymarket: wide, so our orders go where they clear the edge: buy 57 (60 − 1.68 fee − 1), sell 64
FEE_60 = 0.0168  # Kalshi's taker fee at 60¢ (7% of 0.6 × 0.4, rounded up)


def test_a_trade_through_a_resting_buy_fills_it_and_its_hedge_locks_in_the_spread() -> None:
    u = unit([(0, K, P), trade(1, 0.50, 2, "sell"), trade(2, 0.50, 5, "sell"), (3, K, P)])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.2), want_trades=True)
    assert r.fills == 2 and r.contracts == 3  # 2, then the 1 left
    assert r.unhedged == 0
    assert r.net == pytest.approx(3 * (0.60 - 0.57) - 3 * FEE_60)
    assert [f.features["price_cents"] for f in r.trades] == [57, 57]


def test_a_trade_before_the_order_reaches_polymarket_doesnt_fill_it() -> None:
    u = unit([(0, K, P), trade(0.05, 0.50, 5, "sell"), (1, K, P)])
    assert backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.2)).fills == 0
    assert backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.0, 0.0, 0.0)).fills == 1


def test_a_buyers_trade_doesnt_fill_a_resting_buy() -> None:
    u = unit([(0, K, P), trade(1, 0.70, 5, "buy")])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0, 0, 0))
    assert r.fills == 1 and r.trades == []  # the sell at 64 filled instead
    assert r.net == pytest.approx(3 * (0.64 - 0.61) - 3 * 0.0167)  # sold at 64, bought on Kalshi at 61


def test_an_order_being_cancelled_can_still_fill() -> None:
    moved = book(0.55, 0.56)
    gone = book(0.40, 0.41)  # Kalshi drops: the buy at 57 no longer clears, and is cancelled
    u = unit([(0, K, P), (1, gone, P), trade(1.05, 0.50, 3, "sell"), (2, moved, P)], final=0.0)
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.0, 0.1, 0.0))
    assert r.fills == 1  # the cancel hadn't landed: filled at 57 as Kalshi fell
    assert r.unhedged == 3  # and Kalshi's bid (40) is past the hedge's worst (58): left open
    assert r.net == pytest.approx((0.40 - 0.57) * 3)  # valued at selling on Kalshi then, not at how it settled (0)


def test_only_the_books_with_no_trades_recorded() -> None:
    u = unit([(0, K, P), trade(1, 0.50, 5, "sell"), (2, K, book(0.45, 0.57))])
    assert backtest.simulate(u, OPTIONS, 3, "touch", Delays(0, 0, 0)).fills == 1  # Polymarket's ask came to 57
    assert backtest.simulate(u, OPTIONS, 3, "through", Delays(0, 0, 0)).fills == 0  # not a cent past it


def test_a_placing_the_book_has_reached_is_refused_post_only() -> None:
    u = unit([(0, K, P), (0.05, K, book(0.50, 0.55)), (2, K, book(0.50, 0.70))])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.1))
    assert r.fills == 0 and r.placed >= 3  # refused, and placed again later


def test_the_search_holds_back_the_newest_and_keeps_the_current_settings_on_a_tie() -> None:
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(5)]
    train, test = backtest.split(units)
    assert [u.key for u in test] == ["3", "4"] and len(train) == 3
    seen = []
    found = backtest.search(units, OPTIONS, ["rest_edge_cents"], 6, 3, "trades", Delays(0, 0, 0), progress=lambda d, t: seen.append((d, t)))
    football = found["football"]
    assert football["units"] == 5 and football["current"]["values"] == {}
    assert football["best"]["values"] == {}  # 1 fill a unit: too few for any suggestion (MIN_FILLS), so the current settings
    assert seen[0] == (0, 40) and (40, 40) in seen  # each unit under 7 settings, then the best again for its fills
    assert seen[-1] == (55, 55)  # then the 3 best that made money on too few fills to suggest, again for theirs: 15
    rare = football["rare"]  # those: a lead, not a suggestion, best net first; each fill listed for the best 3
    assert [r["values"] for r in rare] == [{"rest_edge_cents": 8}, {"rest_edge_cents": 4}, {"rest_edge_cents": 2}, {"rest_edge_cents": 1.5}]
    assert all(0 < r["summary"]["fills"] < backtest.MIN_FILLS and r["summary"]["net"] > 0 and r["ran_on"] == 5 for r in rare)
    assert [len(r.get("trades", [])) for r in rare] == [5, 5, 5, 0]
    assert rare[0]["trades"][0] | {"at": 0} == {"at": 0, "recording": "Miami game", "market": "Miami", "action": "buy", "price": 0.5,
                                               "quantity": 3.0, "hedged": 3.0, "hedge_price": 0.6, "fee": 0.0504, "net": 0.2496}
    assert football["leagues"] == {}  # one league, all the group's: the group's search is the league's


def test_findings_split_fills_by_each_feature() -> None:
    fills = [backtest.Fill(0, "s", "buy", 0.5, 1, 1, 0.52, 0, pnl, 0, {"price_cents": c, "other": 1}) for c, pnl in
             [(10, -1), (11, -1), (12, -1), (20, 1), (21, 1), (22, 1), (30, 1), (31, 1), (32, 1), (40, 1), (41, 1), (42, 1)]]
    found = backtest.findings(fills)
    assert found[0]["feature"] == "price_cents"
    assert [b["per_fill"] for b in found[0]["buckets"]] == [-1, 1, 1, 1]


def test_a_markets_final_price_skips_the_trades_after_its_last_book() -> None:
    ticks = [(T0, "KX-MIA", book(0.97, 0.99), P), (T0 + 1, "KX-MIA", None, Print(0.98, 2, "buy"))]
    assert backtest.final_mid(ticks, "KX-MIA") == 1.0  # its last book's mid, 98¢: decided


def test_a_search_is_running_while_it_beats_even_after_the_server_restarts(tmp_path, monkeypatch) -> None:
    import json, os, time
    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})  # a server restart: nothing started here
    path = backtest_job.path_of("20261214-0700-abc")
    path.write_text(json.dumps({"id": "20261214-0700-abc", "state": "running", "done": 5, "total": 10}))
    backtest_job.beat_of(path).write_text("now")
    assert backtest_job.read("20261214-0700-abc")["state"] == "running"
    old = time.time() - backtest_job.STALE_SECONDS - 5
    os.utime(backtest_job.beat_of(path), (old, old))  # no beat for a while: gone
    body = backtest_job.read("20261214-0700-abc")
    assert body["state"] == "failed" and "stopped before it finished" in body["error"]


def test_a_search_runs_on_the_workers_asked_for_within_the_most(monkeypatch) -> None:
    from trading import backtest_job
    monkeypatch.setattr(backtest_job.os, "cpu_count", lambda: 24)
    assert backtest_job.workers() == backtest_job.MAX_WORKERS
    assert backtest_job.workers(3) == 3
    assert backtest_job.workers(0) == 1 and backtest_job.workers(99) == backtest_job.MAX_WORKERS
    monkeypatch.setattr(backtest_job.os, "cpu_count", lambda: 4)
    assert backtest_job.workers() == 2 and backtest_job.workers(3) == 2  # two CPUs kept for the server


def test_a_search_loads_only_the_recordings_its_groups_need() -> None:
    from trading import backtest_job
    found = [{"id": 1, "kind": "btc"}, {"id": 2, "kind": "game"}, {"id": 3, "kind": "game"}]
    assert [r["id"] for r in backtest_job.recordings_for(found, ["football"])] == [2, 3]
    assert [r["id"] for r in backtest_job.recordings_for(found, ["btc"])] == [1]
    assert [r["id"] for r in backtest_job.recordings_for(found, ["btc", "hockey"])] == [1, 2, 3]
    assert [r["id"] for r in backtest_job.recordings_for(found, None)] == [1, 2, 3]


def test_one_of_bitcoins_groups_is_searched_alone_on_its_own_recordings_and_markets() -> None:
    from trading import auto_trader, backtest, backtest_job
    found = [{"id": 1, "kind": "btc", "kalshi_id": "btc_15m"}, {"id": 2, "kind": "btc", "kalshi_id": "btc_hourly"}, {"id": 3, "kind": "game", "kalshi_id": "G"}]
    assert [r["id"] for r in backtest_job.recordings_for(found, ["btc_15m"])] == [1]
    assert [r["id"] for r in backtest_job.recordings_for(found, ["btc_hourly", "football"])] == [2, 3]
    btc = lambda key, sub: Unit(key, key, "btc", sub, sub, T0, {key: Market(key, key, sub, sub, None, T0)}, [])  # noqa: E731
    units = [btc("a", "btc_15m"), btc("b", "btc_hourly"), replace(unit([]), key="g")]
    alone = backtest_job.in_families(units, ["btc_15m"])
    assert [(u.key, u.family) for u in alone] == [("a", "btc_15m")] and units[0].family == "btc"  # a copy: the loaded stay
    assert [u.key for u in backtest_job.in_families(units, ["btc"])] == ["a", "b"]
    # the values near what it has (fine tuning, mega's last stage) start from the group's own, else the family's
    options = replace(auto_trader.Options(), rest_edge_cents=5.0, group_options={"btc": {"rest_edge_cents": 3.0}})
    assert backtest.own_value(options, "btc_15m", "rest_edge_cents") == 3.0
    assert backtest.own_value(replace(options, group_options={"btc": {"rest_edge_cents": 3.0}, "btc_15m": {"rest_edge_cents": 2.0}}),
                              "btc_15m", "rest_edge_cents") == 2.0
    assert backtest.own_value(options, "football", "rest_edge_cents") == 5.0


def test_the_search_drops_the_worse_half_of_the_settings_as_it_goes() -> None:
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(20)]
    plan = backtest.halving_plan(units, 21)  # 14 trained on, 6 held back
    assert [(len(stage), n) for stage, n in plan] == [(5, 21), (5, 11), (4 + 6, 8)]
    assert {u.key for stage, _ in plan for u in stage} == {u.key for u in units}  # every unit, once
    assert [u.key for u in plan[0][0]] == ["0", "3", "6", "9", "12"]  # across the whole time, not only the oldest
    seen = []
    found = backtest.search(units, OPTIONS, ["rest_edge_cents", "worst_hedge_cents"], 20, 3, "trades", Delays(0, 0, 0),
                            progress=lambda d, t: seen.append((d, t)))
    assert seen[0] == (0, 260) and (260, 260) in seen  # 21×5 + 11×5 + 8×10, then the best again: 20; all 21 everywhere: 440
    assert seen[-1][0] == seen[-1][1]  # then the rare ones again for their fills
    football = found["football"]
    assert football["dropped_early"] == 13 and football["current"]["values"] == {}  # the current settings always run in full
    assert len(football["tried"]) == 8


def test_a_small_group_runs_every_setting_on_every_unit() -> None:
    units = [replace(unit([(0, K, P)]), key=str(i), start=T0 + i) for i in range(5)]
    assert [(len(stage), n) for stage, n in backtest.halving_plan(units, 21)] == [(5, 21)]
    assert [(len(stage), n) for stage, n in backtest.halving_plan(units * 4, 8)] == [(20, 8)]  # too few settings to halve


def test_a_recordings_rows_are_cached_and_only_its_new_rows_read_as_it_grows(tmp_path, monkeypatch) -> None:
    import contextlib
    from app import db
    asked = []
    book = lambda bid: (json.dumps({"bids": [[bid, 5]], "asks": [[bid + 0.01, 5]]}), json.dumps({"bids": [[0.5, 9]], "asks": []}))
    books = [("KX-MIA", T0 + i * 10, *book(0.5 + i / 1000)) for i in range(31)]  # every 10 s, 300 s of them
    trades = [("KX-MIA", T0 + 5 + i * 50, "Polymarket", 0.5, 3, "sell") for i in range(6)]

    class Cursor:
        def __init__(self, rows):
            self.rows = list(rows)

        def fetchmany(self, n):
            rows, self.rows = self.rows, []
            return rows

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0]

    class Connection:
        def execute(self, sql, args):
            table = books if "book_history WHERE" in sql else trades if "trade_history" in sql else None
            if "DISTINCT" in sql:
                asked.append("markets")
                return Cursor([("KX-MIA", "Miami win", "KXNFLGAME", "game", "Miami", None, 7, "game", "Miami game", "g1")])
            name = "books" if table is books else "trades"
            if "count(*)" in sql:
                asked.append(f"count {name}")
                return Cursor([(sum(1 for r in table if r[1] <= args[1]),)])
            if "at >" in sql:
                asked.append(f"{name} after")
                return Cursor([r for r in table if r[1] > args[1]])
            asked.append(f"all {name}")
            return Cursor(table)

    monkeypatch.setattr(db, "pooled_connection", lambda: contextlib.nullcontext(Connection()))
    monkeypatch.setattr(backtest, "CACHE_DIR", tmp_path)
    first = backtest.load([7], {7: "31|a"})
    assert asked == ["markets", "all books", "all trades"] and [p.name for p in tmp_path.glob("*.pickle")] == ["7.pickle"]
    asked.clear()
    again = backtest.load([7], {7: "31|a"})
    assert asked == ["markets"]  # unchanged: all from the cache
    assert again[0].ticks == first[0].ticks and again[0].trades == first[0].trades == 6
    # it recorded on: only the rows after the cut (120 s before the last cached) are read
    books.extend(("KX-MIA", T0 + i * 10, *book(0.5 + i / 1000)) for i in range(31, 41))
    trades.append(("KX-MIA", T0 + 390, "Polymarket", 0.52, 2, "buy"))
    asked.clear()
    grown = backtest.load([7], {7: "41|b"})
    assert asked == ["markets", "count books", "count trades", "books after", "trades after"]
    monkeypatch.setattr(backtest, "CACHE_DIR", tmp_path / "none")
    whole = backtest.load([7])  # the same as loading it all
    assert grown[0].ticks == whole[0].ticks and grown[0].trades == whole[0].trades == 7
    monkeypatch.setattr(backtest, "CACHE_DIR", tmp_path)
    # a row before the cut gone: the cache is stale, so it's all loaded again
    del books[3]
    books.append(("KX-MIA", T0 + 420, *book(0.6)))
    asked.clear()
    backtest.load([7], {7: "41|c"})
    assert asked == ["markets", "count books", "all books", "all trades"]


def test_searches_are_listed_with_each_groups_headline_and_a_finished_one_can_be_removed(tmp_path, monkeypatch) -> None:
    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})
    tried = lambda net, fills, values: {"values": values, "train": {"net": net, "fills": fills}}
    done = {"id": "20261214-0700-aaa", "state": "done", "started": 1, "params": {}, "results": {
        "btc": {"current": tried(-1.1, 4, {}), "best": tried(-0.32, 16, {"rest_edge_cents": 1, "fast_seconds": 3})}}}
    backtest_job.path_of(done["id"]).write_text(json.dumps(done))
    running = {"id": "20261214-0800-bbb", "state": "running", "started": 2, "params": {}}
    backtest_job.path_of(running["id"]).write_text(json.dumps(running))
    backtest_job.beat_of(backtest_job.path_of(running["id"])).write_text("now")
    listed = backtest_job.jobs()
    assert [j["id"] for j in listed] == ["20261214-0800-bbb", "20261214-0700-aaa"]  # newest first
    assert listed[1]["groups"] == {"btc": {"current_net": -1.1, "best_net": -0.32, "best_fills": 16, "changes": 2}}
    with pytest.raises(ValueError, match="still running"):
        backtest_job.remove("20261214-0800-bbb")
    backtest_job.remove("20261214-0700-aaa")
    assert [j["id"] for j in backtest_job.jobs()] == ["20261214-0800-bbb"]
    with pytest.raises(KeyError):
        backtest_job.remove("20261214-0700-aaa")


def test_a_search_can_skip_recordings_still_in_progress() -> None:
    from trading import backtest_job
    found = [{"id": 1, "kind": "btc", "in_progress": True}, {"id": 2, "kind": "game", "in_progress": True},
             {"id": 3, "kind": "game", "in_progress": False}]
    assert [r["id"] for r in backtest_job.recordings_for(found, None, skip_in_progress=True)] == [1, 3]  # Bitcoin's: its closed markets
    assert [r["id"] for r in backtest_job.recordings_for(found, ["football"], skip_in_progress=True)] == [3]
    assert [r["id"] for r in backtest_job.recordings_for(found, None)] == [1, 2, 3]
    closed = Market("KXBTC-A", "BTC up", "btc_15m", "btc_15m", "BTC up", 1000.0)
    open_ = Market("KXBTC-B", "BTC up", "btc_15m", "btc_15m", "BTC up", 2000.0)
    units = [Unit("1:A", "a", "btc", "btc_15m", "btc_15m", 900.0, {"KXBTC-A": closed}, []),
             Unit("1:B", "b", "btc", "btc_15m", "btc_15m", 1900.0, {"KXBTC-B": open_}, []),
             unit([])]  # a game: kept
    assert [u.key for u in backtest_job.finished_units(units, now=1500.0)] == ["1:A", "1"]


def test_searches_queue_for_workers_and_start_in_order_as_they_free_up(tmp_path, monkeypatch) -> None:
    from trading import auto_trader, backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})
    monkeypatch.setattr(backtest_job.os, "cpu_count", lambda: 24)  # 8 workers at most
    running: set[str] = set()
    monkeypatch.setattr(backtest_job, "alive", lambda job_id: job_id in running)

    def launch(body):  # as if its process started
        backtest_job.write(backtest_job.path_of(body["id"]), body | {"state": "running"})
        running.add(body["id"])
    monkeypatch.setattr(backtest_job, "launch", launch)
    ask = lambda n: backtest_job.start({"families": ["btc"], "workers": n}, auto_trader.Options(), 3)["id"]
    a = ask(6)
    b = ask(4)  # 2 free: waits
    c = ask(1)  # would fit, but waits behind b (first come, first served)
    states = lambda: {j["id"]: j["state"] for j in backtest_job.jobs()}
    assert states() == {a: "running", b: "queued", c: "queued"}
    assert backtest_job.used_workers() == 6
    backtest_job.write(backtest_job.path_of(a), {**backtest_job.read(a), "state": "done"})  # a finished
    running.discard(a)
    assert backtest_job.pump() == [b, c]  # 4 + 1 of the 8
    assert states() == {a: "done", b: "running", c: "running"}
    # a cap of 4 in all: football 2 and basketball 2 run, Bitcoin's 2 waits for one to end
    for j in (b, c):
        backtest_job.write(backtest_job.path_of(j), {**backtest_job.read(j), "state": "done"})
        running.discard(j)
    assert backtest_job.set_total_workers(4) == 4 and backtest_job.total_workers() == 4
    football, basketball, btc = ask(2), ask(2), ask(2)
    assert [states()[j] for j in (football, basketball, btc)] == ["running", "running", "queued"]
    assert {j["id"] for j in backtest_job.jobs()} == {a, b, c, football, basketball, btc}  # the setting isn't listed as a search
    backtest_job.write(backtest_job.path_of(football), {**backtest_job.read(football), "state": "done"})
    running.discard(football)
    assert backtest_job.pump() == [btc]
    assert backtest_job.need_of({"params": {"workers": None}}) == 4  # the most, never past the cap
    backtest_job.set_total_workers(8)
    d = ask(None)  # the most (8): waits for all of them
    backtest_job.stop(d)
    assert backtest_job.read(d)["error"] == "taken off the queue"
    with pytest.raises(ValueError, match="still running or queued"):
        backtest_job.remove(basketball)


def test_a_search_file_is_written_again_while_windows_refuses_the_swap(tmp_path, monkeypatch) -> None:
    from trading import backtest_job
    real, refused = backtest_job.os.replace, []

    def replace(a, b):
        if len(refused) < 3:  # the server reading it just then
            refused.append(b)
            raise PermissionError(5, "Access is denied")
        real(a, b)
    monkeypatch.setattr(backtest_job.os, "replace", replace)
    monkeypatch.setattr(backtest_job.time, "sleep", lambda s: None)
    path = tmp_path / "j.json"
    backtest_job.write(path, {"done": 5})
    assert json.loads(path.read_text()) == {"done": 5} and len(refused) == 3
    refused.clear()
    with pytest.raises(PermissionError):
        backtest_job.write(path, {"done": 6}, tries=2)


def test_a_search_can_be_described_and_the_description_goes_with_it(tmp_path, monkeypatch) -> None:
    from trading import auto_trader, backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})
    monkeypatch.setattr(backtest_job, "alive", lambda job_id: False)
    monkeypatch.setattr(backtest_job, "launch", lambda body: backtest_job.write(backtest_job.path_of(body["id"]), body | {"state": "done"}))
    job = backtest_job.start({"families": ["btc"], "workers": 1}, auto_trader.Options(), 3, note="  Bitcoin,\n edge only ")
    assert job["note"] == "Bitcoin, edge only"
    assert backtest_job.jobs()[0]["note"] == "Bitcoin, edge only"
    assert backtest_job.set_note(job["id"], "x" * 400) == "x" * backtest_job.NOTE_LENGTH
    assert backtest_job.set_note(job["id"], "") == "" and backtest_job.jobs()[0]["note"] == ""
    with pytest.raises(KeyError):
        backtest_job.set_note("20990101-000000-abcdef", "none such")
    backtest_job.set_note(job["id"], "kept till removed")
    backtest_job.remove(job["id"])
    assert list(tmp_path.iterdir()) == []


def test_a_settings_steps_either_side_come_from_what_the_search_tries() -> None:
    assert backtest.steps_beside("rest_edge_cents", 2) == [("below", 1.5), ("above", 3)]
    assert backtest.steps_beside("rest_edge_cents", 1) == [("above", 1.5)]  # the smallest: nothing below
    assert backtest.steps_beside("rest_hold_cents", 1) == [("below", None), ("above", 2)]  # off is below the smallest
    assert backtest.steps_beside("rest_hold_cents", None) == [("above", 1)]
    assert backtest.steps_beside("rest_edge_cents", 2.5) == [("below", 2), ("above", 3)]  # between: the nearest each side


def test_a_robustness_check_tries_the_settings_harder_and_says_which_checks_pass() -> None:
    games = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell"), (3, K, P)]), key=str(i), label=f"game {i}", start=T0 + i)
             for i in range(4)]
    seen = []
    found = backtest.robustness(games, OPTIONS, {"worst_hedge_cents": 3}, 3, ["rest_edge_cents"], "trades", Delays(0, 0, 0),
                                progress=lambda d, t: seen.append((d, t)), seen={"0", "1"})
    # yours, checked, 2x and 3x slower, harder fills, and the edge a step above (1 is its smallest): 6 runs of 4 games
    assert seen[0] == (0, 24) and seen[-1] == (24, 24)
    assert [s["name"] for s in found["stress"]] == ["yours", "checked", "slow_2", "slow_3", "through"]
    assert found["summary"]["fills"] == 4 and found["summary"]["net"] > 0
    assert [m["label"] for m in found["markets"]][:1] and {m["seen"] for m in found["markets"]} == {True, False}
    edge = found["steps"][0]
    assert edge["key"] == "rest_edge_cents" and edge["value"] == 1 and edge["below"] is None and edge["above"]["value"] == 1.5
    assert found["unseen"]["units"] == 2 and found["unseen"]["summary"]["fills"] == 2
    checks = {c["name"]: c for c in found["checks"]}
    assert checks["Fills"]["ok"] is False  # 4 fills: thin
    assert checks["Spread across markets"]["ok"] is True  # 4 games make the same: a quarter each
    assert checks["Orders 2x slower"]["ok"] is True  # no delays to start with: still nothing to slow
    assert checks["Recordings the search never saw"]["ok"] is True


def test_a_robustness_check_is_listed_in_brief_and_isnt_a_search(tmp_path, monkeypatch) -> None:
    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})
    body = {"id": "20261214-0900-ccc", "state": "done", "started": 1, "units": [{"key": "a"}, {"key": "b"}],
            "params": {"families": ["btc"], "check": {"family": "btc", "values": {"rest_edge_cents": 2}, "source": None}},
            "results": {"check": {"summary": {"net": 3.5, "fills": 60},
                                  "checks": [{"ok": True}, {"ok": False}, {"ok": None}, {"ok": True}]}}}
    backtest_job.path_of(body["id"]).write_text(json.dumps(body))
    listed = backtest_job.jobs()[0]
    assert listed["groups"] == {} and listed["check"] == {"net": 3.5, "fills": 60, "passed": 2, "judged": 3}
    assert backtest_job.seen_by("20261214-0900-ccc") == {"a", "b"}
    assert backtest_job.seen_by("20261214-0000-none") is None and backtest_job.seen_by(None) is None


def test_a_worker_runs_a_checks_harder_steps(monkeypatch) -> None:
    from trading import backtest_job
    u = unit([(0, K, P), trade(0.05, 0.50, 5, "sell"), (1, K, P)])
    monkeypatch.setattr(backtest_job, "_worker", {"units": {u.key: u}, "args": (OPTIONS, 3, "trades", Delays(0.01, 0.01, 0.01))})
    plain, slow = backtest_job._run([(u.key, {}, False), (u.key, {}, False, {"slow": 10})])
    assert plain.fills == 1 and slow.fills == 0  # 10x slower: the order hadn't reached Polymarket for the trade


def test_a_search_that_ends_runs_the_next_queued_on_what_it_has_loaded(tmp_path, monkeypatch) -> None:
    import time as _time

    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})
    launched = []
    monkeypatch.setattr(backtest_job, "launch", lambda body: launched.append(body["id"]))
    listed = [{"id": 1, "kind": "btc", "in_progress": True}, {"id": 2, "kind": "btc"}, {"id": 3, "kind": "game"}]

    def queue(job_id: str, params: dict, at: float) -> None:
        backtest_job.write(backtest_job.path_of(job_id), {"id": job_id, "state": "queued", "params": params, "queued_at": at, "started": at})

    queue("20261214-1000-aaa", {"families": ["btc"], "workers": 2}, 1)
    queue("20261214-1001-bbb", {"families": ["football"], "workers": 2}, 2)
    loaded = backtest_job.Loaded({1, 2}, [], _time.time(), tmp_path / "host.units")
    found = backtest_job.take_next(loaded, listed)
    assert found["id"] == "20261214-1000-aaa"  # Bitcoin's: both its recordings are loaded
    assert backtest_job.pump() == ["20261214-1001-bbb"] and launched == ["20261214-1001-bbb"]  # the server doesn't start it again
    assert backtest_job.take_next(loaded, listed) is None  # football's recordings aren't loaded (and it's started)
    queue("20261214-1002-ccc", {"families": ["btc"], "workers": 2}, 3)
    stale = backtest_job.Loaded({1, 2}, [], _time.time() - backtest_job.CHAIN_SECONDS - 1, tmp_path / "host.units")
    assert backtest_job.take_next(stale, listed) is None  # loaded too long ago: read again


def test_a_search_run_on_what_was_loaded_leaves_out_markets_going_when_it_was_loaded() -> None:
    from trading import backtest_job
    btc = lambda key, settles: Unit(key, key, "btc", "btc_15m", "btc_15m", T0, {key: Market(key, key, "btc_15m", "btc_15m", None, settles)}, [])  # noqa: E731
    game = replace(unit([]), key="g")
    loaded = backtest_job.Loaded({1}, [btc("closed", T0 + 10), btc("open", T0 + 100), game], T0 + 50, None)
    assert [u.key for u in backtest_job.units_for({"families": ["btc"]}, loaded)] == ["closed"]  # "open" closed after the loading
    assert [u.key for u in backtest_job.units_for({"skip_in_progress": False}, loaded)] == ["closed", "open", "g"]


def test_a_mega_search_keeps_a_sections_change_only_if_it_beats_what_it_has_and_starts_the_next_from_it(monkeypatch) -> None:
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(10)]
    searched, kept = backtest.set_aside(units)
    assert [u.key for u in kept] == ["8", "9"] and len(searched) == 8  # the newest 15%, kept out of every stage
    asked, given = [], []

    def search(units_, options, keys, count, quantity, fill_model, delays, progress, runner, spaces=None):
        edge = backtest.own_value(options, "football", "rest_edge_cents")
        asked.append((tuple(keys), edge, spaces))
        given.append([u.key for u in units_])
        tried = lambda values, test: {"values": values, "train": {"fills": 20}, "train_score": test, "test_score": test}
        if keys == ["rest_edge_cents"] and edge != 3:
            best = tried({"rest_edge_cents": 3}, 5.0)  # well ahead of 1: kept
        elif keys == ["worst_hedge_cents"]:
            best = tried({"worst_hedge_cents": 3}, 1.04)  # ahead by less than the margin: not kept
        else:
            best = tried({}, 1.0)
        return {"football": {"current": tried({}, 1.0), "best": best, "leagues": {}}}

    monkeypatch.setattr(backtest, "search", search)
    stages = []
    sections = [{"name": "Edge", "keys": ["rest_edge_cents"]}, {"name": "Hedge", "keys": ["worst_hedge_cents"]}]
    found, log = backtest.mega(units, OPTIONS, sections, 6, 3, "trades", Delays(0, 0, 0), stage=stages.append)
    # pass 1 keeps the edge; pass 2 starts from it and keeps nothing, so no pass 3; then all of them, near what it has
    assert [(k, e) for k, e, _ in asked] == [(("rest_edge_cents",), 1), (("worst_hedge_cents",), 3), (("rest_edge_cents",), 3),
                                              (("worst_hedge_cents",), 3), (("rest_edge_cents", "worst_hedge_cents"), 3)]
    assert asked[-1][2] == {"football": {"rest_edge_cents": [2, 3, 4], "worst_hedge_cents": [1, 2, 3]}}
    assert [s["name"] for s in stages] == ["Edge", "Hedge", "Edge", "Hedge", "All sections, near what it has",
                                           "Your settings against the result, on the recordings set aside",
                                           "Robustness: slower orders, harder fills, each changed setting a step either side"]
    assert [e["groups"]["football"]["kept"] for e in log["stages"]] == [{"football": {"rest_edge_cents": 3}}, {}, {}, {}, {}]
    assert log["kept_units"] == 2 and log["searched_units"] == 8
    # every stage on the very same recordings, in the same order (so the same ones held back): nothing new mid-run
    assert all(g == [str(i) for i in range(8)] for g in given) and len(given) == 5
    football = found["football"]
    assert football["best"]["values"] == {"rest_edge_cents": 3} and football["current"]["values"] == {}
    assert football["test_units"] == 2 and football["best"]["test"] is not None  # judged on the recordings set aside
    # a robustness summary of the result, from those runs plus slower orders, harder fills and its change a step either side
    check = football["check"]
    assert [x["name"] for x in check["stress"]] == ["yours", "checked", "slow_2", "slow_3", "through"]
    assert [(x["key"], x["value"], x["below"]["value"], x["above"]["value"]) for x in check["steps"]] == [("rest_edge_cents", 3, 2, 4)]
    assert check["unseen"]["units"] == 2  # the recordings set aside: no stage saw them
    assert check["summary"]["fills"] == football["best"]["train"]["fills"] + football["best"]["test"]["fills"]  # every recording
    names = {c["name"]: c for c in check["checks"]}
    assert {"Fills", "Recordings the search never saw", "Settled"} <= set(names)
    assert names["Settled"]["ok"] is True and "Pass 2 changed nothing" in names["Settled"]["text"]
    assert backtest.settled([{"name": "Edge", "pass": 1, "groups": {"football": {"kept": {"football": {"rest_edge_cents": 3}}}}}],
                            "football")["ok"] is False  # still moving on its last pass


def test_a_groups_mega_change_clears_its_sub_groups_own_for_the_same_setting() -> None:
    options = replace(OPTIONS, group_options={"football.nfl": {"rest_edge_cents": 5, "worst_hedge_cents": 1}})
    after = backtest.take_on(options, "football", {"rest_edge_cents": 2}, ["football.nfl"])
    assert after.group_options == {"football": {"rest_edge_cents": 2}, "football.nfl": {"worst_hedge_cents": 1}}
    assert options.group_options["football.nfl"]["rest_edge_cents"] == 5  # yours: untouched
    assert backtest.changes(options, after, "football") == {"rest_edge_cents": 2}
    assert backtest.near(after, "football", ["rest_hold_cents"]) == {"rest_hold_cents": [None, 1]}  # yours (off) and a step up


def test_a_mega_search_runs_as_a_job_on_the_workers_and_keeps_its_stages(tmp_path, monkeypatch) -> None:
    import dataclasses
    import pickle
    import time as _time

    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(6)]
    units_path = tmp_path / "host.units"
    units_path.write_bytes(pickle.dumps(units))
    loaded = backtest_job.Loaded({1}, units, _time.time(), units_path)
    sections = [{"name": "Edge", "keys": ["rest_edge_cents"]}, {"name": "Hedge", "keys": ["worst_hedge_cents"]}]
    body = {"id": "20261214-2000-mega", "state": "starting", "started": 1, "quantity": 3, "options": dataclasses.asdict(OPTIONS),
            "params": {"families": ["football"], "keys": ["rest_edge_cents", "worst_hedge_cents"], "count": 3, "workers": 1,
                       "skip_in_progress": False, "delays": {"place": 0, "cancel": 0, "hedge": 0},
                       "mega": {"sections": sections, "passes": 1}}}
    path = backtest_job.path_of(body["id"])
    try:
        ok, loaded = backtest_job.run(path, body, loaded)
    finally:
        if loaded.pool is not None:
            loaded.pool.shutdown()
    done = backtest_job.read(body["id"])
    assert ok, done.get("error")
    assert [s["name"] for s in done["mega"]["stages"]] == ["Edge", "Hedge", "All sections, near what it has"]
    assert done["results"]["football"]["current"]["values"] == {} and done["results"]["football"]["test_units"] == 1
    assert done["stage"]["name"].startswith("Robustness")
    assert "checks" in done["results"]["football"]["check"]


def test_a_search_can_try_wide_values_or_fine_tune_near_each_groups_own() -> None:
    options = replace(OPTIONS, rest_edge_cents=3, group_options={"btc": {"rest_edge_cents": 8}})
    assert backtest.spaces_for("normal", options, ["football"], ["rest_edge_cents"]) is None  # SPACE's
    wide = backtest.spaces_for("wide", options, ["football"], ["rest_edge_cents"])["football"]["rest_edge_cents"]
    assert wide[-1] == 40 and wide[0] == 0.5
    fine = backtest.spaces_for("fine", options, ["football", "btc"], ["rest_edge_cents"])
    assert fine == {"football": {"rest_edge_cents": [1.5, 2, 3, 4, 5]}, "btc": {"rest_edge_cents": [5, 6, 8, 10, 12]}}  # 2 steps of every value
    for key, values in backtest.SPACE_WIDE.items():  # each a value the settings tab would take
        for value in values:
            auto_trader.check_options(False, 0, None, **{key: value})
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(3)]
    found = backtest.search(units, OPTIONS, ["rest_edge_cents"], 20, 3, "trades", Delays(0, 0, 0),
                            spaces={"football": {"rest_edge_cents": [25, 30]}})
    assert {t["values"].get("rest_edge_cents") for t in found["football"]["tried"]} == {None, 25, 30}  # yours, then only those
