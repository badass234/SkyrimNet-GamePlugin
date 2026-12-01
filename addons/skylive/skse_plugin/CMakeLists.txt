find_package(Threads REQUIRED)

add_library(skylive_skse_bridge STATIC
    src/bridge_config.cpp
    src/cosave_codec.cpp
    src/npc_sight.cpp
    src/patron_voice.cpp
    src/runtime_bridge.cpp
    src/statue_proximity.cpp
)

target_include_directories(skylive_skse_bridge
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(skylive_skse_bridge
    PUBLIC
        skylive_core
        Threads::Threads
)

if (MSVC)
    target_compile_options(skylive_skse_bridge PRIVATE /W4 /utf-8)
else()
    target_compile_options(skylive_skse_bridge PRIVATE -Wall -Wextra -Wpedantic -Wno-missing-field-initializers)
endif()

option(SKYLIVE_BUILD_SKSE_DLL "Build Win64 CommonLibSSE-NG SkyLiveSKSE.dll plugin" OFF)
if (SKYLIVE_BUILD_SKSE_DLL)
    find_package(CommonLibSSE CONFIG REQUIRED)
    if (CMAKE_HOST_UNIX AND TARGET CommonLibSSE::CommonLibSSE)
        get_target_property(_cl_libs CommonLibSSE::CommonLibSSE INTERFACE_LINK_LIBRARIES)
        if (_cl_libs)
            string(REPLACE "Version.lib" "version.lib" _cl_libs "${_cl_libs}")
            set_target_properties(CommonLibSSE::CommonLibSSE PROPERTIES INTERFACE_LINK_LIBRARIES "${_cl_libs}")
        endif()
    endif()
    add_library(SkyLiveSKSE SHARED
        src/commonlib_backend.hpp
        src/commonlib_backend.cpp
        src/skse_main.cpp
    )
    target_compile_definitions(SkyLiveSKSE PRIVATE SKYLIVE_WITH_COMMONLIB)
    target_link_libraries(SkyLiveSKSE PRIVATE skylive_skse_bridge CommonLibSSE::CommonLibSSE)
endif()

add_executable(skylive_stage4_tests tests/stage4_tests.cpp)
target_link_libraries(skylive_stage4_tests PRIVATE skylive_skse_bridge skylive_core)

add_test(
    NAME skylive_stage4_tests
    COMMAND skylive_stage4_tests --root-dir ${CMAKE_CURRENT_SOURCE_DIR}/..
)
