# syntax=docker/dockerfile:1

# ---- build stage: compiler and CMake, discarded after the build ----
FROM gcc:12-bookworm AS build

RUN apt-get update \
 && apt-get install -y --no-install-recommends cmake curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /usr/src/app

# Configure with placeholder sources first. FetchContent downloads the
# dependencies at configure time, so this layer stays cached until
# CMakeLists.txt changes, and editing src/ only rebuilds our own code.
COPY CMakeLists.txt .
RUN mkdir src connection_server \
 && touch src/main.cpp src/vec_utils.cpp src/vec_utils.h src/json_log.h \
          connection_server/main.cpp connection_server/connection_server.cpp connection_server/connection_server.h \
 && cmake -B build -DCMAKE_BUILD_TYPE=Release

COPY src ./src
COPY connection_server ./connection_server
RUN cmake --build build --target SensorDisSys ConnectionServer -j"$(nproc)"

# stern (log viewer) is downloaded by the same CMake target as on the host.
RUN cmake --build build --target stern

# ---- runtime stage: just the binary and the C++ runtime library ----
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/src/app/build/SensorDisSys /usr/local/bin/SensorDisSys
COPY --from=build /usr/src/app/build/ConnectionServer /usr/local/bin/ConnectionServer
COPY --from=build /usr/src/app/build/tools/stern /usr/local/bin/stern

# Run as an unprivileged numeric UID (checked by Kubernetes runAsNonRoot).
USER 10001

ENV LOG_LEVEL=info
EXPOSE 5000

# One image, two roles:
#   swarm node:        SensorDisSys <port> [peer-uri ...]   (the default)
#   connection server: ConnectionServer <port> [ring size]  (override the entrypoint,
#                      e.g. "command: [ConnectionServer]" in Kubernetes)
ENTRYPOINT ["SensorDisSys"]
CMD ["5000"]
