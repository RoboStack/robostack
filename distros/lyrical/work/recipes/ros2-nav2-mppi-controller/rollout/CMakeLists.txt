cmake_minimum_required(VERSION 3.20)
project(probe CXX)
find_package(ament_cmake REQUIRED)
find_package(nav2_mppi_controller REQUIRED)
find_package(xsimd REQUIRED)
find_package(xtensor REQUIRED)
link_directories("$ENV{PREFIX}/lib")  # for libraries the dependencies name as -l<name>
add_executable(probe probe.cpp)
target_compile_features(probe PRIVATE cxx_std_17)
# the same xtensor settings as the library: they decide how its arrays are allocated
if(NOT APPLE OR nav2_mppi_controller_VERSION VERSION_LESS 1.3)  # jazzy's macOS build has no xsimd
  target_compile_definitions(probe PRIVATE XTENSOR_USE_XSIMD XTENSOR_ENABLE_XSIMD)
endif()
if(CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64|AMD64")
  target_compile_options(probe PRIVATE -msse4.2 -mavx2 -mfma)
endif()
ament_target_dependencies(probe nav2_mppi_controller)
target_link_libraries(probe xtensor)
