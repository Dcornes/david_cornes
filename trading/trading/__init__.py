"""The trading screen's backend: Kalshi and Polymarket prices for the prediction markets page, and
paper and live trading between them (orders, resting orders, the auto trader, latency).

It runs inside the website's server (backend/app/local_pages.py adds its routes and starts its
jobs) and uses the server's database, sign-in, streaming and rate limits (app.db, app.auth,
app.streaming, app.rate_limits). The trading tables' migrations are in backend/migrations.
"""
