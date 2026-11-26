# Cross-compilation CMake toolchain for Win64 via clang-cl + lld-link + xwin
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR AMD64)

set(XWIN_DIR "$ENV{XWIN_DIR}" CACHE PATH "Path to unpacked xwin CRT + WinSDK sysroot")
if (NOT XWIN_DIR)
    set(XWIN_DIR "/opt/xwin")
endif()

find_program(CLANG_CL_EXECUTABLE NAMES clang-cl clang-cl-18 clang-cl-19 REQUIRED)
find_program(LLD_LINK_EXECUTABLE NAMES lld-link lld-link-18 lld-link-19 REQUIRED)
find_program(LLVM_RC_EXECUTABLE NAMES llvm-rc llvm-rc-18)

find_program(LLVM_MT_EXECUTABLE NAMES llvm-mt llvm-mt-18 llvm-mt-19 HINTS /usr/lib/llvm-19/bin /usr/lib/llvm-18/bin REQUIRED)
set(CMAKE_MT "${LLVM_MT_EXECUTABLE}")
find_program(LLVM_LIB_EXECUTABLE NAMES llvm-lib llvm-lib-18 llvm-lib-19 HINTS /usr/lib/llvm-19/bin /usr/lib/llvm-18/bin REQUIRED)
set(CMAKE_AR "${LLVM_LIB_EXECUTABLE}" CACHE FILEPATH "" FORCE)

set(CMAKE_C_COMPILER "${CLANG_CL_EXECUTABLE}")
set(CMAKE_CXX_COMPILER "${CLANG_CL_EXECUTABLE}")
set(CMAKE_LINKER "${LLD_LINK_EXECUTABLE}")
if (LLVM_RC_EXECUTABLE)
    set(CMAKE_RC_COMPILER "${LLVM_RC_EXECUTABLE}")
endif()

set(CMAKE_C_FLAGS_INIT "--target=x86_64-pc-windows-msvc /imsvc${XWIN_DIR}/crt/include /imsvc${XWIN_DIR}/sdk/include/ucrt /imsvc${XWIN_DIR}/sdk/include/um /imsvc${XWIN_DIR}/sdk/include/shared")
set(CMAKE_CXX_FLAGS_INIT "--target=x86_64-pc-windows-msvc /imsvc${XWIN_DIR}/crt/include /imsvc${XWIN_DIR}/sdk/include/ucrt /imsvc${XWIN_DIR}/sdk/include/um /imsvc${XWIN_DIR}/sdk/include/shared -Xclang -fdelayed-template-parsing -Wno-invalid-offsetof")
set(CMAKE_SHARED_LINKER_FLAGS_INIT "/libpath:${XWIN_DIR}/crt/lib/x86_64 /libpath:${XWIN_DIR}/sdk/lib/ucrt/x86_64 /libpath:${XWIN_DIR}/sdk/lib/um/x86_64")
set(CMAKE_EXE_LINKER_FLAGS_INIT "/libpath:${XWIN_DIR}/crt/lib/x86_64 /libpath:${XWIN_DIR}/sdk/lib/ucrt/x86_64 /libpath:${XWIN_DIR}/sdk/lib/um/x86_64")
