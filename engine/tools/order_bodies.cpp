// Print the order bodies the engine builds, one per input line (tools/orders_reference.py checks them
// against the Python bot's own send_kalshi / send_polymarket). Input lines:
//   kalshi <ticker> <client order id> <buy|sell> <price> <quantity> <cushion> <time in force>
//   polymarket <market> <1|0 is_yes> <buy|sell> <price> <quantity> <cushion>
// prices in ten-thousandths of a dollar, quantities in hundredths of a contract. Output: limit body
#include <iostream>
#include <sstream>
#include <string>

#include "engine/orders.hpp"

using namespace engine;

int main() {
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string exchange, market, action;
        in >> exchange;
        OrderRequest out;
        if (exchange == "kalshi") {
            std::string id, tif;
            long long price, quantity, cushion;
            in >> market >> id >> action >> price >> quantity >> cushion >> tif;
            out = kalshi_order(market, id, action == "buy" ? Action::Buy : Action::Sell, static_cast<Price>(price), quantity,
                               static_cast<Price>(cushion), tif);
        } else {
            int is_yes;
            long long price, quantity, cushion;
            in >> market >> is_yes >> action >> price >> quantity >> cushion;
            out = polymarket_order(market, is_yes != 0, action == "buy" ? Action::Buy : Action::Sell, static_cast<Price>(price),
                                   quantity, static_cast<Price>(cushion));
        }
        std::cout << out.limit << ' ' << out.body << '\n';
    }
}
