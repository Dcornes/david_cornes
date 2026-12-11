# --- Build the Angular app ---
FROM node:22-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# The public Mapbox token (pk.…) for the maps; Render passes service variables as build args.
ARG MAPBOX_PUBLIC_TOKEN
RUN MAPBOX_PUBLIC_TOKEN=$MAPBOX_PUBLIC_TOKEN npm run build

# --- Run FastAPI, serving the API and the built frontend ---
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STATIC_DIR=/app/static

COPY backend/requirements.txt ./
# Best bid/ask, spread and crossed, shared by market_data and prediction_markets.
COPY market_compare/pyproject.toml /market_compare/pyproject.toml
COPY market_compare/market_compare /market_compare/market_compare
# The live markets page uses the collector's market_data package (exchange streams + MarketDataHandler).
# Only its code is copied; collector/.env never enters the image (see .dockerignore).
COPY collector/pyproject.toml /collector/pyproject.toml
COPY collector/market_data /collector/market_data
# The snow page uses snow/snow_report (Bridger Bowl snow totals and webcams).
COPY snow/pyproject.toml /snow/pyproject.toml
COPY snow/snow_report /snow/snow_report
# The lift vertical page uses lifts/lift_vertical (Lift Blog lift data).
COPY lifts/pyproject.toml /lifts/pyproject.toml
COPY lifts/lift_vertical /lifts/lift_vertical
# The prediction markets page uses prediction_markets (Kalshi and Polymarket prices).
COPY prediction_markets/pyproject.toml /prediction_markets/pyproject.toml
COPY prediction_markets/prediction_markets /prediction_markets/prediction_markets
# The prediction markets page and the trading screen run on trading (prices, orders, the auto trader).
COPY trading/pyproject.toml /trading/pyproject.toml
COPY trading/trading /trading/trading
RUN pip install --no-cache-dir -r requirements.txt /market_compare /collector /snow /lifts /prediction_markets /trading

COPY backend/app ./app
# Database migrations (Alembic), applied when the server starts.
COPY backend/alembic.ini ./alembic.ini
COPY backend/migrations ./migrations
COPY --from=frontend /frontend/dist/frontend/browser ./static

# Render provides PORT; default to 8000 for local runs.
EXPOSE 8000
# On shutdown, open price streams get 10 seconds before they're closed (the default is to wait for
# them forever), so the chart history is saved before Render's 30-second limit. exec: uvicorn
# itself gets the shutdown signal, not the shell.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --timeout-graceful-shutdown 10"]
