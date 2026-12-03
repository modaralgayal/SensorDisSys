#include "connection_server.h"
#include "json_log.h"
#include <string>

// usage: ConnectionServer [port] [nodes per ring]
int main(const int argc, const char *argv[]) {
    try {
        uint16_t port =
            (argc >= 2) ? static_cast<uint16_t>(std::stoi(argv[1])) : 5000;
        int per_ring = (argc >= 3) ? std::stoi(argv[2]) : 4;

        slog::info("starting", {{"port", port}, {"nodes_per_ring", per_ring}});
        ConnectionServer server(per_ring);
        server.start(port);
    } catch (const std::exception &e) {
        slog::error("fatal", {{"error", e.what()}});
        return 1;
    }
    return 0;
}
