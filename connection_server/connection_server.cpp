#include "connection_server.h"
#include "json_log.h"
#include <algorithm>
#include <cstdlib>
#include <nlohmann/json.hpp>
using nlohmann::json;

template <typename Edge>
std::vector<std::vector<int>> build_topology(int n, Edge edge) {
    std::vector<std::vector<int>> A(n, std::vector<int>(n, 0));
    for (int u = 0; u < n; u++)
        for (int v = 0; v < n; v++)
            A[u][v] = edge(u, v);
    return A;
}

ConnectionServer::ConnectionServer(int per_ring)
    : signals(io_loop, SIGINT, SIGTERM), nodes_per_ring(per_ring) {
    server.clear_access_channels(websocketpp::log::alevel::all);
    server.clear_error_channels(websocketpp::log::elevel::all);
    server.init_asio(&io_loop);
    server.set_reuse_addr(true);

    server.set_message_handler([this](Connection hdl, Server::message_ptr msg) {
        handle_message(hdl, msg);
    });
    server.set_close_handler([this](Connection hdl) {
        // node failures are not handled yet, the node stays in the topology
        auto it = node_ids.find(hdl);
        if (it != node_ids.end())
            slog::warn("node disconnected", {{"id", it->second}});
    });
}

void ConnectionServer::start(uint16_t port) {
    signals.async_wait([this](const asio::error_code &ec, int) {
        if (!ec)
            io_loop.stop();
    });

    server.listen(port);
    server.start_accept();
    slog::info("listening",
               {{"port", port}, {"nodes_per_ring", nodes_per_ring}});
    server.run();
    slog::info("stopped");
}

void ConnectionServer::handle_message(Connection hdl, Server::message_ptr msg) {
    try {
        json parsed = json::parse(msg->get_payload());
        std::string type = parsed.at("type").get<std::string>();

        if (type == "join")
            handle_join(hdl, parsed.at("uri").get<std::string>());
        else
            slog::warn("unknown message type", {{"type", type}});
    } catch (const std::exception &e) {
        slog::error("invalid message", {{"error", e.what()}});
    }
}

void ConnectionServer::handle_join(Connection hdl,
                                   std::string new_connection_uri) {
    node_ids[hdl] = n_nodes;
    n_nodes++;
    nodes.push_back(new_connection_uri);
    connections.push_back(hdl);
    slog::info(
        "node joined",
        {{"id", n_nodes - 1}, {"uri", new_connection_uri}, {"nodes", n_nodes}});

    std::vector<int> rings(n_nodes, 0); // node u's ring, all 0 for the clique
    if (n_nodes <= 5) {
        // use clique topology when n_nodes <= 5 (arbitrary)
        topology = build_topology(n_nodes, [](int u, int v) { return u != v; });
    } else {
        // general case for topology when n_nodes > 5:

        // arbitrary again: divide n_nodes into rings of k nodes:
        int k = nodes_per_ring;
        int R = n_nodes / k; // rings
        int e = n_nodes % k; // leftover nodes

        // assignment constraints

        // what ring is node u in?
        auto ring = [&](int u) { return std::min(u / k, R - 1); };
        // node u position within its ring
        auto pos = [&](int u) { return u - k * ring(u); };
        // how many nodes does ring r have?
        auto ring_size = [&](int r) { return r == R - 1 ? k + e : k; };
        // are u and v in the same ring and neighbors?
        auto same_ring_adjacent = [&](int u, int v) {
            if (ring(u) != ring(v))
                return false;
            int s = ring_size(ring(u)); // # of nodes in this ring
            int d = (pos(u) - pos(v) + s) %
                    s; // steps from v towards u with wraparound
            return d == 1 || d == s - 1;
        };
        // are the rings of u and v adjacent?
        auto adjacent_rings = [&](int u, int v) {
            return (std::abs(ring(u) - ring(v)) == 1);
        };
        // all together:
        auto edge = [&](int u, int v) {
            return (u != v &&
                    (same_ring_adjacent(u, v) || adjacent_rings(u, v)));
        };

        topology = build_topology(n_nodes, edge);
        for (int u = 0; u < n_nodes; u++)
            rings[u] = ring(u);
    }

    // update all nodes about it:
    // a node's relevant topology is encoded in a column of the topology matrix,
    // so filter the node list by that column. only lower ids are kept, because
    // the node with the higher id is the one that dials the link
    auto peers_of = [&](int u) {
        std::vector<std::string> peers;
        for (int v = 0; v < u; v++)
            if (topology[v][u])
                peers.push_back(nodes[v]);
        return peers;
    };

    epoch++;
    for (int u = 0; u < n_nodes; u++) {
        json update = {{"type", "topology"},
                       {"epoch", epoch},
                       {"id", u},
                       {"ring", rings[u]},
                       {"peers", peers_of(u)}};
        websocketpp::lib::error_code ec;
        server.send(connections[u], update.dump(),
                    websocketpp::frame::opcode::text, ec);
        if (ec)
            slog::warn("send failed", {{"id", u}, {"error", ec.message()}});
    }
    slog::info("topology sent", {{"epoch", epoch}, {"nodes", n_nodes}});
}
