#pragma once

#include <cstdint>
#include <unordered_map>
#include <utility>
#include <vector>

namespace skylive {

struct RoadNode {
    uint32_t id = 0;
    double x = 0.0;
    double y = 0.0;
};

struct RoadEdge {
    uint32_t u = 0;
    uint32_t v = 0;
    double dist = 0.0;
    bool is_bridge = false;
    bool is_ferry = false;
};

struct RoadNeighbor {
    uint32_t to_idx = 0;
    double dist = 0.0;
    bool is_bridge = false;
    bool is_ferry = false;
};

class RoadGraph {
public:
    void clear();
    void load(std::vector<RoadNode> nodes, std::vector<RoadEdge> edges);

    size_t node_count() const { return nodes_.size(); }
    size_t edge_count() const { return edges_.size(); }
    bool empty() const { return nodes_.empty(); }

    int32_t find_index_by_id(uint32_t road_id) const;
    int32_t nearest_node_index(double x, double y) const;
    const RoadNode& node(uint32_t idx) const { return nodes_[idx]; }
    const std::vector<RoadNode>& nodes() const { return nodes_; }
    const std::vector<RoadEdge>& edges() const { return edges_; }
    const std::vector<RoadNeighbor>& neighbors(uint32_t idx) const { return adj_[idx]; }

    // Finds path of road node indices [src_idx ... dst_idx], using an internal LRU/hash cache.
    const std::vector<uint32_t>& find_path(uint32_t src_idx, uint32_t dst_idx) const;
    double path_distance(uint32_t src_idx, uint32_t dst_idx) const;
    size_t count_connected_components() const;
    bool is_ferry_segment(uint32_t idx_a, uint32_t idx_b) const;

private:
    std::vector<RoadNode> nodes_;
    std::vector<RoadEdge> edges_;
    std::unordered_map<uint32_t, uint32_t> id_to_idx_;
    std::vector<std::vector<RoadNeighbor>> adj_;

    mutable std::unordered_map<uint64_t, std::vector<uint32_t>> path_cache_;
};

}  // namespace skylive
