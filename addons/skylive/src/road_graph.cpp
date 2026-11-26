#include "skylive/road_graph.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>

namespace skylive {

void RoadGraph::clear() {
    nodes_.clear();
    edges_.clear();
    id_to_idx_.clear();
    adj_.clear();
    path_cache_.clear();
}

void RoadGraph::load(std::vector<RoadNode> nodes, std::vector<RoadEdge> edges) {
    clear();
    nodes_ = std::move(nodes);
    edges_ = std::move(edges);
    id_to_idx_.reserve(nodes_.size());
    for (uint32_t i = 0; i < nodes_.size(); ++i) {
        id_to_idx_[nodes_[i].id] = i;
    }
    adj_.resize(nodes_.size());
    for (const auto& e : edges_) {
        auto itu = id_to_idx_.find(e.u);
        auto itv = id_to_idx_.find(e.v);
        if (itu == id_to_idx_.end() || itv == id_to_idx_.end()) continue;
        const uint32_t iu = itu->second;
        const uint32_t iv = itv->second;
        adj_[iu].push_back(RoadNeighbor{iv, e.dist, e.is_bridge, e.is_ferry});
        adj_[iv].push_back(RoadNeighbor{iu, e.dist, e.is_bridge, e.is_ferry});
    }
}

int32_t RoadGraph::find_index_by_id(uint32_t road_id) const {
    auto it = id_to_idx_.find(road_id);
    return it == id_to_idx_.end() ? -1 : static_cast<int32_t>(it->second);
}

int32_t RoadGraph::nearest_node_index(double x, double y) const {
    if (nodes_.empty()) return -1;
    uint32_t best_idx = 0;
    double best_d2 = std::numeric_limits<double>::max();
    for (uint32_t i = 0; i < nodes_.size(); ++i) {
        double dx = x - nodes_[i].x;
        double dy = y - nodes_[i].y;
        double d2 = dx * dx + dy * dy;
        if (d2 < best_d2) {
            best_d2 = d2;
            best_idx = i;
        }
    }
    return static_cast<int32_t>(best_idx);
}

const std::vector<uint32_t>& RoadGraph::find_path(uint32_t src_idx, uint32_t dst_idx) const {
    static const std::vector<uint32_t> kEmpty{};
    if (src_idx >= nodes_.size() || dst_idx >= nodes_.size()) return kEmpty;

    const uint64_t key = (static_cast<uint64_t>(src_idx) << 32) | static_cast<uint64_t>(dst_idx);
    if (auto it = path_cache_.find(key); it != path_cache_.end()) {
        return it->second;
    }

    if (src_idx == dst_idx) {
        return path_cache_.emplace(key, std::vector<uint32_t>{src_idx}).first->second;
    }

    const size_t n = nodes_.size();
    std::vector<double> g_score(n, std::numeric_limits<double>::infinity());
    std::vector<int32_t> came_from(n, -1);
    std::vector<uint8_t> closed(n, 0);

    const double gx = nodes_[dst_idx].x;
    const double gy = nodes_[dst_idx].y;
    auto h = [&](uint32_t idx) -> double {
        return std::hypot(gx - nodes_[idx].x, gy - nodes_[idx].y) * 0.4;  // Admissible even across sea ferries
    };

    struct QItem {
        double f;
        uint32_t idx;
        bool operator>(const QItem& o) const { return f > o.f; }
    };
    std::priority_queue<QItem, std::vector<QItem>, std::greater<QItem>> pq;
    g_score[src_idx] = 0.0;
    pq.push(QItem{h(src_idx), src_idx});

    bool found = false;
    while (!pq.empty()) {
        QItem top = pq.top();
        pq.pop();
        uint32_t cur = top.idx;
        if (closed[cur]) continue;
        closed[cur] = 1;
        if (cur == dst_idx) {
            found = true;
            break;
        }
        const double cur_g = g_score[cur];
        for (const auto& nb : adj_[cur]) {
            if (closed[nb.to_idx]) continue;
            double cand_g = cur_g + nb.dist;
            if (cand_g < g_score[nb.to_idx]) {
                g_score[nb.to_idx] = cand_g;
                came_from[nb.to_idx] = static_cast<int32_t>(cur);
                pq.push(QItem{cand_g + h(nb.to_idx), nb.to_idx});
            }
        }
    }

    std::vector<uint32_t> path;
    if (found) {
        int32_t cur = static_cast<int32_t>(dst_idx);
        while (cur >= 0) {
            path.push_back(static_cast<uint32_t>(cur));
            cur = came_from[static_cast<size_t>(cur)];
        }
        std::reverse(path.begin(), path.end());
    }

    if (path_cache_.size() > 50000) {
        path_cache_.clear();
    }
    return path_cache_.emplace(key, std::move(path)).first->second;
}

double RoadGraph::path_distance(uint32_t src_idx, uint32_t dst_idx) const {
    const auto& p = find_path(src_idx, dst_idx);
    if (p.size() < 2) return 0.0;
    double sum = 0.0;
    for (size_t i = 0; i + 1 < p.size(); ++i) {
        uint32_t a = p[i];
        uint32_t b = p[i + 1];
        double seg = std::hypot(nodes_[a].x - nodes_[b].x, nodes_[a].y - nodes_[b].y);
        for (const auto& nb : adj_[a]) {
            if (nb.to_idx == b) {
                seg = nb.dist;
                break;
            }
        }
        sum += seg;
    }
    return sum;
}

size_t RoadGraph::count_connected_components() const {
    if (nodes_.empty()) return 0;
    std::vector<uint8_t> vis(nodes_.size(), 0);
    std::vector<uint32_t> queue;
    size_t comps = 0;
    for (uint32_t i = 0; i < nodes_.size(); ++i) {
        if (vis[i]) continue;
        ++comps;
        vis[i] = 1;
        queue.clear();
        queue.push_back(i);
        size_t head = 0;
        while (head < queue.size()) {
            uint32_t cur = queue[head++];
            for (const auto& nb : adj_[cur]) {
                if (!vis[nb.to_idx]) {
                    vis[nb.to_idx] = 1;
                    queue.push_back(nb.to_idx);
                }
            }
        }
    }
    return comps;
}

bool RoadGraph::is_ferry_segment(uint32_t idx_a, uint32_t idx_b) const {
    if (idx_a >= adj_.size()) return false;
    for (const auto& nb : adj_[idx_a]) {
        if (nb.to_idx == idx_b && nb.is_ferry) return true;
    }
    return false;
}

}  // namespace skylive
