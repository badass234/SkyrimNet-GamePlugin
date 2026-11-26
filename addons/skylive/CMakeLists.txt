cmake_minimum_required(VERSION 3.22)
project(SkyLive VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

add_library(skylive_core STATIC
    src/types.cpp
    src/json.cpp
    src/yaml_lite.cpp
    src/factions.cpp
    src/road_graph.cpp
    src/smart_terrain.cpp
    src/offline_combat.cpp
    src/world_tasks.cpp
    src/migration.cpp
    src/chronicle.cpp
    src/serialization.cpp
    src/simulation.cpp
)

target_include_directories(skylive_core
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

if (MSVC)
    target_compile_options(skylive_core PRIVATE /W4 /utf-8)
else()
    target_compile_options(skylive_core PRIVATE -Wall -Wextra -Wpedantic -Wno-missing-field-initializers)
endif()

add_executable(skylive_cli apps/skylive_cli.cpp)
target_link_libraries(skylive_cli PRIVATE skylive_core)

add_executable(skylive_tests tests/skylive_tests.cpp)
target_link_libraries(skylive_tests PRIVATE skylive_core)

enable_testing()
add_test(NAME skylive_tests COMMAND skylive_tests --data-dir ${CMAKE_CURRENT_SOURCE_DIR}/data --config-dir ${CMAKE_CURRENT_SOURCE_DIR}/configs)

add_subdirectory(skse_plugin)
