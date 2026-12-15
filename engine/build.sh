#!/usr/bin/env bash
# Build and test the engine three ways (inside the trading-engine-dev container):
#   sanitized (AddressSanitizer + UndefinedBehaviorSanitizer, GCC), clang, and optimized release.
set -euo pipefail
cd "$(dirname "$0")"
run() {  # name, compiler, then cmake options
  local dir="build/$1" cxx="$2"; shift 2
  cmake -S . -B "$dir" -G Ninja -DCMAKE_CXX_COMPILER="$cxx" "$@" > /dev/null
  cmake --build "$dir"
  ctest --test-dir "$dir" --output-on-failure -j 4 | tail -3
}
run asan g++ -DCMAKE_BUILD_TYPE=Debug -DENGINE_SANITIZE=ON
run clang clang++-18 -DCMAKE_BUILD_TYPE=Debug
run release g++ -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS="-O3 -march=x86-64-v3"
