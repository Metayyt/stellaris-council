// Zero-dependency C++17 arm64 accelerator for Stellaris Clausewitz save parsing.
//
// Exports:
//   sc_parse_sections_to_json(text, len, wanted_csv, out_len) -> malloc'd UTF-8 JSON
//   sc_free_buf(ptr)
//
// Emits compact JSON matching ClausewitzBlock exactly:
//   block  := [ [key_or_null, value], ... ]
//   value  := string | block
//
// Preserves duplicate keys and exact ordering. Only parses requested top-level
// sections and skips huge noise sub-blocks inside `country` that governance never uses.

#include <cctype>
#include <cstdlib>
#include <cstring>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

namespace {

inline void append_json_escaped(std::string& out, std::string_view s) {
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"':  out.append("\\\"", 2); break;
            case '\\': out.append("\\\\", 2); break;
            case '\b': out.append("\\b", 2);  break;
            case '\f': out.append("\\f", 2);  break;
            case '\n': out.append("\\n", 2);  break;
            case '\r': out.append("\\r", 2);  break;
            case '\t': out.append("\\t", 2);  break;
            default:
                if (c < 0x20) {
                    static const char hex[] = "0123456789abcdef";
                    out.append("\\u00", 4);
                    out.push_back(hex[(c >> 4) & 0xF]);
                    out.push_back(hex[c & 0xF]);
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    out.push_back('"');
}

inline bool is_wanted_country_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "name",
        "type",
        "personality",
        "government",
        "ethos",
        "capital",
        "owned_planets",
        "budget",
        "modules",
        "relations_manager",
        "fleets_manager",
        "trade_deals",
        "tech_status",
        "fleet_size",
        "used_naval_capacity",
        "empire_size",
        "military_power",
        "economy_power",
        "tech_power",
        "victory_rank",
        "victory_score",
        "num_sapient_pops",
        "num_pops",
        "active_policies",
        "policy_flags",
        "edicts",
        "traditions",
        "ascension_perks",
        "events",
        "starbase_capacity",
        "starbase_capacity_used",
        "visited_objects",
        "hyperlane_systems",
        "sensor_range_fleets",
        "intel_manager",
        "first_contact",
        "next_election",
        "focus",
        "incoming_actions",
        "tradition_categories",
        "relics",
        "owned_leaders",
        "ruler",
        "federation",
        "fleet_template_manager",
        "diplo_weight",
        "diplomatic_weight",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_fleet_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "name",
        "owner",
        "ships",
        "military_power",
        "civilian",
        "fleet_stance",
        "ground_support_stance",
        "ship_class",
        "movement_manager",
        "combat",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_fleet_mm_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "coordinate",
        "state",
        "orbit",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_starbase_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "level",
        "type",
        "modules",
        "buildings",
        "build_queue",
        "shipyard_build_queue",
        "station",
        "system",
        "owner",
        "construction_type",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_megastructure_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "type",
        "owner",
        "coordinate",
        "planet",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_fleet_template_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "fleet",
        "home_base",
        "fleet_template_design",
        "fleet_size",
        "all_queued",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_leader_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "name",
        "class",
        "leader_class",
        "tier",
        "level",
        "country",
        "traits",
        "age",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_faction_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "country",
        "type",
        "name",
        "support_percent",
        "faction_approval",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_wanted_planet_subkey(std::string_view key) {
    static const std::unordered_set<std::string_view> kKeep = {
        "name",
        "planet_class",
        "planet_size",
        "controller",
        "owner",
        "stability",
        "free_housing",
        "total_housing",
        "crime",
        "amenities",
        "free_amenities",
        "num_sapient_pops",
        "num_pops",
        "employable_pops",
        "automated_development",
        "build_queue",
        "buildings",
        "district",
        "final_designation",
        "designation",
        "coordinate",
        "colony",
    };
    return kKeep.find(key) != kKeep.end();
}

inline bool is_word_char(unsigned char c) {
    return c > ' ' && c != '{' && c != '}' && c != '=' && c != '<' && c != '>' && c != '#' && c != '"';
}

struct Parser {
    const char* data;
    size_t len;
    size_t pos;
    std::string out;
    std::string scratch;

    void skip_ws_and_comments() {
        while (pos < len) {
            unsigned char c = static_cast<unsigned char>(data[pos]);
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
                ++pos;
            } else if (c == '#') {
                while (pos < len && data[pos] != '\n') ++pos;
            } else {
                break;
            }
        }
    }

    // Read a quoted string or bare word into `dst`. Returns false if none/EOF.
    bool read_token(std::string& dst, bool& is_string) {
        dst.clear();
        is_string = false;
        skip_ws_and_comments();
        if (pos >= len) return false;
        char c = data[pos];
        if (c == '"') {
            is_string = true;
            ++pos;
            while (pos < len) {
                char ch = data[pos++];
                if (ch == '\\' && pos < len) {
                    char nx = data[pos++];
                    switch (nx) {
                        case '\\': dst.push_back('\\'); break;
                        case '"':  dst.push_back('"');  break;
                        case 'n':  dst.push_back('\n'); break;
                        case 't':  dst.push_back('\t'); break;
                        case 'r':  dst.push_back('\r'); break;
                        default:   dst.push_back(nx);   break;
                    }
                } else if (ch == '"') {
                    return true;
                } else {
                    dst.push_back(ch);
                }
            }
            return true;
        }
        size_t start = pos;
        while (pos < len && is_word_char(static_cast<unsigned char>(data[pos]))) {
            ++pos;
        }
        if (pos == start) return false;
        dst.assign(data + start, pos - start);
        return true;
    }

    bool peek_is_op() {
        skip_ws_and_comments();
        if (pos >= len) return false;
        char c = data[pos];
        if (c == '=' || c == '<' || c == '>') return true;
        if ((c == '!' || c == '?') && pos + 1 < len && data[pos + 1] == '=') return true;
        return false;
    }

    void consume_op() {
        skip_ws_and_comments();
        if (pos >= len) return;
        char c = data[pos];
        if ((c == '<' || c == '>' || c == '!' || c == '?') && pos + 1 < len && data[pos + 1] == '=') {
            pos += 2;
        } else {
            pos += 1;
        }
    }

    void skip_value() {
        skip_ws_and_comments();
        if (pos >= len) return;
        if (data[pos] == '{') {
            int depth = 1;
            ++pos;
            while (pos < len && depth > 0) {
                char ch = data[pos++];
                if (ch == '"') {
                    while (pos < len) {
                        char sc = data[pos++];
                        if (sc == '\\' && pos < len) {
                            ++pos;
                        } else if (sc == '"') {
                            break;
                        }
                    }
                } else if (ch == '#') {
                    while (pos < len && data[pos] != '\n') ++pos;
                } else if (ch == '{') {
                    ++depth;
                } else if (ch == '}') {
                    --depth;
                }
            }
            return;
        }
        bool is_str = false;
        read_token(scratch, is_str);
    }

    // Parse `{ ... }` contents (caller already consumed opening `{`).
    // `depth_mode`:
    //   0 = normal
    //   1 = top-level country={}
    //   2 = country.<id>={} (skip noise subkeys)
    //   3 = top-level planets={}
    //   4 = planets.planet={}
    //   5 = planets.planet.<id>={} (keep only governance/map subkeys)
    bool parse_block_contents(int depth_mode) {
        out.push_back('[');
        bool first = true;
        std::string key;
        std::string val;
        bool is_str = false;

        while (true) {
            skip_ws_and_comments();
            if (pos >= len) return false;
            char c = data[pos];
            if (c == '}') {
                ++pos;
                out.push_back(']');
                return true;
            }
            if (c == '{') {
                ++pos;
                if (!first) out.push_back(',');
                first = false;
                out.append("[null,", 6);
                int next_mode = (depth_mode == 1) ? 2 : 0;
                if (!parse_block_contents(next_mode)) return false;
                out.push_back(']');
                continue;
            }
            if (!read_token(key, is_str)) {
                return false;
            }
            if (peek_is_op()) {
                consume_op();
                skip_ws_and_comments();
                if (pos >= len) return false;
                if (depth_mode == 2 && !is_wanted_country_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 5 && !is_wanted_planet_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 6 && key != "queue_mgr") {
                    skip_value();
                    continue;
                }
                if (depth_mode == 7 && key != "queues") {
                    skip_value();
                    continue;
                }
                if (depth_mode == 9 && !is_wanted_leader_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 11 && !is_wanted_faction_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 13 && !is_wanted_fleet_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 14 && !is_wanted_fleet_mm_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 15 && key != "coordinate") {
                    skip_value();
                    continue;
                }
                if (depth_mode == 16 && key != "starbases") {
                    skip_value();
                    continue;
                }
                if (depth_mode == 18 && !is_wanted_starbase_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 19 && key == "astral_rift_event_pool") {
                    skip_value();
                    continue;
                }
                if (depth_mode == 21 && !is_wanted_fleet_template_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (depth_mode == 23 && !is_wanted_megastructure_subkey(key)) {
                    skip_value();
                    continue;
                }
                if (!first) out.push_back(',');
                first = false;
                out.push_back('[');
                append_json_escaped(out, key);
                out.push_back(',');
                if (data[pos] == '{') {
                    ++pos;
                    int next_mode = 0;
                    if (depth_mode == 1) next_mode = 2;
                    else if (depth_mode == 3 && key == "planet") next_mode = 4;
                    else if (depth_mode == 4) next_mode = 5;
                    else if (depth_mode == 6 && key == "queue_mgr") next_mode = 7;
                    else if (depth_mode == 8) next_mode = 9;
                    else if (depth_mode == 10) next_mode = 11;
                    else if (depth_mode == 12) next_mode = 13;
                    else if (depth_mode == 13 && key == "movement_manager") next_mode = 14;
                    else if (depth_mode == 13 && key == "combat") next_mode = 15;
                    else if (depth_mode == 16 && key == "starbases") next_mode = 17;
                    else if (depth_mode == 17) next_mode = 18;
                    else if (depth_mode == 20) next_mode = 21;
                    else if (depth_mode == 22) next_mode = 23;
                    if (!parse_block_contents(next_mode)) return false;
                } else if (read_token(val, is_str)) {
                    append_json_escaped(out, val);
                } else {
                    return false;
                }
                out.push_back(']');
            } else {
                if (!first) out.push_back(',');
                first = false;
                out.append("[null,", 6);
                append_json_escaped(out, key);
                out.push_back(']');
            }
        }
    }

    bool parse_wanted_sections(const std::unordered_set<std::string>& wanted) {
        out.reserve(std::min<size_t>(len / 2 + 1024, 32 * 1024 * 1024));
        out.push_back('[');
        bool first = true;
        std::string key;
        std::string val;
        bool is_str = false;

        while (true) {
            skip_ws_and_comments();
            if (pos >= len) break;
            if (data[pos] == '{') {
                ++pos;
                skip_value_after_brace();
                continue;
            }
            if (!read_token(key, is_str)) break;
            if (!peek_is_op()) continue;
            consume_op();
            skip_ws_and_comments();
            if (pos >= len) break;

            if (wanted.find(key) == wanted.end()) {
                skip_value();
                continue;
            }

            if (!first) out.push_back(',');
            first = false;
            out.push_back('[');
            append_json_escaped(out, key);
            out.push_back(',');
            if (data[pos] == '{') {
                ++pos;
                int mode = 0;
                if (key == "country") mode = 1;
                else if (key == "planets") mode = 3;
                else if (key == "construction") mode = 6;
                else if (key == "leaders") mode = 8;
                else if (key == "pop_factions") mode = 10;
                else if (key == "fleet") mode = 12;
                else if (key == "starbase_mgr") mode = 16;
                else if (key == "astral_rifts") mode = 19;
                else if (key == "fleet_template") mode = 20;
                else if (key == "megastructures") mode = 22;
                if (!parse_block_contents(mode)) return false;
            } else if (read_token(val, is_str)) {
                append_json_escaped(out, val);
            } else {
                return false;
            }
            out.push_back(']');
        }
        out.push_back(']');
        return true;
    }

    void skip_value_after_brace() {
        int depth = 1;
        while (pos < len && depth > 0) {
            char ch = data[pos++];
            if (ch == '"') {
                while (pos < len) {
                    char sc = data[pos++];
                    if (sc == '\\' && pos < len) {
                        ++pos;
                    } else if (sc == '"') {
                        break;
                    }
                }
            } else if (ch == '#') {
                while (pos < len && data[pos] != '\n') ++pos;
            } else if (ch == '{') {
                ++depth;
            } else if (ch == '}') {
                --depth;
            }
        }
    }
};

} // namespace

extern "C" {

char* sc_parse_sections_to_json(
    const char* text,
    size_t len,
    const char* wanted_csv,
    size_t* out_len
) {
    if (!text || !wanted_csv) return nullptr;
    std::unordered_set<std::string> wanted;
    const char* p = wanted_csv;
    while (*p) {
        const char* comma = std::strchr(p, ',');
        size_t slen = comma ? static_cast<size_t>(comma - p) : std::strlen(p);
        if (slen > 0) wanted.emplace(p, slen);
        if (!comma) break;
        p = comma + 1;
    }

    Parser parser{text, len, 0, {}, {}};
    if (!parser.parse_wanted_sections(wanted)) {
        return nullptr;
    }
    char* buf = static_cast<char*>(std::malloc(parser.out.size() + 1));
    if (!buf) return nullptr;
    std::memcpy(buf, parser.out.data(), parser.out.size());
    buf[parser.out.size()] = '\0';
    if (out_len) *out_len = parser.out.size();
    return buf;
}

void sc_free_buf(char* p) {
    std::free(p);
}

}
