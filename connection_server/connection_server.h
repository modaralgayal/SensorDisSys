#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include <websocketpp/config/asio_no_tls.hpp>
#include <websocketpp/server.hpp>

using Server = websocketpp::server<websocketpp::config::asio>;
using Connection = websocketpp::connection_hdl;
using ConnectionCompare = std::owner_less<Connection>;

class ConnectionServer {
  private:
    asio::io_context io_loop;
    asio::signal_set signals;
    Server server;

    int nodes_per_ring;
    int epoch = 0;
    int n_nodes = 0;
    std::vector<std::string> nodes;      // node i's uri, peers dial this
    std::vector<Connection> connections; // node i's socket to us
    std::map<Connection, int, ConnectionCompare> node_ids;
    std::vector<std::vector<int>> topology;

    void handle_message(Connection hdl, Server::message_ptr msg);

  public:
    explicit ConnectionServer(int per_ring);
    void handle_join(Connection hdl, std::string new_connection_uri);
    void start(uint16_t port);
};
