#include <cstdlib>
#include <algorithm>

template <typename Edge>
std::vector<std::vector<int>> build_topology(int n, Edge edge) {
	std::vector<std::vector<int>> A(n, std::vector<int>(n, 0));
	for (int u = 0; u < n; u++)
		for (int v = 0; v < n; v++)
			A[u][v] = edge(u, v);
	return A;
}

void ConnectionServer::handle_join(std::string new_connection_uri) {
	n_nodes++;
	nodes.push_back(new_connection_uri);

	if (n_nodes <= 5) {
		// use clique topology when n_nodes <= 5 (arbitrary)
		topology = build_topology(n_nodes, [](int u, int v) { return u != v; }):
	} else {
		// general case for topology when n_nodes > 5:

		// arbitrary again: divide n_nodes by 4 to get rings of 4 nodes:
		int R = n_nodes / 4; // rings
		int e = n_nodes % 4; // leftover nodes

		// assignment constraints

		// what ring is node u in?
		auto ring = [&](int u) { return std::min(u / 4, R - 1); };
		// node u position within its ring
		auto pos = [&](int u) { return u - 4 * ring(u); };
		// how many nodes does ring r have?
		auto ring_size = [&](int r) { return r == R - 1 ? 4 + e : 4; };
		// are u and v in the same ring and neighbors?
		auto same_ring_adjacent = [&](int u, int v) { 
			if (ring(u) != ring(v)) return false;
			int s = ring_size(ring(u)); // # of nodes in this ring
			int d = (pos(u) - pos(v) + s) % s; // steps from v towards u with wraparound
			return d == 1 || d == s - 1;
		};
		// are the rings of u and v adjacent?
		auto adjacent_rings = [&](int u, int v) { return(std::abs(ring(u) - ring(v)) == 1); };
		// all together:
		auto edge = [&](int u, int v) { return( u != v && (same_ring_adjacent(u, v) || adjacent_rings(u, v))); };

		topology = build_topology(n_nodes, edge);
	}

	// update all nodes about it:
	// a node's relevant topology is now encoded in a column of the topology matrix
	// we simply generate a vector filtered by the topology column from the peers list
	// then send that in the desired message format
	// repeat for all nodes in the node vector

}