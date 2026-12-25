// Stellaris Council — Native macOS arm64 Injected Bridge (libstellaris_bridge.dylib)
//
// Loaded via DYLD_INSERT_LIBRARIES without modifying or re-signing stellaris.app.
// Design notes:
//   - Zero __TEXT machine-code patches: coexists cleanly with libstellaris_mt.dylib.
//   - Strict LC_UUID verification: unknown builds enter version_mismatch pass-through
//     mode with ZERO hooks, timers, or engine calls.
//   - Main-thread safety: all game mutations run exclusively inside the main thread
//     via NSOpenGLContext::flushBuffer swizzle + CFRunLoopTimer pump, gated on
//     in_mid_tick == 0 and exiting == 0.
//   - Single-player safety: refuses mutations when CGameState::num_players > 1.
//   - Multi-empire AI control: supports atomic single-frame paused switching
//     (`play <target_id>` -> command/effect -> `play <orig_id>`) so any AI empire
//     can be commanded using the game's own rules and UI command pipeline.
//
// License: MIT + NO CLAUDE (Stellaris Council project).

#import <AppKit/AppKit.h>
#import <CoreFoundation/CoreFoundation.h>
#import <Foundation/Foundation.h>
#import <objc/runtime.h>

#include "stellaris_macos_sdk.hpp"

#include <arpa/inet.h>
#include <atomic>
#include <cerrno>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mutex>
#include <pthread.h>
#include <sstream>
#include <string>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

// ---------------------------------------------------------------------------
// Minimal JSON helpers (zero third-party C++ dependencies)
// ---------------------------------------------------------------------------

static std::string JsonEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

static void SkipWs(const std::string& s, size_t& i) {
    while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) {
        ++i;
    }
}

static bool ParseJsonStringRaw(const std::string& s, size_t& i, std::string& out) {
    SkipWs(s, i);
    if (i >= s.size() || s[i] != '"') return false;
    ++i;
    out.clear();
    while (i < s.size()) {
        char c = s[i++];
        if (c == '"') return true;
        if (c == '\\' && i < s.size()) {
            char e = s[i++];
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u':
                    if (i + 4 <= s.size()) {
                        unsigned code = 0;
                        sscanf(s.c_str() + i, "%4x", &code);
                        i += 4;
                        if (code < 0x80) out.push_back(static_cast<char>(code));
                        else out.push_back('?');
                    }
                    break;
                default: out.push_back(e); break;
            }
        } else {
            out.push_back(c);
        }
    }
    return false;
}

// Find a key at the top-level of a JSON object substring and return raw value start.
static bool FindJsonValuePos(const std::string& obj, const std::string& key, size_t& out_pos) {
    size_t i = 0;
    SkipWs(obj, i);
    if (i >= obj.size() || obj[i] != '{') return false;
    ++i;
    int depth = 0;
    while (i < obj.size()) {
        SkipWs(obj, i);
        if (i >= obj.size() || obj[i] == '}') return false;
        std::string k;
        if (!ParseJsonStringRaw(obj, i, k)) return false;
        SkipWs(obj, i);
        if (i >= obj.size() || obj[i] != ':') return false;
        ++i;
        SkipWs(obj, i);
        if (depth == 0 && k == key) {
            out_pos = i;
            return true;
        }
        // Skip value
        if (i >= obj.size()) return false;
        if (obj[i] == '"') {
            std::string dummy;
            if (!ParseJsonStringRaw(obj, i, dummy)) return false;
        } else if (obj[i] == '{' || obj[i] == '[') {
            char open_ch = obj[i];
            char close_ch = (open_ch == '{') ? '}' : ']';
            int d = 1;
            ++i;
            while (i < obj.size() && d > 0) {
                if (obj[i] == '"') {
                    std::string dummy;
                    if (!ParseJsonStringRaw(obj, i, dummy)) return false;
                    continue;
                }
                if (obj[i] == open_ch) ++d;
                else if (obj[i] == close_ch) --d;
                ++i;
            }
        } else {
            while (i < obj.size() && obj[i] != ',' && obj[i] != '}') ++i;
        }
        SkipWs(obj, i);
        if (i < obj.size() && obj[i] == ',') ++i;
    }
    return false;
}

static std::string JsonGetObject(const std::string& obj, const std::string& key) {
    size_t pos = 0;
    if (!FindJsonValuePos(obj, key, pos) || pos >= obj.size() || obj[pos] != '{') return "{}";
    size_t start = pos;
    int d = 1;
    ++pos;
    while (pos < obj.size() && d > 0) {
        if (obj[pos] == '"') {
            std::string dummy;
            if (!ParseJsonStringRaw(obj, pos, dummy)) break;
            continue;
        }
        if (obj[pos] == '{') ++d;
        else if (obj[pos] == '}') --d;
        ++pos;
    }
    return obj.substr(start, pos - start);
}

static std::string JsonGetString(const std::string& obj, const std::string& key, const std::string& fallback = "") {
    size_t pos = 0;
    if (!FindJsonValuePos(obj, key, pos)) return fallback;
    std::string val;
    return ParseJsonStringRaw(obj, pos, val) ? val : fallback;
}

static int64_t JsonGetInt(const std::string& obj, const std::string& key, int64_t fallback = 0) {
    size_t pos = 0;
    if (!FindJsonValuePos(obj, key, pos)) return fallback;
    char* end = nullptr;
    long long v = strtoll(obj.c_str() + pos, &end, 10);
    return (end != obj.c_str() + pos) ? static_cast<int64_t>(v) : fallback;
}

static bool JsonGetBool(const std::string& obj, const std::string& key, bool fallback = false) {
    size_t pos = 0;
    if (!FindJsonValuePos(obj, key, pos)) return fallback;
    if (obj.compare(pos, 4, "true") == 0) return true;
    if (obj.compare(pos, 5, "false") == 0) return false;
    return fallback;
}

static std::string JsonGetIdToken(const std::string& obj) {
    size_t pos = 0;
    if (!FindJsonValuePos(obj, "id", pos)) return "null";
    if (obj[pos] == '"') {
        std::string val;
        if (ParseJsonStringRaw(obj, pos, val)) return "\"" + JsonEscape(val) + "\"";
    }
    size_t end = pos;
    while (end < obj.size() && (obj[end] == '-' || (obj[end] >= '0' && obj[end] <= '9'))) ++end;
    return (end > pos) ? obj.substr(pos, end - pos) : "null";
}

// ---------------------------------------------------------------------------
// Apple arm64 libc++ std::string (24B) + Clausewitz PdxString (40B) ABI
// ---------------------------------------------------------------------------

struct PdxString40 {
    uint8_t data[0x28];
};
static_assert(sizeof(PdxString40) == 0x28, "PdxString on arm64 must be 40 bytes");

struct PdxArrayRaw {
    uintptr_t vtable;
    PdxString40* data;
    int32_t capacity;
    int32_t size;
};

struct ConsoleResultRaw {
    uint8_t ok;
    uint8_t pad[7];
    PdxString40 output;
};
static_assert(sizeof(ConsoleResultRaw) == 0x30, "ConsoleResultRaw must be 48 bytes");

using FnPdxStringInit = void (*)(void* pdx_str_40, const char* utf8);
using FnPdxStringFree = void (*)(void* alloc_slot, void* heap_ptr, size_t cap);
using FnSplitConsoleLine = void (*)(const void* pdx_str_40, void* out_array, char delim);
using FnConsoleCmdMgrCreate = void (*)();
using FnConsoleCmdMgrExecute = ConsoleResultRaw (*)(void* mgr, const void* tokens_array);
using FnPostCommand = void (*)(void* heap_cmd, bool force);
using FnFactory = void* (*)();
using FnCmdDtorDel = void (*)(void* self);
using FnCmdIsValid = bool (*)(void* self, void* out_reason_or_null);
using FnCmdGetType = uint32_t (*)(const void* self);

static std::string ReadLibcppString(const uint8_t* raw24) {
    int8_t tag = static_cast<int8_t>(raw24[23]);
    if (tag >= 0) {
        size_t len = static_cast<size_t>(tag);
        if (len > 22) len = 22;
        return std::string(reinterpret_cast<const char*>(raw24), len);
    }
    const char* heap_ptr = *reinterpret_cast<const char* const*>(raw24);
    uint64_t len = *reinterpret_cast<const uint64_t*>(raw24 + 8);
    if (!heap_ptr || len > 65536) return "";
    return std::string(heap_ptr, static_cast<size_t>(len));
}

// ---------------------------------------------------------------------------
// Global bridge state
// ---------------------------------------------------------------------------

struct BridgeState {
    uintptr_t exe_base = 0;
    uint8_t exe_uuid[16] = {};
    char exe_uuid_str[40] = "UNKNOWN";
    std::string exe_path;
    std::string mode = "inactive"; // "active" | "version_mismatch" | "inactive"
    bool hooked = false;
    std::string socket_path;
    int listen_fd = -1;
    std::atomic<bool> running{false};
    std::thread server_thread;

    std::mutex queue_mu;
    std::deque<std::function<void()>> main_queue;
    std::atomic<bool> draining{false};
    IMP orig_flush_buffer = nullptr;
    CFRunLoopTimerRef timer_ref = nullptr;
};

static BridgeState& GetBridge() {
    static BridgeState* s = new BridgeState();
    return *s;
}
#define g_bridge (GetBridge())

static void FormatUuid(const uint8_t u[16], char out[40]) {
    snprintf(
        out, 40,
        "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X",
        u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7],
        u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15]
    );
}

static bool ExtractMachoUuid(const struct mach_header_64* hdr, uint8_t out_uuid[16]) {
    if (!hdr || hdr->magic != MH_MAGIC_64) return false;
    const uint8_t* p = reinterpret_cast<const uint8_t*>(hdr) + sizeof(struct mach_header_64);
    for (uint32_t i = 0; i < hdr->ncmds; ++i) {
        const auto* lc = reinterpret_cast<const struct load_command*>(p);
        if (lc->cmdsize < sizeof(struct load_command)) return false;
        if (lc->cmd == LC_UUID && lc->cmdsize >= sizeof(struct uuid_command)) {
            const auto* uc = reinterpret_cast<const struct uuid_command*>(p);
            std::memcpy(out_uuid, uc->uuid, 16);
            return true;
        }
        p += lc->cmdsize;
    }
    return false;
}

static bool FindMainExecutable(uintptr_t* out_base, uint8_t out_uuid[16], std::string* out_path) {
    uint32_t count = _dyld_image_count();
    for (uint32_t i = 0; i < count; ++i) {
        const auto* hdr = reinterpret_cast<const struct mach_header_64*>(_dyld_get_image_header(i));
        if (!hdr || hdr->magic != MH_MAGIC_64 || hdr->filetype != MH_EXECUTE) continue;
        *out_base = reinterpret_cast<uintptr_t>(hdr);
        if (out_path) {
            const char* nm = _dyld_get_image_name(i);
            *out_path = nm ? std::string(nm) : "";
        }
        return ExtractMachoUuid(hdr, out_uuid);
    }
    return false;
}

static const sc::sdk::CommandSpec* FindCommandSpec(const std::string& name) {
    for (size_t i = 0; i < sc::sdk::kCommandCount; ++i) {
        if (name == sc::sdk::kCommands[i].name) return &sc::sdk::kCommands[i];
    }
    return nullptr;
}

static void* GetInGameIdler() {
    if (g_bridge.mode != "active" || !g_bridge.exe_base) return nullptr;
    auto** pp = reinterpret_cast<void**>(g_bridge.exe_base + sc::sdk::glob::kInGameIdlerPtr);
    return pp ? *pp : nullptr;
}

static void* GetGameState() {
    if (g_bridge.mode != "active" || !g_bridge.exe_base) return nullptr;
    auto** pp = reinterpret_cast<void**>(g_bridge.exe_base + sc::sdk::glob::kGameStatePtr);
    return pp ? *pp : nullptr;
}

static bool IsSafeToDispatchOnMainThread() {
    if (!pthread_main_np()) return false;
    void* idler = GetInGameIdler();
    if (!idler) return false;
    auto base = reinterpret_cast<uintptr_t>(idler);
    uint8_t exiting = *reinterpret_cast<uint8_t*>(base + sc::sdk::off::kIdlerExiting);
    uint8_t mid_tick = *reinterpret_cast<uint8_t*>(base + sc::sdk::off::kIdlerInMidTick);
    return exiting == 0 && mid_tick == 0;
}

// ---------------------------------------------------------------------------
// Engine call helpers (must execute on main thread when IsSafeToDispatchOnMainThread)
// ---------------------------------------------------------------------------

struct LiveStatus {
    bool in_game = false;
    bool paused = true;
    int32_t speed = 0;
    int32_t viewed_system = -1;
    int32_t sub_tick = 0;
    int32_t num_players = 0;
};

static LiveStatus ReadLiveStatus() {
    LiveStatus st;
    void* idler = GetInGameIdler();
    void* gs = GetGameState();
    if (idler) {
        auto b = reinterpret_cast<uintptr_t>(idler);
        st.in_game = (*reinterpret_cast<uint8_t*>(b + sc::sdk::off::kIdlerExiting) == 0);
        st.paused = (*reinterpret_cast<uint8_t*>(b + sc::sdk::off::kIdlerGamePaused) != 0);
        st.speed = *reinterpret_cast<int32_t*>(b + sc::sdk::off::kIdlerGameSpeed);
        st.viewed_system = *reinterpret_cast<int32_t*>(b + sc::sdk::off::kIdlerViewedSystem);
    }
    if (gs) {
        auto b = reinterpret_cast<uintptr_t>(gs);
        st.sub_tick = *reinterpret_cast<int32_t*>(b + sc::sdk::off::kGameStateSubTick);
        st.num_players = *reinterpret_cast<int32_t*>(b + sc::sdk::off::kGameStateNumPlayers);
    }
    return st;
}

struct ConsoleCallResult {
    bool ok = false;
    std::string output;
};

static ConsoleCallResult ExecConsoleOnMainThread(const std::string& command_line) {
    ConsoleCallResult out;
    LiveStatus ls = ReadLiveStatus();
    if (!ls.in_game) {
        out.output = "Game is not currently in an active session";
        return out;
    }
    if (ls.num_players > 1) {
        out.output = "Refused: multiplayer session detected (single-player only)";
        return out;
    }

    uintptr_t base = g_bridge.exe_base;
    auto fn_str_init = reinterpret_cast<FnPdxStringInit>(base + sc::sdk::fn::PdxStringInitFromCStr);
    auto fn_str_free = reinterpret_cast<FnPdxStringFree>(base + sc::sdk::fn::PdxStringFreeHeap);
    auto fn_split = reinterpret_cast<FnSplitConsoleLine>(base + sc::sdk::fn::SplitConsoleLine);
    auto fn_mgr_create = reinterpret_cast<FnConsoleCmdMgrCreate>(base + sc::sdk::fn::ConsoleCmdMgrCreate);
    auto fn_mgr_exec = reinterpret_cast<FnConsoleCmdMgrExecute>(base + sc::sdk::fn::ConsoleCmdMgrExecute);

    auto** mgr_slot = reinterpret_cast<void**>(base + sc::sdk::glob::kConsoleCmdMgrPtr);
    if (!*mgr_slot) {
        fn_mgr_create();
    }
    void* mgr = *mgr_slot;
    if (!mgr) {
        out.output = "CConsoleCmdManager unavailable";
        return out;
    }

    PdxString40 line_str{};
    fn_str_init(&line_str, command_line.c_str());

    PdxArrayRaw tokens{};
    tokens.vtable = base + sc::sdk::glob::kPdxStringVtable;
    tokens.data = nullptr;
    tokens.capacity = 0;
    tokens.size = 0;

    fn_split(&line_str, &tokens, ' ');
    ConsoleResultRaw res = fn_mgr_exec(mgr, &tokens);

    out.ok = (res.ok != 0);
    out.output = ReadLibcppString(res.output.data);

    // Free result output heap buffer if long SSO string
    if (static_cast<int8_t>(res.output.data[23]) < 0) {
        void* hp = *reinterpret_cast<void**>(res.output.data);
        size_t cap = *reinterpret_cast<uint64_t*>(res.output.data + 16) & 0x7FFFFFFFFFFFFFFFULL;
        if (hp) fn_str_free(res.output.data + 0x18, hp, cap);
    }
    // Free tokens array
    for (int32_t i = 0; i < tokens.size; ++i) {
        uint8_t* raw = tokens.data[i].data;
        if (static_cast<int8_t>(raw[23]) < 0) {
            void* hp = *reinterpret_cast<void**>(raw);
            size_t cap = *reinterpret_cast<uint64_t*>(raw + 16) & 0x7FFFFFFFFFFFFFFFULL;
            if (hp) fn_str_free(raw + 0x18, hp, cap);
        }
    }
    if (tokens.data) {
        delete[] tokens.data;
    }
    // Free line_str heap buffer if long
    if (static_cast<int8_t>(line_str.data[23]) < 0) {
        void* hp = *reinterpret_cast<void**>(line_str.data);
        size_t cap = *reinterpret_cast<uint64_t*>(line_str.data + 16) & 0x7FFFFFFFFFFFFFFFULL;
        if (hp) fn_str_free(line_str.data + 0x18, hp, cap);
    }
    return out;
}

// ---------------------------------------------------------------------------
// Linear CDatabase<T> lookup helpers (verified on Stellaris v4.6.2 arm64)
// ---------------------------------------------------------------------------

static void* FindInLinearDatabase(uintptr_t db_global_rva, const std::string& key) {
    if (key.empty() || !g_bridge.exe_base) return nullptr;
    auto** db_slot = reinterpret_cast<void**>(g_bridge.exe_base + db_global_rva);
    if (!db_slot || !*db_slot) return nullptr;
    uintptr_t db = reinterpret_cast<uintptr_t>(*db_slot);
    int32_t count = *reinterpret_cast<int32_t*>(db + 0x4c);
    void** items = *reinterpret_cast<void***>(db + 0x40);
    if (!items || count <= 0 || count > 100000) return nullptr;
    for (int32_t i = 0; i < count; ++i) {
        void* obj = items[i];
        if (!obj) continue;
        // Key PdxString (std::string at +0x10 inside PdxString) sits at obj + 0x10
        std::string cur = ReadLibcppString(reinterpret_cast<const uint8_t*>(obj) + 0x10);
        if (cur == key) {
            return obj;
        }
    }
    return nullptr;
}

static void* FindPolicyOption(void* policy_ptr, int64_t option_index, const std::string& option_key) {
    if (!policy_ptr) return nullptr;
    uintptr_t p = reinterpret_cast<uintptr_t>(policy_ptr);
    int32_t opt_count = *reinterpret_cast<int32_t*>(p + 0x2c4);
    void** opts = *reinterpret_cast<void***>(p + 0x2b8);
    if (!opts || opt_count <= 0 || opt_count > 1024) return nullptr;
    if (!option_key.empty()) {
        for (int32_t j = 0; j < opt_count; ++j) {
            void* opt = opts[j];
            if (!opt) continue;
            std::string cur = ReadLibcppString(reinterpret_cast<const uint8_t*>(opt) + 0x10);
            if (cur == option_key) {
                return opt;
            }
        }
    }
    if (option_index >= 0 && option_index < opt_count) {
        return opts[option_index];
    }
    return nullptr;
}

static std::string PostNativeCommandOnMainThread(const std::string& cmd_name, const std::string& params_json) {
    LiveStatus ls = ReadLiveStatus();
    if (!ls.in_game) {
        return "{\"accepted\":false,\"reason\":\"not in game\"}";
    }
    if (ls.num_players > 1) {
        return "{\"accepted\":false,\"reason\":\"multiplayer session refused\"}";
    }
    const auto* spec = FindCommandSpec(cmd_name);
    if (!spec) {
        return "{\"accepted\":false,\"reason\":\"unknown command class\"}";
    }
    if (!spec->factory_rva) {
        return "{\"accepted\":false,\"reason\":\"command has no zero-arg factory in this build\"}";
    }

    uintptr_t base = g_bridge.exe_base;
    auto factory = reinterpret_cast<FnFactory>(base + spec->factory_rva);
    void* cmd = factory();
    if (!cmd) {
        return "{\"accepted\":false,\"reason\":\"factory returned null\"}";
    }

    // Verify vtable token matches expected command
    uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
    auto fn_get_type = reinterpret_cast<FnCmdGetType>(vt[11]);
    uint32_t actual_token = fn_get_type(cmd);
    if (actual_token != spec->token) {
        auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);
        fn_dtor(cmd);
        return "{\"accepted\":false,\"reason\":\"command token mismatch\"}";
    }

    // Write verified payload fields from params.fields (supports u32 / i32 / string)
    std::string fields_obj = JsonGetObject(params_json, "fields");
    auto fn_str_init = reinterpret_cast<FnPdxStringInit>(base + sc::sdk::fn::PdxStringInitFromCStr);
    auto fn_str_free = reinterpret_cast<FnPdxStringFree>(base + sc::sdk::fn::PdxStringFreeHeap);

    // Apply numeric & string fields explicitly declared in params ("u32_<off>", "s_<off>")
    // or convenient named aliases for core commands.
    for (const auto& prefix : {"u32_0x", "str_0x"}) {
        size_t search_pos = 0;
        while ((search_pos = fields_obj.find(prefix, search_pos)) != std::string::npos) {
            size_t end_q = fields_obj.find('"', search_pos);
            if (end_q == std::string::npos) break;
            std::string full_key = fields_obj.substr(search_pos, end_q - search_pos);
            unsigned long off = strtoul(full_key.c_str() + 4, nullptr, 16);
            if (off >= 0x18 && off + 4 <= spec->alloc_size) {
                if (std::strncmp(prefix, "u32_0x", 6) == 0) {
                    uint32_t val = static_cast<uint32_t>(JsonGetInt(fields_obj, full_key, 0));
                    *reinterpret_cast<uint32_t*>(reinterpret_cast<uintptr_t>(cmd) + off) = val;
                } else if (off + 0x28 <= spec->alloc_size) {
                    std::string val = JsonGetString(fields_obj, full_key, "");
                    uint8_t* dst = reinterpret_cast<uint8_t*>(cmd) + off;
                    if (static_cast<int8_t>(dst[23]) < 0) {
                        void* hp = *reinterpret_cast<void**>(dst);
                        size_t cap = *reinterpret_cast<uint64_t*>(dst + 16) & 0x7FFFFFFFFFFFFFFFULL;
                        if (hp) fn_str_free(dst + 0x18, hp, cap);
                    }
                    std::memset(dst, 0, 0x28);
                    fn_str_init(dst, val.c_str());
                }
            }
            search_pos = end_q + 1;
        }
    }

    // Resolve verified CDatabase pointers for policy/tech/colony_type/tradition/ascension_perk.
    auto reject_and_free = [&](const std::string& reason) {
        auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);
        fn_dtor(cmd);
        return "{\"accepted\":false,\"reason\":\"" + JsonEscape(reason) + "\"}";
    };

    struct DbFieldSpec {
        const char* json_key;
        uintptr_t db_rva;
        uintptr_t offset;
    };
    const DbFieldSpec db_fields[] = {
        { "tech_0x20", sc::sdk::glob::kTechnologyDBPtr, 0x20 },
        { "colony_type_0x28", sc::sdk::glob::kColonyTypeDBPtr, 0x28 },
        { "tradition_0x20", sc::sdk::glob::kTraditionDBPtr, 0x20 },
        { "asc_perk_0x20", sc::sdk::glob::kAscPerkDBPtr, 0x20 },
        { "decision_0x20", sc::sdk::glob::kDecisionDBPtr, 0x20 },
    };
    for (const auto& df : db_fields) {
        std::string key = JsonGetString(fields_obj, df.json_key, "");
        if (!key.empty()) {
            if (df.offset + sizeof(void*) > spec->alloc_size) {
                return reject_and_free(std::string("offset out of range for ") + df.json_key);
            }
            void* ptr = FindInLinearDatabase(df.db_rva, key);
            if (!ptr) {
                return reject_and_free(std::string("database lookup failed for ") + df.json_key + "=" + key);
            }
            *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + df.offset) = ptr;
        }
    }

    std::string policy_key = JsonGetString(fields_obj, "policy_0x20", "");
    if (!policy_key.empty()) {
        if (0x30 > spec->alloc_size) {
            return reject_and_free("offset out of range for policy_0x20");
        }
        void* pol_ptr = FindInLinearDatabase(sc::sdk::glob::kPolicyDBPtr, policy_key);
        if (!pol_ptr) {
            return reject_and_free("database lookup failed for policy_0x20=" + policy_key);
        }
        std::string opt_key = JsonGetString(fields_obj, "policy_option_0x28", "");
        int64_t opt_idx = JsonGetInt(fields_obj, "option_index", -1);
        void* opt_ptr = FindPolicyOption(pol_ptr, opt_idx, opt_key);
        if (!opt_ptr) {
            return reject_and_free("database lookup failed for policy_option_0x28=" + opt_key);
        }
        *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + 0x20) = pol_ptr;
        *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + 0x28) = opt_ptr;
    }

    bool force = JsonGetBool(params_json, "force", false);
    if (!force) {
        auto fn_is_valid = reinterpret_cast<FnCmdIsValid>(vt[9]);
        PdxString40 reason{};
        fn_str_init(&reason, "");
        bool valid = fn_is_valid(cmd, &reason);
        std::string raw_reason = ReadLibcppString(reason.data);
        if (static_cast<int8_t>(reason.data[23]) < 0) {
            void* hp = *reinterpret_cast<void**>(reason.data);
            size_t cap = *reinterpret_cast<uint64_t*>(reason.data + 16) & 0x7FFFFFFFFFFFFFFFULL;
            if (hp) fn_str_free(reason.data + 0x18, hp, cap);
        }
        if (!valid) {
            auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);
            fn_dtor(cmd);
            // Strip Clausewitz §X formatting codes for clean UI/LLM text
            std::string clean;
            for (size_t i = 0; i < raw_reason.size(); ++i) {
                if (raw_reason[i] == '\xC2' && i + 2 < raw_reason.size() && static_cast<unsigned char>(raw_reason[i + 1]) == 0xA7) {
                    i += 2;
                    continue;
                }
                if (raw_reason[i] == '\x11' && i + 1 < raw_reason.size()) {
                    i += 1;
                    continue;
                }
                clean.push_back(raw_reason[i]);
            }
            if (clean.empty()) {
                clean = "IsValid returned false (check costs, cooldowns, or prerequisites)";
            }
            return "{\"accepted\":false,\"reason\":\"" + JsonEscape(clean) + "\"}";
        }
    }

    auto fn_post = reinterpret_cast<FnPostCommand>(base + sc::sdk::fn::PostCommand);
    fn_post(cmd, force);
    std::ostringstream oss;
    oss << "{\"accepted\":true,\"command\":\"" << JsonEscape(cmd_name) << "\",\"token\":" << actual_token << "}";
    return oss.str();
}

// ---------------------------------------------------------------------------
// Main-thread queue & hooks (NSOpenGLContext::flushBuffer + CFRunLoopTimer)
// ---------------------------------------------------------------------------

static void DrainMainThreadQueueIfSafe() {
    if (g_bridge.draining.exchange(true)) return;
    if (IsSafeToDispatchOnMainThread()) {
        std::deque<std::function<void()>> batch;
        {
            std::lock_guard<std::mutex> lk(g_bridge.queue_mu);
            batch.swap(g_bridge.main_queue);
        }
        for (auto& fn : batch) {
            fn();
        }
    }
    g_bridge.draining.store(false);
}

static bool RunOnMainThreadSync(std::function<void()> task, int timeout_ms = 2500) {
    if (g_bridge.mode != "active") return false;
    auto done = std::make_shared<std::atomic<bool>>(false);
    auto mu = std::make_shared<std::mutex>();
    auto cv = std::make_shared<std::condition_variable>();

    {
        std::lock_guard<std::mutex> lk(g_bridge.queue_mu);
        g_bridge.main_queue.push_back([task, done, mu, cv]() {
            task();
            {
                std::lock_guard<std::mutex> done_lk(*mu);
                done->store(true);
            }
            cv->notify_all();
        });
    }

    std::unique_lock<std::mutex> lk(*mu);
    return cv->wait_for(lk, std::chrono::milliseconds(timeout_ms), [done]() { return done->load(); });
}

static void SwizzledFlushBuffer(id self, SEL _cmd) {
    DrainMainThreadQueueIfSafe();
    if (g_bridge.orig_flush_buffer) {
        reinterpret_cast<void (*)(id, SEL)>(g_bridge.orig_flush_buffer)(self, _cmd);
    }
}

static void TimerCallback(CFRunLoopTimerRef /*timer*/, void* /*info*/) {
    DrainMainThreadQueueIfSafe();
}

static void InstallMainThreadPump() {
    if (g_bridge.hooked) return;
    Class gl_cls = objc_getClass("NSOpenGLContext");
    if (gl_cls) {
        Method m = class_getInstanceMethod(gl_cls, sel_registerName("flushBuffer"));
        if (m) {
            g_bridge.orig_flush_buffer = method_setImplementation(m, reinterpret_cast<IMP>(SwizzledFlushBuffer));
        }
    }
    CFRunLoopTimerContext ctx{};
    g_bridge.timer_ref = CFRunLoopTimerCreate(
        kCFAllocatorDefault,
        CFAbsoluteTimeGetCurrent() + 0.05,
        0.05,
        0,
        0,
        TimerCallback,
        &ctx
    );
    if (g_bridge.timer_ref) {
        CFRunLoopAddTimer(CFRunLoopGetMain(), g_bridge.timer_ref, kCFRunLoopCommonModes);
    }
    g_bridge.hooked = true;
}

// ---------------------------------------------------------------------------
// JSON-RPC Dispatcher
// ---------------------------------------------------------------------------

static std::string HandleRpcRequest(const std::string& line) {
    std::string id_tok = JsonGetIdToken(line);
    std::string method = JsonGetString(line, "method", "");
    std::string params = JsonGetObject(line, "params");

    auto ok = [&](const std::string& result_json) {
        return "{\"id\":" + id_tok + ",\"ok\":true,\"result\":" + result_json + "}\n";
    };
    auto err = [&](const std::string& msg) {
        return "{\"id\":" + id_tok + ",\"ok\":false,\"error\":\"" + JsonEscape(msg) + "\"}\n";
    };

    if (method == "ping") {
        std::ostringstream oss;
        oss << "{\"pid\":" << getpid()
            << ",\"mode\":\"" << JsonEscape(g_bridge.mode) << "\""
            << ",\"hooked\":" << (g_bridge.hooked ? "true" : "false")
            << ",\"uuid\":\"" << JsonEscape(g_bridge.exe_uuid_str) << "\""
            << ",\"target_uuid\":\"" << JsonEscape(sc::sdk::kTargetUuidStr) << "\""
            << ",\"exe_base\":\"0x" << std::hex << g_bridge.exe_base << std::dec << "\""
            << ",\"supported_commands\":" << sc::sdk::kCommandCount
            << "}";
        return ok(oss.str());
    }

    if (g_bridge.mode != "active") {
        return err("bridge inactive (" + g_bridge.mode + "): LC_UUID mismatch or unsupported build");
    }

    if (method == "get_live_status") {
        LiveStatus st = ReadLiveStatus();
        std::ostringstream oss;
        oss << "{\"in_game\":" << (st.in_game ? "true" : "false")
            << ",\"paused\":" << (st.paused ? "true" : "false")
            << ",\"speed\":" << st.speed
            << ",\"viewed_system\":" << st.viewed_system
            << ",\"sub_tick\":" << st.sub_tick
            << ",\"num_players\":" << st.num_players
            << "}";
        return ok(oss.str());
    }

    if (method == "exec_console") {
        std::string cmd = JsonGetString(params, "command", "");
        if (cmd.empty()) return err("missing params.command");
        ConsoleCallResult res;
        bool ran = RunOnMainThreadSync([&]() { res = ExecConsoleOnMainThread(cmd); });
        if (!ran) return err("timed out waiting for main thread (is a save loaded?)");
        std::ostringstream oss;
        oss << "{\"accepted\":" << (res.ok ? "true" : "false")
            << ",\"output\":\"" << JsonEscape(res.output) << "\"}";
        return ok(oss.str());
    }

    if (method == "sync_autosave") {
        ConsoleCallResult res;
        bool ran = RunOnMainThreadSync([&]() { res = ExecConsoleOnMainThread("autosave"); }, 8000);
        if (!ran) return err("timed out running autosave on main thread");
        std::ostringstream oss;
        oss << "{\"accepted\":" << (res.ok ? "true" : "false")
            << ",\"output\":\"" << JsonEscape(res.output) << "\"}";
        return ok(oss.str());
    }

    if (method == "set_paused") {
        bool target_paused = JsonGetBool(params, "paused", true);
        bool changed = false;
        std::string method_used = "noop";
        bool ok_exec = true;
        std::string out_msg;
        bool ran = RunOnMainThreadSync([&]() {
            LiveStatus cur = ReadLiveStatus();
            if (cur.paused == target_paused) {
                method_used = "already_target";
                return;
            }
            if (cur.in_game && cur.num_players <= 1) {
                std::string r = PostNativeCommandOnMainThread("CPauseGame", "{\"force\":false}");
                if (r.find("\"accepted\":true") != std::string::npos) {
                    changed = true;
                    method_used = "CPauseGame";
                    return;
                }
                out_msg = r;
            }
            ConsoleCallResult res = ExecConsoleOnMainThread(target_paused ? "game_paused true" : "game_paused false");
            ok_exec = res.ok;
            changed = res.ok;
            method_used = "console_fallback";
            out_msg = res.output;
        });
        if (!ran) return err("timed out waiting for main thread");
        LiveStatus st = ReadLiveStatus();
        std::ostringstream oss;
        oss << "{\"accepted\":" << (ok_exec ? "true" : "false")
            << ",\"paused\":" << (st.paused ? "true" : "false")
            << ",\"changed\":" << (changed ? "true" : "false")
            << ",\"method\":\"" << JsonEscape(method_used) << "\""
            << ",\"output\":\"" << JsonEscape(out_msg) << "\"}";
        return ok(oss.str());
    }

    if (method == "set_speed") {
        int64_t target_speed = JsonGetInt(params, "speed", 2);
        if (target_speed < 0) target_speed = 0;
        if (target_speed > 4) target_speed = 4;
        int32_t posted = 0;
        bool ran = RunOnMainThreadSync([&]() {
            LiveStatus st = ReadLiveStatus();
            if (!st.in_game || st.num_players > 1) return;
            int32_t delta = static_cast<int32_t>(target_speed) - st.speed;
            std::string cmd_cls = delta > 0 ? "CIncreaseGameSpeedCommand" : "CDecreaseGameSpeedCommand";
            int32_t steps = delta > 0 ? delta : -delta;
            for (int32_t i = 0; i < steps && i < 4; ++i) {
                std::string r = PostNativeCommandOnMainThread(cmd_cls, "{\"force\":false}");
                if (r.find("\"accepted\":true") != std::string::npos) {
                    ++posted;
                } else {
                    break;
                }
            }
        });
        if (!ran) return err("timed out waiting for main thread");
        std::ostringstream oss;
        oss << "{\"accepted\":true,\"target_speed\":" << target_speed
            << ",\"steps_posted\":" << posted << "}";
        return ok(oss.str());
    }

    if (method == "post_command") {
        std::string cmd_name = JsonGetString(params, "command_class", "");
        if (cmd_name.empty()) return err("missing params.command_class");
        std::string payload_res;
        bool ran = RunOnMainThreadSync([&]() {
            payload_res = PostNativeCommandOnMainThread(cmd_name, params);
        });
        if (!ran) return err("timed out waiting for main thread");
        return ok(payload_res);
    }

    if (method == "exec_scoped_effect") {
        // Atomic single-frame paused dispatch targeting any country_id (player or AI empire)
        int64_t target_id = JsonGetInt(params, "country_id", -1);
        int64_t return_id = JsonGetInt(params, "player_id", 0);
        std::string console_cmd = JsonGetString(params, "command", "");
        std::string effect_body = JsonGetString(params, "effect", "");
        if (console_cmd.empty() && effect_body.empty()) {
            return err("missing params.command or params.effect");
        }
        std::string detail;
        bool ok_flag = false;
        bool ran = RunOnMainThreadSync([&]() {
            LiveStatus ls = ReadLiveStatus();
            if (!ls.in_game || ls.num_players > 1) {
                detail = "not in single-player game";
                return;
            }
            bool switched = false;
            if (target_id >= 0 && target_id != return_id) {
                auto sw = ExecConsoleOnMainThread("play " + std::to_string(target_id));
                switched = sw.ok;
                if (!switched) {
                    detail = "failed switching to empire " + std::to_string(target_id) + ": " + sw.output;
                    return;
                }
            }
            ConsoleCallResult res;
            if (!effect_body.empty()) {
                res = ExecConsoleOnMainThread("effect " + effect_body);
            } else {
                res = ExecConsoleOnMainThread(console_cmd);
            }
            ok_flag = res.ok;
            detail = res.output;
            if (switched) {
                ExecConsoleOnMainThread("play " + std::to_string(return_id));
            }
        });
        if (!ran) return err("timed out waiting for main thread");
        std::ostringstream oss;
        oss << "{\"accepted\":" << (ok_flag ? "true" : "false")
            << ",\"country_id\":" << target_id
            << ",\"output\":\"" << JsonEscape(detail) << "\"}";
        return ok(oss.str());
    }

    if (method == "list_commands") {
        std::ostringstream oss;
        oss << "[";
        for (size_t i = 0; i < sc::sdk::kCommandCount; ++i) {
            if (i > 0) oss << ",";
            const auto& c = sc::sdk::kCommands[i];
            oss << "{\"name\":\"" << JsonEscape(c.name)
                << "\",\"token\":" << c.token
                << ",\"has_factory\":" << (c.factory_rva ? "true" : "false")
                << ",\"alloc_size\":" << c.alloc_size << "}";
        }
        oss << "]";
        return ok(oss.str());
    }

    return err("unknown method: " + method);
}

// ---------------------------------------------------------------------------
// Unix Domain Socket IPC Thread
// ---------------------------------------------------------------------------

static void IpcServerLoop() {
    while (g_bridge.running.load()) {
        int cfd = accept(g_bridge.listen_fd, nullptr, nullptr);
        if (cfd < 0) {
            if (!g_bridge.running.load()) break;
            if (errno == EINTR) continue;
            usleep(10000);
            continue;
        }
        std::string buf;
        char chunk[4096];
        while (true) {
            ssize_t n = read(cfd, chunk, sizeof(chunk));
            if (n <= 0) break;
            buf.append(chunk, static_cast<size_t>(n));
            size_t nl;
            while ((nl = buf.find('\n')) != std::string::npos) {
                std::string line = buf.substr(0, nl);
                buf.erase(0, nl + 1);
                if (line.empty()) continue;
                std::string resp = HandleRpcRequest(line);
                (void)write(cfd, resp.data(), resp.size());
            }
        }
        close(cfd);
    }
}

static bool StartIpcServer(const std::string& sock_path) {
    if (sock_path.empty() || sock_path.size() >= sizeof(sockaddr_un::sun_path)) {
        return false;
    }
    unlink(sock_path.c_str());
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return false;

    struct sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, sock_path.c_str(), sizeof(addr.sun_path) - 1);

    if (bind(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
        close(fd);
        return false;
    }
    chmod(sock_path.c_str(), 0600);
    if (listen(fd, 8) != 0) {
        close(fd);
        unlink(sock_path.c_str());
        return false;
    }
    g_bridge.socket_path = sock_path;
    g_bridge.listen_fd = fd;
    g_bridge.running.store(true);
    g_bridge.server_thread = std::thread(IpcServerLoop);
    return true;
}

static void StopBridge() {
    g_bridge.running.store(false);
    if (g_bridge.listen_fd >= 0) {
        shutdown(g_bridge.listen_fd, SHUT_RDWR);
        close(g_bridge.listen_fd);
        g_bridge.listen_fd = -1;
    }
    if (g_bridge.server_thread.joinable()) {
        g_bridge.server_thread.join();
    }
    if (!g_bridge.socket_path.empty()) {
        unlink(g_bridge.socket_path.c_str());
        g_bridge.socket_path.clear();
    }
}

static bool EndsWith(const std::string& s, const std::string& suffix) {
    return s.size() >= suffix.size() &&
           s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
}

__attribute__((constructor))
static void StellarisBridgeInit() {
    const char* selftest_sock = getenv("STELLARIS_BRIDGE_SELFTEST_SOCK");
    const char* force_ipc = getenv("STELLARIS_BRIDGE_FORCE_IPC");
    const char* env_sock = getenv("STELLARIS_BRIDGE_SOCK");

    uintptr_t base = 0;
    uint8_t uuid[16] = {};
    std::string exe_path;
    bool has_uuid = FindMainExecutable(&base, uuid, &exe_path);

    g_bridge.exe_base = base;
    g_bridge.exe_path = exe_path;
    if (has_uuid) {
        std::memcpy(g_bridge.exe_uuid, uuid, 16);
        FormatUuid(uuid, g_bridge.exe_uuid_str);
    }

    bool is_stellaris = EndsWith(exe_path, "/stellaris") || EndsWith(exe_path, "/Stellaris");
    bool uuid_ok = has_uuid && (std::memcmp(uuid, sc::sdk::kTargetUuid, 16) == 0);

    if (!is_stellaris && !selftest_sock && !force_ipc) {
        // Silently pass through when DYLD_INSERT_LIBRARIES is inherited by child helper processes.
        return;
    }

    std::string sock_path;
    if (selftest_sock && selftest_sock[0] != '\0') {
        sock_path = selftest_sock;
    } else if (env_sock && env_sock[0] != '\0') {
        sock_path = env_sock;
    } else {
        sock_path = "/tmp/stellaris_council_" + std::to_string(getuid()) + ".sock";
    }

    if (uuid_ok && is_stellaris) {
        g_bridge.mode = "active";
        InstallMainThreadPump();
        fprintf(stderr,
                "[stellaris_bridge] ACTIVE Stellaris v4.6.2 arm64 verified (uuid=%s, base=0x%lx, sock=%s)\n",
                g_bridge.exe_uuid_str, static_cast<unsigned long>(base), sock_path.c_str());
    } else {
        g_bridge.mode = "version_mismatch";
        fprintf(stderr,
                "[stellaris_bridge] PASS-THROUGH mode (exe=%s, uuid=%s != %s): 0 hooks installed.\n",
                exe_path.c_str(), g_bridge.exe_uuid_str, sc::sdk::kTargetUuidStr);
    }

    StartIpcServer(sock_path);
    atexit(StopBridge);
}

} // namespace
