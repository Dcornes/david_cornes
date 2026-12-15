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

add_library(engine src/levels.cpp src/kalshi_book_feed.cpp src/polymarket_book_feed.cpp src/decide.cpp)
target_include_directories(engine PUBLIC include)
target_link_libraries(engine PUBLIC PkgConfig::SIMDJSON)

enable_testing()
find_package(GTest REQUIRED)
add_executable(engine_tests tests/test_fixed.cpp tests/test_levels.cpp tests/test_kalshi_book_feed.cpp tests/test_polymarket_book_feed.cpp tests/test_decide.cpp)
target_link_libraries(engine_tests PRIVATE engine GTest::gtest_main)
include(GoogleTest)
gtest_discover_tests(engine_tests)

add_executable(replay_decide tools/replay_decide.cpp)
target_link_libraries(replay_decide PRIVATE engine)
