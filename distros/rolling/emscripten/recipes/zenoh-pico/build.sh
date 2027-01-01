#!/usr/bin/env bash
set -eo pipefail

unset -f cmake || true

mkdir -p build
cd build

if [[ $target_platform =~ emscripten.* ]]; then
  cat > "$SRC_DIR/__vinca_shared_lib_patch.cmake" <<'EOF'
set_property(GLOBAL PROPERTY TARGET_SUPPORTS_SHARED_LIBS TRUE)
set(CMAKE_SHARED_LIBRARY_CREATE_C_FLAGS "-s ASSERTIONS=1 -s SIDE_MODULE=1 -sWASM_BIGINT -s ALLOW_MEMORY_GROWTH=1 ")
EOF

  emcmake cmake .. \
    -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DCMAKE_TOOLCHAIN_FILE="$BUILD_PREFIX/opt/emsdk/upstream/emscripten/cmake/Modules/Platform/Emscripten.cmake" \
    -DCMAKE_CROSSCOMPILING_EMULATOR="$BUILD_PREFIX/bin/node" \
    -DCMAKE_PROJECT_INCLUDE="$SRC_DIR/__vinca_shared_lib_patch.cmake" \
    -DZP_PLATFORM=emscripten \
    -DBUILD_SHARED_LIBS=ON \
    -DZ_FEATURE_MULTI_THREAD=0 \
    -DZ_FEATURE_LINK_WS=1 \
    -DZ_FEATURE_LINK_TCP=0 \
    -DZ_FEATURE_LINK_UDP_MULTICAST=0 \
    -DZ_FEATURE_LINK_UDP_UNICAST=0 \
    -DZ_FEATURE_SCOUTING_UDP=0 \
    -DZ_FEATURE_LOCAL_SUBSCRIBER=1 \
    -DZ_FEATURE_LOCAL_QUERYABLE=1 \
    -DCMAKE_EXE_LINKER_FLAGS="-sALLOW_MEMORY_GROWTH=1" \
    -DBUILD_EXAMPLES=OFF \
    -DBUILD_TESTING=OFF
else
  cmake .. \
    -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DBUILD_SHARED_LIBS=ON \
    -DZ_FEATURE_MULTI_THREAD=1 \
    -DZ_FEATURE_LINK_WS=1 \
    -DZ_BUILD_EXAMPLES=OFF \
    -DZ_BUILD_TESTS=OFF
fi

cmake --build . -j"${CPU_COUNT}"
cmake --install .
