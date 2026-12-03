cmake_minimum_required(VERSION 3.14)
project(SensorDisSys VERSION 0.2.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Get dependencies
include(FetchContent)

FetchContent_Declare(
    asio
    GIT_REPOSITORY https://github.com/chriskohlhoff/asio.git
    GIT_TAG        asio-1-28-0
)
FetchContent_MakeAvailable(asio)

FetchContent_Declare(
    websocketpp
    GIT_REPOSITORY https://github.com/zaphoyd/websocketpp.git
    GIT_TAG        0.8.2
)
FetchContent_MakeAvailable(websocketpp)

FetchContent_Declare(
    nlohmann
    GIT_REPOSITORY https://github.com/nlohmann/json.git
    GIT_TAG        v3.11.3
)
set(JSON_BuildTests OFF CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(nlohmann)

add_executable(${PROJECT_NAME} src/main.cpp src/vec_utils.cpp src/vec_utils.h src/json_log.h)

add_executable(ConnectionServer
    connection_server/main.cpp
    connection_server/connection_server.cpp
    connection_server/connection_server.h
)

# Both binaries share the same dependencies and warnings.
foreach(target ${PROJECT_NAME} ConnectionServer)
    target_compile_definitions(${target} PRIVATE
        ASIO_STANDALONE
        _WEBSOCKETPP_CPP11_STL_
    )

    target_include_directories(${target} PRIVATE
        ${asio_SOURCE_DIR}/asio/include
        ${websocketpp_SOURCE_DIR}
        ${CMAKE_SOURCE_DIR}/src
    )

    target_link_libraries(${target} PRIVATE
        pthread
        nlohmann_json::nlohmann_json
    )

    target_compile_options(${target} PRIVATE
        -Wall -Wextra -Wpedantic -Wshadow -Wconversion
    )
endforeach()

# ---- optional tool: stern (live log viewer for the cluster) ----
# Not needed to build the project. Download it with:
#   cmake --build build --target stern
# The binary ends up in build/tools/stern. Change the version with -DSTERN_VERSION=...
set(STERN_VERSION "1.30.0" CACHE STRING "stern release to download")

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    set(_stern_os "linux")
elseif(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    set(_stern_os "darwin")
else()
    message(STATUS "stern target: no download for ${CMAKE_SYSTEM_NAME}; see https://github.com/stern/stern/releases")
endif()

if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|AMD64|amd64)$")
    set(_stern_arch "amd64")
elseif(CMAKE_SYSTEM_PROCESSOR MATCHES "^(aarch64|arm64|ARM64)$")
    set(_stern_arch "arm64")
endif()

if(_stern_os AND _stern_arch)
    set(_stern_base "stern_${STERN_VERSION}_${_stern_os}_${_stern_arch}")
    set(_stern_url "https://github.com/stern/stern/releases/download/v${STERN_VERSION}/${_stern_base}.tar.gz")
    set(_stern_dir "${CMAKE_BINARY_DIR}/tools")
    set(_stern_archive "${_stern_dir}/${_stern_base}.tar.gz")

    file(MAKE_DIRECTORY "${_stern_dir}")

    # Only downloads when build/tools/stern is missing.
    add_custom_command(
        OUTPUT "${_stern_dir}/stern"
        COMMAND curl -fsSL -o "${_stern_archive}" "${_stern_url}"
        COMMAND ${CMAKE_COMMAND} -E tar xzf "${_stern_archive}"
        COMMAND ${CMAKE_COMMAND} -E rm -f "${_stern_archive}"
        WORKING_DIRECTORY "${_stern_dir}"
        COMMENT "Downloading stern ${STERN_VERSION} (${_stern_os}/${_stern_arch})"
        VERBATIM
    )
    add_custom_target(stern DEPENDS "${_stern_dir}/stern")
endif()
