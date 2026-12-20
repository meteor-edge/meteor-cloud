cmake_minimum_required(VERSION 3.16)
project(meteorcloud VERSION 0.1.0 LANGUAGES CXX)

# MeteorCloud SDK for C++17 on Linux: libcurl for HTTP, nlohmann/json for JSON.
option(METEORCLOUD_BUILD_TESTS "Build the unit and integration tests (needs GoogleTest)" ON)
option(METEORCLOUD_BUILD_EXAMPLES "Build the examples" ON)
option(METEORCLOUD_BUILD_CONFORMANCE "Build the conformance runner" ON)
option(METEORCLOUD_WERROR "Treat compiler warnings in the SDK as errors" OFF)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(CURL REQUIRED)
find_package(nlohmann_json 3.9 REQUIRED)
find_package(Threads REQUIRED)

add_library(meteorcloud
  src/client.cpp
  src/commands.cpp
  src/config.cpp
  src/live.cpp
  src/errors.cpp
  src/models.cpp
  src/streams.cpp
  src/token.cpp
  src/transport.cpp
  src/util.cpp
  src/ws.cpp
)
add_library(meteorcloud::meteorcloud ALIAS meteorcloud)
target_include_directories(meteorcloud PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>)
target_link_libraries(meteorcloud PUBLIC nlohmann_json::nlohmann_json PRIVATE CURL::libcurl Threads::Threads)
target_compile_definitions(meteorcloud PRIVATE METEORCLOUD_VERSION="${PROJECT_VERSION}")
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(meteorcloud PRIVATE -Wall -Wextra -Wpedantic $<$<BOOL:${METEORCLOUD_WERROR}>:-Werror>)
endif()

include(GNUInstallDirs)
install(TARGETS meteorcloud EXPORT meteorcloudTargets
  ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
  LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR})
install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
install(EXPORT meteorcloudTargets NAMESPACE meteorcloud:: DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/meteorcloud)
include(CMakePackageConfigHelpers)
file(WRITE ${CMAKE_CURRENT_BINARY_DIR}/meteorcloudConfig.cmake [=[
include(CMakeFindDependencyMacro)
find_dependency(CURL)
find_dependency(nlohmann_json 3.9)
find_dependency(Threads)
include("${CMAKE_CURRENT_LIST_DIR}/meteorcloudTargets.cmake")
]=])
write_basic_package_version_file(${CMAKE_CURRENT_BINARY_DIR}/meteorcloudConfigVersion.cmake COMPATIBILITY SameMinorVersion)
install(FILES ${CMAKE_CURRENT_BINARY_DIR}/meteorcloudConfig.cmake ${CMAKE_CURRENT_BINARY_DIR}/meteorcloudConfigVersion.cmake
  DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/meteorcloud)

if(METEORCLOUD_BUILD_CONFORMANCE)
  add_executable(meteorcloud-conformance-runner conformance/runner.cpp)
  target_link_libraries(meteorcloud-conformance-runner PRIVATE meteorcloud CURL::libcurl)
endif()

if(METEORCLOUD_BUILD_EXAMPLES)
  add_executable(heating-sim examples/heating-sim/main.cpp examples/heating-sim/sim.cpp)
  target_link_libraries(heating-sim PRIVATE meteorcloud)
  add_executable(thermostat examples/thermostat/main.cpp)
  target_link_libraries(thermostat PRIVATE meteorcloud)
endif()

if(METEORCLOUD_BUILD_TESTS)
  enable_testing()
  find_package(GTest REQUIRED)
  add_executable(meteorcloud-unit-tests
    tests/config_test.cpp
    tests/token_test.cpp
    tests/client_test.cpp
    tests/commands_test.cpp
    tests/live_test.cpp
    tests/ws_fake.cpp
    tests/fake_server.cpp
  )
  target_link_libraries(meteorcloud-unit-tests PRIVATE meteorcloud GTest::gtest_main Threads::Threads)
  target_include_directories(meteorcloud-unit-tests PRIVATE src)
  add_test(NAME unit COMMAND meteorcloud-unit-tests)
  set_tests_properties(unit PROPERTIES LABELS unit)

  add_executable(meteorcloud-integration-tests tests/integration_test.cpp tests/plane.cpp examples/heating-sim/sim.cpp)
  target_link_libraries(meteorcloud-integration-tests PRIVATE meteorcloud GTest::gtest_main CURL::libcurl Threads::Threads)
  target_compile_definitions(meteorcloud-integration-tests PRIVATE
    METEORCLOUD_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}")
  add_test(NAME integration COMMAND meteorcloud-integration-tests)
  set_tests_properties(integration PROPERTIES LABELS integration)

  if(METEORCLOUD_BUILD_EXAMPLES)
    add_executable(heating-sim-test examples/heating-sim/sim_test.cpp examples/heating-sim/sim.cpp)
    target_link_libraries(heating-sim-test PRIVATE meteorcloud GTest::gtest_main)
    add_test(NAME heating-sim COMMAND heating-sim-test)
    set_tests_properties(heating-sim PROPERTIES LABELS unit)
    add_executable(thermostat-test examples/thermostat/thermostat_test.cpp)
    target_link_libraries(thermostat-test PRIVATE meteorcloud GTest::gtest_main)
    add_test(NAME thermostat COMMAND thermostat-test)
    set_tests_properties(thermostat PROPERTIES LABELS unit)
  endif()
endif()
