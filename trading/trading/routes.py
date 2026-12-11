"""Every /api/predictions route in one router: the prediction markets page's prices
(trading/price_routes.py) and the trading screen's orders and research (trading/order_routes.py,
trading/research_routes.py)."""

from fastapi import APIRouter

from trading import order_routes, price_routes, research_routes

router = APIRouter()
for part in (price_routes, order_routes, research_routes):
    router.include_router(part.router)
