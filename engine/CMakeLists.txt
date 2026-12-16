cmake_minimum_required(VERSION 3.28)
project(trading_engine CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Guard rails: warnings are errors; sanitizers by option (build.sh runs the tests under them).
option(ENGINE_SANITIZE "AddressSanitizer + UndefinedBehaviorSanitizer" OFF)
option(ENGINE_TSAN "ThreadSanitizer" OFF)
# The same floating-point steps as Python (decide.cpp): no fused multiply-add.
add_compile_options(-ffp-contract=off)
add_compile_options(-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wsign-conversion -Wnull-dereference -Werror)
if(ENGINE_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all)
  add_link_options(-fsanitize=address,undefined)
endif()
if(ENGINE_TSAN)
  add_compile_options(-fsanitize=thread)
  add_link_options(-fsanitize=thread)
endif()

find_package(PkgConfig REQUIRED)
pkg_check_modules(SIMDJSON REQUIRED IMPORTED_TARGET simdjson)
find_package(OpenSSL REQUIRED)
find_package(Boost 1.83 REQUIRED)
find_package(Threads REQUIRED)

add_library(engine src/levels.cpp src/kalshi_book_feed.cpp src/polymarket_book_feed.cpp src/decide.cpp src/signing.cpp src/websocket.cpp src/orders.cpp src/http_client.cpp src/order_answers.cpp)
target_include_directories(engine PUBLIC include)
target_link_libraries(engine PUBLIC PkgConfig::SIMDJSON OpenSSL::SSL OpenSSL::Crypto Boost::headers Threads::Threads)

enable_testing()
find_package(GTest REQUIRED)
add_executable(engine_tests tests/test_fixed.cpp tests/test_levels.cpp tests/test_kalshi_book_feed.cpp tests/test_polymarket_book_feed.cpp tests/test_decide.cpp tests/test_signing.cpp tests/test_http_client.cpp)
target_link_libraries(engine_tests PRIVATE engine GTest::gtest_main)
include(GoogleTest)
gtest_discover_tests(engine_tests)

add_executable(replay_decide tools/replay_decide.cpp)
target_link_libraries(replay_decide PRIVATE engine)

add_executable(live_feed tools/live_feed.cpp)
target_link_libraries(live_feed PRIVATE engine)

# GCC's -O3 inlining reports a "potential null pointer dereference" inside Boost.Asio's scheduler: a
# false positive in a system header reached through inlining, so off for this file only.
set_source_files_properties(src/websocket.cpp src/http_client.cpp tests/test_http_client.cpp PROPERTIES COMPILE_OPTIONS "-Wno-null-dereference")

add_executable(order_bodies tools/order_bodies.cpp)
target_link_libraries(order_bodies PRIVATE engine)

add_executable(paper_watch tools/paper_watch.cpp)
target_link_libraries(paper_watch PRIVATE engine)

add_executable(rest_check tools/rest_check.cpp)
target_link_libraries(rest_check PRIVATE engine)

add_executable(order_answers tools/order_answers.cpp)
target_link_libraries(order_answers PRIVATE engine)
