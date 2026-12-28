// Optional, offline C++17 DP kernel. Integer protocol only; no file/network I/O.
#include <algorithm>
#include <array>
#include <charconv>
#include <cctype>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {
using U64 = std::uint64_t;
using U32 = std::uint32_t;
constexpr U64 MAX_BUDGET = 1000000000000ULL;
constexpr U64 BASE = 1000000000000000000ULL;
constexpr std::size_t MAX_SKUS = 100;

// Maximum valid loss = 100 SKU * 1e9 units * 1e9 cents * 10000 bps = 1e24.
// Two base-1e18 words represent it exactly without non-standard __int128.
struct Loss {
    U64 hi = 0, lo = 0;
    bool operator<(const Loss& rhs) const { return hi != rhs.hi ? hi < rhs.hi : lo < rhs.lo; }
    bool operator==(const Loss& rhs) const { return hi == rhs.hi && lo == rhs.lo; }
    Loss operator+(const Loss& rhs) const {
        const U64 low = lo + rhs.lo; // <2e18 fits in uint64
        return {hi + rhs.hi + (low >= BASE), low >= BASE ? low - BASE : low};
    }
    std::string text() const {
        auto low = std::to_string(lo);
        return hi == 0 ? low : std::to_string(hi) + std::string(18 - low.size(), '0') + low;
    }
};

// Do not accept unbounded tokens even when invoked outside the Python wrapper.
std::string token() {
    std::cin >> std::ws;
    std::string value;
    while (std::cin && std::cin.peek() != EOF && !std::isspace(static_cast<unsigned char>(std::cin.peek()))) {
        if (value.size() >= 32) throw std::invalid_argument("oversized token");
        value += static_cast<char>(std::cin.get());
    }
    if (value.empty()) throw std::invalid_argument("missing token");
    return value;
}
U64 parse(const std::string& value, U64 maximum) {
    U64 n = 0;
    auto res = std::from_chars(value.data(), value.data() + value.size(), n);
    if (res.ec != std::errc{} || res.ptr != value.data() + value.size() || n > maximum)
        throw std::invalid_argument("invalid integer");
    return n;
}
U64 number(U64 maximum) { return parse(token(), maximum); }
Loss loss_token() {
    const auto value = token();
    if (value.size() > 23) throw std::invalid_argument("oversized loss");
    if (value.size() <= 18) return {0, parse(value, BASE - 1)};
    const auto split = value.size() - 18;
    // All values supplied by the validated Python preparation are <= 1e22.
    const Loss result{parse(value.substr(0, split), 10000), parse(value.substr(split), BASE - 1)};
    if (Loss{10000, 0} < result) throw std::invalid_argument("loss out of range");
    return result;
}
struct Option { U64 spend; Loss loss; U32 units; };
struct State {
    U64 spend = 0;
    Loss loss;
    std::array<U32, MAX_SKUS> units{};
};

bool better(const State& prefix, const Option& option, Loss loss, const State& previous, std::size_t depth) {
    if (!(loss == previous.loss)) return loss < previous.loss;
    for (std::size_t i = 0; i < depth; ++i) {
        if (prefix.units[i] != previous.units[i]) return prefix.units[i] < previous.units[i];
    }
    return option.units < previous.units[depth];
}
void progress(const char* status, U64 peak, U64 transitions) {
    std::cout << status << ' ' << peak << ' ' << transitions;
}

int solve() {
    if (token() != "FLORA_SUPPLIER_DP_V1") throw std::invalid_argument("protocol version");
    const auto budget = number(MAX_BUDGET), moq = number(MAX_BUDGET), allow_empty = number(1);
    const auto max_states = number(100000), max_transitions = number(10000000), sku_count = number(MAX_SKUS);
    if (!max_states || !max_transitions || !sku_count) throw std::invalid_argument("zero limits");
    std::vector<std::vector<Option>> prepared;
    U64 total_options = 0;
    for (U64 i = 0; i < sku_count; ++i) {
        const auto count = number(100000);
        total_options += count;
        if (!count || total_options > 100000) throw std::invalid_argument("option count");
        std::vector<Option> options;
        options.reserve(count);
        for (U64 j = 0; j < count; ++j) {
            Option option{number(budget), loss_token(), static_cast<U32>(number(1000000000))};
            if ((j == 0 && (option.spend || option.units)) ||
                (j > 0 && (option.spend <= options.back().spend || option.units <= options.back().units)))
                throw std::invalid_argument("unordered option");
            options.push_back(option);
        }
        prepared.push_back(std::move(options));
    }
    std::cin >> std::ws;
    if (std::cin.peek() != EOF) throw std::invalid_argument("trailing input");

    // Python dictionaries iterate in insertion order. Use a vector plus hash map
    // to preserve that order exactly, including deterministic resource limits.
    std::vector<State> states(1);
    U64 peak = 1, transitions = 0;
    for (std::size_t depth = 0; depth < prepared.size(); ++depth) {
        std::vector<State> following;
        std::unordered_map<U64, std::size_t> indices;
        const auto reserve = std::min<U64>(max_states, static_cast<U64>(states.size()) * prepared[depth].size());
        following.reserve(reserve);
        indices.reserve(reserve);
        for (const auto& state : states) {
            for (const auto& option : prepared[depth]) {
                if (transitions == max_transitions) {
                    progress("LIMIT_TRANSITIONS", peak, transitions); std::cout << '\n'; return 0;
                }
                ++transitions;
                const auto spend = state.spend + option.spend;
                if (spend > budget) break;
                const auto loss = state.loss + option.loss;
                const auto found = indices.find(spend);
                if (found == indices.end()) {
                    if (following.size() >= max_states) {
                        progress("LIMIT_STATES", std::max<U64>(peak, following.size()), transitions); std::cout << '\n'; return 0;
                    }
                    indices.emplace(spend, following.size());
                    State candidate = state;
                    candidate.spend = spend; candidate.loss = loss; candidate.units[depth] = option.units;
                    following.push_back(candidate);
                } else {
                    auto& previous = following[found->second];
                    if (better(state, option, loss, previous, depth)) {
                        previous = state; previous.spend = spend; previous.loss = loss; previous.units[depth] = option.units;
                    }
                }
            }
        }
        states.swap(following);
        peak = std::max<U64>(peak, states.size());
    }
    const State* best = nullptr;
    for (const auto& state : states) {
        if (!(state.spend == 0 && allow_empty) && !(state.spend > 0 && state.spend >= moq)) continue;
        if (!best || state.loss < best->loss || (state.loss == best->loss &&
            (state.spend < best->spend || (state.spend == best->spend && state.units < best->units)))) best = &state;
    }
    if (!best) { progress("INFEASIBLE", peak, transitions); std::cout << '\n'; return 0; }
    progress("OPTIMAL", peak, transitions);
    std::cout << ' ' << best->spend << ' ' << best->loss.text();
    for (std::size_t i = 0; i < sku_count; ++i) std::cout << ' ' << best->units[i];
    std::cout << '\n';
    return 0;
}
} // namespace
int main() {
    try { return solve(); }
    catch (const std::exception&) { std::cerr << "invalid input or resource failure\n"; return 2; }
}
