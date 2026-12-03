#include <algorithm>
#include <cstdint>
#include <map>
#include <random>
#include <set>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>
using nlohmann::json;

#include "json_log.h"
#include "vec_utils.h"

// ASIO_STANDALONE is defined by CMakeLists.txt
#include <websocketpp/config/asio_no_tls.hpp>
#include <websocketpp/config/asio_no_tls_client.hpp>
#include <websocketpp/server.hpp>
#include <websocketpp/client.hpp>
#include <websocketpp/common/connection_hdl.hpp>

// Define some aliases for easier readability
using Server = websocketpp::server<websocketpp::config::asio>;
using Client = websocketpp::client<websocketpp::config::asio_client>;
using Connection = websocketpp::connection_hdl;
using ConnectionCompare = std::owner_less<Connection>; // because Connection is a weak pointer under the hood, and sets don't like that

namespace {
constexpr int kRetryBaseMs = 1000;  // first reconnect delay
constexpr int kRetryMaxMs = 30000;  // backoff cap
}

class SwarmNode {
private:
    asio::io_context m_io_loop;   // shared single thread event loop
    asio::signal_set m_signals;   // SIGINT / SIGTERM -> clean shutdown
    Client m_client;              // outbound connections (this node dials its peers)
    Server m_server;              // inbound connections (peers dial this node)

    // Open connections, split by direction: each one must be sent through the endpoint that owns it.
    std::set<Connection, ConnectionCompare> m_inbound_open;
    std::set<Connection, ConnectionCompare> m_outbound_open;
    // Outbound connections we are responsible for (pending or open), mapped to their peer URI.
    std::map<Connection, std::string, ConnectionCompare> m_outbound;
    // Consecutive failed attempts per peer URI, used for exponential backoff.
    std::map<std::string, int> m_retry_attempts;

    std::set<std::string> m_peers_uri; // a set of peer URIs to connect to

    // a dummy set of weights for initial testing. Should be a separate class in the future.
    std::vector<double> m_weights;
    std::vector<double> running_sum_lambda; // Push sum of all weights that THIS node has sent to far.
    double step_size = 0.05; // This is how much the difference incoming weights affect
                            // the vector.

    json j;

    size_t peer_count() const { return m_inbound_open.size() + m_outbound_open.size(); }

    // Node's own weights
    void generate_weights(int feature_count) {
        std::random_device rdev;
        std::mt19937 gen(rdev());
        std::normal_distribution<> dist(0.0, 1.0);
        for (int i = 0; i < feature_count; i++) {
            m_weights.push_back(dist(gen));
        }

        j["m_weights"] = m_weights;
    }

    void send_text(Connection peer, const std::string& payload, bool outbound) {
        websocketpp::lib::error_code ec;
        if (outbound)
            m_client.send(peer, payload, websocketpp::frame::opcode::text, ec);
        else
            m_server.send(peer, payload, websocketpp::frame::opcode::text, ec);

        if (ec) {
            slog::warn("send failed", {{"direction", outbound ? "outbound" : "inbound"},
                                       {"error", ec.message()}});
        }
    }

    void broadcast() {
        m_server.set_timer(
            5000, [this](websocketpp::lib::error_code const& error) {
                if (error) {
                    slog::error("broadcast timer failed", {{"error", error.message()}});
                    return;
                }
                if (peer_count() > 0) {
                    j["m_weights"] = m_weights;
                    const std::string payload = j.dump();
                    slog::info("broadcast", {{"peers", peer_count()}, {"weights", m_weights}});
                    slog::debug("broadcast payload", {{"payload", j}});

                    for (Connection peer : m_inbound_open) send_text(peer, payload, false);
                    for (Connection peer : m_outbound_open) send_text(peer, payload, true);
                }
                this->broadcast(); // create infinite loop by recursing
        });
    }

    // ---- inbound connections (peers dialled us) ----

    void on_inbound_open(Connection peer) {
        m_inbound_open.insert(peer);
        slog::info("peer connected", {{"direction", "inbound"}, {"peers", peer_count()}});
    }

    void on_inbound_close(Connection peer) {
        m_inbound_open.erase(peer);
        slog::info("peer disconnected", {{"direction", "inbound"}, {"peers", peer_count()}});
    }

    // ---- outbound connections (this node dials a peer) ----

    // Dial a peer. Called at startup and again from schedule_reconnect().
    void connect_peer(const std::string& uri) {
        websocketpp::lib::error_code ec;
        Client::connection_ptr con = m_client.get_connection(uri, ec);
        if (ec) {
            slog::error("invalid peer uri", {{"uri", uri}, {"error", ec.message()}});
            schedule_reconnect(uri);
            return;
        }

        Connection hdl(con);
        m_outbound[hdl] = uri;
        slog::info("dialing peer", {{"direction", "outbound"}, {"uri", uri},
                                    {"attempt", m_retry_attempts[uri] + 1}});
        m_client.connect(con);
    }

    void on_outbound_open(Connection peer) {
        auto it = m_outbound.find(peer);
        if (it == m_outbound.end()) return;

        m_retry_attempts.erase(it->second); // link is healthy again, reset backoff
        m_outbound_open.insert(peer);
        slog::info("peer connected", {{"direction", "outbound"}, {"uri", it->second},
                                      {"peers", peer_count()}});
    }

    void on_outbound_fail(Connection peer) {
        std::string reason = "connection failed";
        websocketpp::lib::error_code ec;
        Client::connection_ptr con = m_client.get_con_from_hdl(peer, ec);
        if (!ec && con) reason = con->get_ec().message();
        on_outbound_lost(peer, reason);
    }

    // Called on close or failure. Stops tracking the connection and schedules a reconnect.
    // The second call for the same connection (close after fail) finds nothing and returns.
    void on_outbound_lost(Connection peer, const std::string& reason) {
        auto it = m_outbound.find(peer);
        if (it == m_outbound.end()) return;

        const std::string uri = it->second;
        m_outbound.erase(it);
        m_outbound_open.erase(peer);
        slog::warn("peer link lost", {{"direction", "outbound"}, {"uri", uri},
                                      {"reason", reason}, {"peers", peer_count()}});
        schedule_reconnect(uri);
    }

    void schedule_reconnect(const std::string& uri) {
        const int attempt = ++m_retry_attempts[uri];
        const int shift = std::min(attempt - 1, 5);
        const int delay_ms = std::min(kRetryBaseMs << shift, kRetryMaxMs);

        slog::warn("reconnecting", {{"uri", uri}, {"attempt", attempt}, {"delay_ms", delay_ms}});
        m_client.set_timer(delay_ms, [this, uri](websocketpp::lib::error_code const& ec) {
            if (ec) return;
            connect_peer(uri);
        });
    }

    // ---- messages (both directions) ----

    template <typename MsgPtr>
    void handle_message(const MsgPtr& msg, const char* direction) {
        try {
            json parsed = json::parse(msg->get_payload());
            std::vector<double> payload = parsed.at("m_weights").get<std::vector<double>>();

            m_weights = calc_lambda_running_sum(payload, m_weights, step_size);
            slog::info("weights updated", {{"direction", direction}, {"weights", m_weights}});
        } catch (const std::exception& e) {
            slog::error("invalid message", {{"direction", direction}, {"error", e.what()}});
        }
    }

    void install_signal_handlers() {
        m_signals.async_wait([this](const asio::error_code& ec, int signo) {
            if (ec) return;
            slog::info("shutdown requested", {{"signal", signo}, {"peers", peer_count()}});
            m_io_loop.stop(); // makes m_server.run() return
        });
    }

public:
    explicit SwarmNode(std::set<std::string> peers = {})
        : m_signals(m_io_loop, SIGINT, SIGTERM), m_peers_uri(std::move(peers)) {
        generate_weights(3); // generate a vector of three weights for now

        // Silence websocketpp's own access and error output (it writes plain text to stdout).
        // Connection problems are logged by our handlers below instead.
        m_server.clear_access_channels(websocketpp::log::alevel::all);
        m_server.clear_error_channels(websocketpp::log::elevel::all);
        m_client.clear_access_channels(websocketpp::log::alevel::all);
        m_client.clear_error_channels(websocketpp::log::elevel::all);

        m_server.init_asio(&m_io_loop);
        m_client.init_asio(&m_io_loop);
        // Allow re-binding the port right after a restart, while old sockets are still in TIME_WAIT.
        m_server.set_reuse_addr(true);

        m_server.set_open_handler([this](Connection peer) { on_inbound_open(peer); });
        m_server.set_close_handler([this](Connection peer) { on_inbound_close(peer); });
        m_server.set_message_handler([this](Connection, Server::message_ptr msg) {
            handle_message(msg, "inbound");
        });

        m_client.set_open_handler([this](Connection peer) { on_outbound_open(peer); });
        m_client.set_close_handler([this](Connection peer) { on_outbound_lost(peer, "closed"); });
        m_client.set_fail_handler([this](Connection peer) { on_outbound_fail(peer); });
        m_client.set_message_handler([this](Connection, Client::message_ptr msg) {
            handle_message(msg, "outbound");
        });
    }

    void start(uint16_t port) {
        install_signal_handlers();

        m_server.listen(port);
        m_server.start_accept();
        slog::info("listening", {{"port", port}});

        for (const std::string& peer_uri : m_peers_uri)
            connect_peer(peer_uri);

        broadcast();
        m_server.run();
        slog::info("stopped");
    }
};

int main(const int argc, const char* argv[]) {
    try {
        uint16_t port = (argc >= 2) ? static_cast<uint16_t>(std::stoi(argv[1])) : 5000; // default to port 5000
        std::set<std::string> peers_uri;
        for (int i = 2; i < argc; i++)
            peers_uri.insert(argv[i]);

        slog::info("starting", {{"port", port}, {"peers", peers_uri}});
        SwarmNode node(std::move(peers_uri));
        node.start(port);
    } catch (const std::exception& e) {
        slog::error("fatal", {{"error", e.what()}});
        return 1;
    }

    return 0;
}
