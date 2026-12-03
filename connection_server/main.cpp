#include "connection_server.h"
#include "json_log.h"
#include <cstdlib>
#include <string>

// usage: ConnectionServer [port] [nodes per ring]
// RING_LOOP=1 links the last ring back to the first (a loop instead of a chain)
int main(const int argc, const char *argv[]) {
    try {
        uint16_t port =
            (argc >= 2) ? static_cast<uint16_t>(std::stoi(argv[1])) : 5000;
        int per_ring = (argc >= 3) ? std::stoi(argv[2]) : 4;
        const char *loop = std::getenv("RING_LOOP");
        bool ring_loop = loop && std::string(loop) == "1";

        slog::info("starting", {{"port", port},
                                {"nodes_per_ring", per_ring},
                                {"ring_loop", ring_loop}});
        ConnectionServer server(per_ring, ring_loop);
        server.start(port);
    } catch (const std::exception &e) {
        slog::error("fatal", {{"error", e.what()}});
        return 1;
    }
    return 0;
}
