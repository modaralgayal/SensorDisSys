#include <vector>
#include <string>

class ConnectionServer {
private:
	int n_nodes;
	std::vector<std::string> nodes;
	std::vector<std::vector<int>> topology;

public:
	void handle_join(std::string new_connection_uri);
};