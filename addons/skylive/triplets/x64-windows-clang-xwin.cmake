set(VCPKG_TARGET_ARCHITECTURE x64)
set(VCPKG_CRT_LINKAGE dynamic)
set(VCPKG_LIBRARY_LINKAGE static)
set(VCPKG_BUILD_TYPE release)

# VCPKG_CMAKE_SYSTEM_NAME intentionally left empty: vcpkg treats empty as the native
# 'windows' platform, so ports like commonlibsse-ng ("windows & x64") are accepted.
set(VCPKG_CHAINLOAD_TOOLCHAIN_FILE "${CMAKE_CURRENT_LIST_DIR}/../skse_plugin/cmake/toolchain-clang-cl-xwin.cmake")
set(VCPKG_ENV_PASSTHROUGH XWIN_DIR)
