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
#include <mach/mach.h>
#include <mach/mach_vm.h>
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

// ---------------------------------------------------------------------------
// Safe memory reads via mach_vm_read_overwrite (never SIGSEGVs on stale ptrs)
// ---------------------------------------------------------------------------

static bool SafeReadBytes(uintptr_t addr, void* dst, size_t len) {
    if (addr < 0x10000ULL || !dst || len == 0) return false;
    mach_vm_size_t out_size = 0;
    kern_return_t kr = mach_vm_read_overwrite(
        mach_task_self(),
        static_cast<mach_vm_address_t>(addr),
        static_cast<mach_vm_size_t>(len),
        reinterpret_cast<mach_vm_address_t>(dst),
        &out_size
    );
    return kr == KERN_SUCCESS && out_size == static_cast<mach_vm_size_t>(len);
}

template <typename T>
static bool SafeRead(uintptr_t addr, T* out) {
    return SafeReadBytes(addr, out, sizeof(T));
}

static std::string SafeReadLibcppString(uintptr_t raw24_addr) {
    uint8_t raw24[24]{};
    if (!SafeReadBytes(raw24_addr, raw24, sizeof(raw24))) return "";
    int8_t tag = static_cast<int8_t>(raw24[23]);
    if (tag >= 0) {
        size_t len = static_cast<size_t>(tag);
        if (len > 22) len = 22;
        return std::string(reinterpret_cast<const char*>(raw24), len);
    }
    uintptr_t heap_ptr = 0;
    uint64_t len = 0;
    std::memcpy(&heap_ptr, raw24, sizeof(heap_ptr));
    std::memcpy(&len, raw24 + 8, sizeof(len));
    if (heap_ptr < 0x10000ULL || len == 0 || len > 65536) return "";
    std::string out(static_cast<size_t>(len), '\0');
    if (!SafeReadBytes(heap_ptr, &out[0], static_cast<size_t>(len))) return "";
    return out;
}

static std::string ReadLibcppString(const uint8_t* raw24) {
    return SafeReadLibcppString(reinterpret_cast<uintptr_t>(raw24));
}

// Stellaris CDate decoding verified from CDate::AddYears (0x00d7ef68):
//   epoch = 43800000 (0x029c55c0), 8640 ticks/year (12 * 30 * 24).
static std::string DecodeGameDate(int32_t tick) {
    constexpr int64_t kEpoch = static_cast<int64_t>(sc::sdk::off::kDateEpochTicks);
    constexpr int64_t kTicksPerYear = static_cast<int64_t>(sc::sdk::off::kDateTicksPerYear);
    if (tick < kEpoch || tick > kEpoch + 10000LL * kTicksPerYear) return "";
    int64_t offset = static_cast<int64_t>(tick) - kEpoch;
    int64_t year = offset / kTicksPerYear;
    int64_t days = (offset - year * kTicksPerYear) / 24;
    int64_t month = (days / 30) + 1;
    int64_t day = (days % 30) + 1;
    char buf[32];
    snprintf(buf, sizeof(buf), "%04lld.%02lld.%02lld", year, month, day);
    return std::string(buf);
}

static std::string CleanClausewitzText(const std::string& raw) {
    std::string clean;
    clean.reserve(raw.size());
    for (size_t i = 0; i < raw.size(); ++i) {
        if (raw[i] == '\xC2' && i + 2 < raw.size() && static_cast<unsigned char>(raw[i + 1]) == 0xA7) {
            i += 2;
            continue;
        }
        if (raw[i] == '\x11' && i + 1 < raw.size()) {
            i += 1;
            continue;
        }
        clean.push_back(raw[i]);
    }
    return clean;
}

static void FreePdxStringHeapIfLong(uint8_t* pdx_str_40, FnPdxStringFree fn_str_free) {
    if (!pdx_str_40 || !fn_str_free) return;
    if (static_cast<int8_t>(pdx_str_40[23]) < 0) {
        void* hp = *reinterpret_cast<void**>(pdx_str_40);
        size_t cap = *reinterpret_cast<uint64_t*>(pdx_str_40 + 16) & 0x7FFFFFFFFFFFFFFFULL;
        if (hp) fn_str_free(pdx_str_40 + 0x18, hp, cap);
    }
}

using FnOperatorNew = void* (*)(size_t size);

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
    uintptr_t ptr = 0;
    if (!SafeRead<uintptr_t>(g_bridge.exe_base + sc::sdk::glob::kInGameIdlerPtr, &ptr)) return nullptr;
    return reinterpret_cast<void*>(ptr);
}

static void* GetGameState() {
    if (g_bridge.mode != "active" || !g_bridge.exe_base) return nullptr;
    uintptr_t ptr = 0;
    if (!SafeRead<uintptr_t>(g_bridge.exe_base + sc::sdk::glob::kGameStatePtr, &ptr)) return nullptr;
    return reinterpret_cast<void*>(ptr);
}

static bool IsSafeToDispatchOnMainThread() {
    if (!pthread_main_np()) return false;
    void* idler = GetInGameIdler();
    if (!idler) return false;
    auto base = reinterpret_cast<uintptr_t>(idler);
    uint8_t exiting = 1;
    uint8_t mid_tick = 1;
    if (!SafeRead<uint8_t>(base + sc::sdk::off::kIdlerExiting, &exiting)) return false;
    if (!SafeRead<uint8_t>(base + sc::sdk::off::kIdlerInMidTick, &mid_tick)) return false;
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
    int32_t tick = 0;
    std::string game_date;
    int32_t open_event_count = 0;
};

static LiveStatus ReadLiveStatus() {
    LiveStatus st;
    void* idler = GetInGameIdler();
    void* gs = GetGameState();
    if (idler) {
        auto b = reinterpret_cast<uintptr_t>(idler);
        uint8_t exiting = 1;
        uint8_t paused = 1;
        if (SafeRead<uint8_t>(b + sc::sdk::off::kIdlerExiting, &exiting)) {
            st.in_game = (exiting == 0);
        }
        if (SafeRead<uint8_t>(b + sc::sdk::off::kIdlerGamePaused, &paused)) {
            st.paused = (paused != 0);
        }
        (void)SafeRead<int32_t>(b + sc::sdk::off::kIdlerGameSpeed, &st.speed);
        (void)SafeRead<int32_t>(b + sc::sdk::off::kIdlerViewedSystem, &st.viewed_system);
    }
    if (gs) {
        auto b = reinterpret_cast<uintptr_t>(gs);
        (void)SafeRead<int32_t>(b + sc::sdk::off::kGameStateSubTick, &st.sub_tick);
        (void)SafeRead<int32_t>(b + sc::sdk::off::kGameStateNumPlayers, &st.num_players);
        if (SafeRead<int32_t>(b + sc::sdk::off::kGameStateDate, &st.tick)) {
            st.game_date = DecodeGameDate(st.tick);
        }
    }
    // Live event-window array offset in CInGameIdler is not yet statically verified.
    st.open_event_count = 0;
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
    uintptr_t db = 0;
    if (!SafeRead<uintptr_t>(g_bridge.exe_base + db_global_rva, &db) || db < 0x10000ULL) {
        return nullptr;
    }
    int32_t count = 0;
    uintptr_t items_addr = 0;
    if (!SafeRead<int32_t>(db + 0x4c, &count)) return nullptr;
    if (!SafeRead<uintptr_t>(db + 0x40, &items_addr)) return nullptr;
    if (items_addr < 0x10000ULL || count <= 0 || count > 100000) return nullptr;
    for (int32_t i = 0; i < count; ++i) {
        uintptr_t obj = 0;
        if (!SafeRead<uintptr_t>(items_addr + static_cast<uintptr_t>(i) * sizeof(uintptr_t), &obj)) {
            continue;
        }
        if (obj < 0x10000ULL) continue;
        // Key PdxString (std::string at +0x10 inside PdxString) sits at obj + 0x10
        std::string cur = SafeReadLibcppString(obj + 0x10);
        if (cur == key) {
            return reinterpret_cast<void*>(obj);
        }
    }
    return nullptr;
}

static void* FindPolicyOption(void* policy_ptr, int64_t option_index, const std::string& option_key) {
    if (!policy_ptr) return nullptr;
    uintptr_t p = reinterpret_cast<uintptr_t>(policy_ptr);
    int32_t opt_count = 0;
    uintptr_t opts_addr = 0;
    if (!SafeRead<int32_t>(p + 0x2c4, &opt_count)) return nullptr;
    if (!SafeRead<uintptr_t>(p + 0x2b8, &opts_addr)) return nullptr;
    if (opts_addr < 0x10000ULL || opt_count <= 0 || opt_count > 1024) return nullptr;
    if (!option_key.empty()) {
        for (int32_t j = 0; j < opt_count; ++j) {
            uintptr_t opt = 0;
            if (!SafeRead<uintptr_t>(opts_addr + static_cast<uintptr_t>(j) * sizeof(uintptr_t), &opt)) {
                continue;
            }
            if (opt < 0x10000ULL) continue;
            if (SafeReadLibcppString(opt + 0x10) == option_key) {
                return reinterpret_cast<void*>(opt);
            }
        }
    }
    if (option_index >= 0 && option_index < opt_count) {
        uintptr_t opt = 0;
        if (SafeRead<uintptr_t>(opts_addr + static_cast<uintptr_t>(option_index) * sizeof(uintptr_t), &opt)) {
            return reinterpret_cast<void*>(opt);
        }
    }
    return nullptr;
}

// Allocate & zero-init a command via OperatorNew, install its verified vtable,
// and initialize the base CCommand header (+0x10 = -1) without invoking Clone().
static void* AllocateDefaultCommand(const sc::sdk::CommandSpec* spec, std::string* err_out) {
    if (!spec || spec->alloc_size < 0x20 || spec->alloc_size > 4096) {
        if (err_out) *err_out = "invalid command alloc_size";
        return nullptr;
    }
    uintptr_t base = g_bridge.exe_base;
    auto fn_new = reinterpret_cast<FnOperatorNew>(base + sc::sdk::fn::OperatorNew);
    void* cmd = fn_new(spec->alloc_size);
    if (!cmd) {
        if (err_out) *err_out = "OperatorNew returned null";
        return nullptr;
    }
    std::memset(cmd, 0, spec->alloc_size);
    uintptr_t vt_addr = base + spec->vtable_rva;
    *reinterpret_cast<uintptr_t*>(cmd) = vt_addr;
    *reinterpret_cast<int32_t*>(reinterpret_cast<uintptr_t>(cmd) + 0x10) = -1;

    uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
    auto fn_get_type = reinterpret_cast<FnCmdGetType>(vt[11]);
    uint32_t actual_token = fn_get_type(cmd);
    if (actual_token != spec->token) {
        auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);
        fn_dtor(cmd);
        if (err_out) *err_out = "command token mismatch";
        return nullptr;
    }
    return cmd;
}

static bool ApplyCommandFields(
    void* cmd,
    const sc::sdk::CommandSpec* spec,
    const std::string& fields_obj,
    std::string* err_out
) {
    uintptr_t base = g_bridge.exe_base;
    auto fn_str_init = reinterpret_cast<FnPdxStringInit>(base + sc::sdk::fn::PdxStringInitFromCStr);
    auto fn_str_free = reinterpret_cast<FnPdxStringFree>(base + sc::sdk::fn::PdxStringFreeHeap);

    // Typed key-prefix scanner: only matches actual JSON keys ("<prefix><hex>": ...)
    auto apply_prefixed = [&](const char* prefix, size_t width, auto&& writer) {
        size_t plen = std::strlen(prefix);
        size_t search_pos = 0;
        while ((search_pos = fields_obj.find(prefix, search_pos)) != std::string::npos) {
            if (search_pos == 0 || fields_obj[search_pos - 1] != '"') {
                search_pos += plen;
                continue;
            }
            size_t end_q = fields_obj.find('"', search_pos);
            if (end_q == std::string::npos) break;
            // Confirm this is a key (followed by optional ws + ':')
            size_t after = end_q + 1;
            SkipWs(fields_obj, after);
            if (after >= fields_obj.size() || fields_obj[after] != ':') {
                search_pos = end_q + 1;
                continue;
            }
            std::string full_key = fields_obj.substr(search_pos, end_q - search_pos);
            char* endptr = nullptr;
            unsigned long off = strtoul(full_key.c_str() + plen, &endptr, 16);
            if (endptr && *endptr == '\0' && off >= 0x18 && off + width <= spec->alloc_size) {
                writer(full_key, static_cast<uintptr_t>(off));
            }
            search_pos = end_q + 1;
        }
    };

    apply_prefixed("u32_0x", 4, [&](const std::string& k, uintptr_t off) {
        uint32_t val = static_cast<uint32_t>(JsonGetInt(fields_obj, k, 0));
        *reinterpret_cast<uint32_t*>(reinterpret_cast<uintptr_t>(cmd) + off) = val;
    });
    apply_prefixed("i32_0x", 4, [&](const std::string& k, uintptr_t off) {
        int32_t val = static_cast<int32_t>(JsonGetInt(fields_obj, k, 0));
        *reinterpret_cast<int32_t*>(reinterpret_cast<uintptr_t>(cmd) + off) = val;
    });
    apply_prefixed("bool_0x", 1, [&](const std::string& k, uintptr_t off) {
        uint8_t val = JsonGetBool(fields_obj, k, false) ? 1 : 0;
        *reinterpret_cast<uint8_t*>(reinterpret_cast<uintptr_t>(cmd) + off) = val;
    });
    apply_prefixed("str_0x", 0x28, [&](const std::string& k, uintptr_t off) {
        std::string val = JsonGetString(fields_obj, k, "");
        uint8_t* dst = reinterpret_cast<uint8_t*>(cmd) + off;
        FreePdxStringHeapIfLong(dst, fn_str_free);
        std::memset(dst, 0, 0x28);
        fn_str_init(dst, val.c_str());
    });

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
        { "building_0x20", sc::sdk::glob::kBuildingTypeDBPtr, 0x20 },
        { "district_0x20", sc::sdk::glob::kDistrictTypeDBPtr, 0x20 },
        { "zone_0x20", sc::sdk::glob::kZoneTypeDBPtr, 0x20 },
        { "resolution_0x20", sc::sdk::glob::kResolutionTypeDBPtr, 0x20 },
        { "resource_0x20", sc::sdk::glob::kStrategicResourceDBPtr, 0x20 },
        { "relic_0x20", sc::sdk::glob::kRelicsDBPtr, 0x20 },
        { "diplo_action_0x20", sc::sdk::glob::kDiploActionTypeDBPtr, 0x20 },
        { "wargoal_0x20", sc::sdk::glob::kWarGoalTypeDBPtr, 0x20 },
        { "starbase_module_0x20", sc::sdk::glob::kStarbaseModuleDBPtr, 0x20 },
        { "starbase_building_0x20", sc::sdk::glob::kStarbaseBuildingDBPtr, 0x20 },
    };
    for (const auto& df : db_fields) {
        std::string key = JsonGetString(fields_obj, df.json_key, "");
        if (!key.empty()) {
            if (df.offset + sizeof(void*) > spec->alloc_size) {
                if (err_out) *err_out = std::string("offset out of range for ") + df.json_key;
                return false;
            }
            void* ptr = FindInLinearDatabase(df.db_rva, key);
            if (!ptr) {
                if (err_out) *err_out = std::string("database lookup failed for ") + df.json_key + "=" + key;
                return false;
            }
            *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + df.offset) = ptr;
        }
    }

    std::string policy_key = JsonGetString(fields_obj, "policy_0x20", "");
    if (!policy_key.empty()) {
        if (0x30 > spec->alloc_size) {
            if (err_out) *err_out = "offset out of range for policy_0x20";
            return false;
        }
        void* pol_ptr = FindInLinearDatabase(sc::sdk::glob::kPolicyDBPtr, policy_key);
        if (!pol_ptr) {
            if (err_out) *err_out = "database lookup failed for policy_0x20=" + policy_key;
            return false;
        }
        std::string opt_key = JsonGetString(fields_obj, "policy_option_0x28", "");
        int64_t opt_idx = JsonGetInt(fields_obj, "option_index", -1);
        void* opt_ptr = FindPolicyOption(pol_ptr, opt_idx, opt_key);
        if (!opt_ptr) {
            if (err_out) *err_out = "database lookup failed for policy_option_0x28=" + opt_key;
            return false;
        }
        *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + 0x20) = pol_ptr;
        *reinterpret_cast<void**>(reinterpret_cast<uintptr_t>(cmd) + 0x28) = opt_ptr;
    }
    return true;
}

static bool ValidateCommandOnMainThread(void* cmd, std::string* reason_out) {
    uintptr_t base = g_bridge.exe_base;
    auto fn_str_init = reinterpret_cast<FnPdxStringInit>(base + sc::sdk::fn::PdxStringInitFromCStr);
    auto fn_str_free = reinterpret_cast<FnPdxStringFree>(base + sc::sdk::fn::PdxStringFreeHeap);
    uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
    auto fn_is_valid = reinterpret_cast<FnCmdIsValid>(vt[9]);
    PdxString40 reason{};
    fn_str_init(&reason, "");
    bool valid = fn_is_valid(cmd, &reason);
    std::string raw_reason = ReadLibcppString(reason.data);
    FreePdxStringHeapIfLong(reason.data, fn_str_free);
    if (reason_out) {
        std::string clean = CleanClausewitzText(raw_reason);
        if (!valid && clean.empty()) {
            clean = "IsValid returned false (check costs, cooldowns, or prerequisites)";
        }
        *reason_out = clean;
    }
    return valid;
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

    std::string alloc_err;
    void* cmd = AllocateDefaultCommand(spec, &alloc_err);
    if (!cmd) {
        return "{\"accepted\":false,\"reason\":\"" + JsonEscape(alloc_err) + "\"}";
    }
    uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
    auto reject_and_free = [&](const std::string& reason) {
        auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);
        fn_dtor(cmd);
        return "{\"accepted\":false,\"reason\":\"" + JsonEscape(reason) + "\"}";
    };

    std::string fields_obj = JsonGetObject(params_json, "fields");
    std::string field_err;
    if (!ApplyCommandFields(cmd, spec, fields_obj, &field_err)) {
        return reject_and_free(field_err);
    }

    bool force = JsonGetBool(params_json, "force", false);
    if (!force) {
        std::string reason;
        if (!ValidateCommandOnMainThread(cmd, &reason)) {
            return reject_and_free(reason);
        }
    }

    auto fn_post = reinterpret_cast<FnPostCommand>(g_bridge.exe_base + sc::sdk::fn::PostCommand);
    fn_post(cmd, force);
    std::ostringstream oss;
    oss << "{\"accepted\":true,\"command\":\"" << JsonEscape(cmd_name) << "\",\"token\":" << spec->token << "}";
    return oss.str();
}

static std::string DryRunCommandOnMainThread(const std::string& cmd_name, const std::string& params_json) {
    LiveStatus ls = ReadLiveStatus();
    if (!ls.in_game) {
        return "{\"valid\":false,\"reason\":\"not in game\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
    }
    if (ls.num_players > 1) {
        return "{\"valid\":false,\"reason\":\"multiplayer session refused\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
    }
    const auto* spec = FindCommandSpec(cmd_name);
    if (!spec) {
        return "{\"valid\":false,\"reason\":\"unknown command class\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
    }
    std::string alloc_err;
    void* cmd = AllocateDefaultCommand(spec, &alloc_err);
    if (!cmd) {
        return "{\"valid\":false,\"reason\":\"" + JsonEscape(alloc_err) + "\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
    }
    uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
    auto fn_dtor = reinterpret_cast<FnCmdDtorDel>(vt[1]);

    std::string fields_obj = JsonGetObject(params_json, "fields");
    std::string field_err;
    if (!ApplyCommandFields(cmd, spec, fields_obj, &field_err)) {
        fn_dtor(cmd);
        return "{\"valid\":false,\"reason\":\"" + JsonEscape(field_err) + "\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
    }
    std::string reason;
    bool valid = ValidateCommandOnMainThread(cmd, &reason);
    fn_dtor(cmd);
    return "{\"valid\":" + std::string(valid ? "true" : "false")
        + ",\"reason\":\"" + JsonEscape(reason)
        + "\",\"command\":\"" + JsonEscape(cmd_name) + "\"}";
}

static std::string QueueBuildableOnMainThread(const std::string& params_json) {
    std::string kind = JsonGetString(params_json, "kind", "");
    std::string key = JsonGetString(params_json, "key", "");
    uint32_t country_id = static_cast<uint32_t>(JsonGetInt(params_json, "country_id", 0));
    uint32_t planet_id = static_cast<uint32_t>(JsonGetInt(params_json, "planet_id", 0));
    uint32_t colony_id = static_cast<uint32_t>(JsonGetInt(params_json, "colony_id", planet_id));
    uint32_t queue_id = static_cast<uint32_t>(JsonGetInt(params_json, "queue_id", 0));
    uint32_t zone_id = static_cast<uint32_t>(JsonGetInt(params_json, "zone_id", 0));
    bool dry_run = JsonGetBool(params_json, "dry_run", false);

    auto reply = [&](bool accepted, bool valid, const std::string& reason) {
        return "{\"accepted\":" + std::string(accepted ? "true" : "false")
            + ",\"valid\":" + std::string(valid ? "true" : "false")
            + ",\"reason\":\"" + JsonEscape(reason)
            + "\",\"kind\":\"" + JsonEscape(kind)
            + "\",\"key\":\"" + JsonEscape(key) + "\"}";
    };

    LiveStatus ls = ReadLiveStatus();
    if (!ls.in_game) return reply(false, false, "not in game");
    if (ls.num_players > 1) return reply(false, false, "multiplayer session refused");

    // Gate kinds requiring unverified embedded/reference object copy-constructors cleanly.
    if (kind == "ship") {
        return reply(false, false, "ship buildable requires live CShipDesignImplementation copy (1376B); gated off for safety");
    }
    if (kind == "blocker") {
        return reply(false, false, "blocker buildable requires live CDeposit reference-object resolver; gated off for safety");
    }

    uintptr_t db_rva = 0;
    uintptr_t buildable_vt_rva = 0;
    size_t buildable_size = 0;
    bool is_planet_buildable = false;
    bool is_starbase_buildable = false;

    if (kind == "building") {
        db_rva = sc::sdk::glob::kBuildingTypeDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableBuilding;
        buildable_size = 0x20;
        is_planet_buildable = true;
    } else if (kind == "district") {
        db_rva = sc::sdk::glob::kDistrictTypeDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableDistrict;
        buildable_size = 0x18;
        is_planet_buildable = true;
    } else if (kind == "zone") {
        db_rva = sc::sdk::glob::kZoneTypeDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableZone;
        buildable_size = 0x20;
        is_planet_buildable = true;
    } else if (kind == "starbase_module") {
        db_rva = sc::sdk::glob::kStarbaseModuleDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableStarbaseModule;
        buildable_size = 0x20;
        is_starbase_buildable = true;
    } else if (kind == "starbase_building") {
        db_rva = sc::sdk::glob::kStarbaseBuildingDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableStarbaseBuilding;
        buildable_size = 0x20;
        is_starbase_buildable = true;
    } else if (kind == "starbase_upgrade") {
        db_rva = sc::sdk::glob::kStarbaseLevelTypeDBPtr;
        buildable_vt_rva = sc::sdk::vt::CBuildableStarbaseUpgrade;
        buildable_size = 0x18;
        is_starbase_buildable = true;
    } else {
        return reply(false, false, "unsupported buildable kind: " + kind);
    }

    if (key.empty()) return reply(false, false, "missing params.key");
    void* db_obj = FindInLinearDatabase(db_rva, key);
    if (!db_obj) return reply(false, false, "database lookup failed for " + kind + "=" + key);

    const auto* cmd_spec = FindCommandSpec("CAddBuildableToQueueCommand");
    if (!cmd_spec) return reply(false, false, "CAddBuildableToQueueCommand missing from SDK");

    uintptr_t base = g_bridge.exe_base;
    auto fn_new = reinterpret_cast<FnOperatorNew>(base + sc::sdk::fn::OperatorNew);
    void* bld = fn_new(buildable_size);
    if (!bld) return reply(false, false, "OperatorNew failed for buildable");
    std::memset(bld, 0, buildable_size);

    uintptr_t bld_addr = reinterpret_cast<uintptr_t>(bld);
    uintptr_t bld_vt_addr = base + buildable_vt_rva;
    *reinterpret_cast<uintptr_t*>(bld_addr) = bld_vt_addr;
    *reinterpret_cast<void**>(bld_addr + 0x08) = db_obj;

    // Verify vtable slots 3 & 4 before touching command queue
    uintptr_t slot3 = 0, slot4 = 0;
    if (!SafeRead<uintptr_t>(bld_vt_addr + 3 * sizeof(uintptr_t), &slot3) ||
        !SafeRead<uintptr_t>(bld_vt_addr + 4 * sizeof(uintptr_t), &slot4)) {
        delete[] reinterpret_cast<uint8_t*>(bld);
        return reply(false, false, "failed reading buildable vtable slots 3/4");
    }
    if (is_planet_buildable) {
        if (slot3 != base + sc::sdk::fn::BuildableBaseSlot3 ||
            slot4 != base + sc::sdk::fn::BuildableBaseSlot4) {
            return reply(false, false, "planet buildable vtable slot 3/4 mismatch");
        }
    } else if (is_starbase_buildable) {
        if (slot4 != base + sc::sdk::fn::BuildableBaseSlot4) {
            return reply(false, false, "starbase buildable vtable slot 4 mismatch");
        }
    }

    // Populate verified buildable target fields from factory (0x00e9bdf0..0x00e9c118)
    if (kind == "building") {
        *reinterpret_cast<uint32_t*>(bld_addr + 0x10) = colony_id;
        *reinterpret_cast<uint32_t*>(bld_addr + 0x14) = zone_id;
        *reinterpret_cast<uint32_t*>(bld_addr + 0x18) = 0xFFFFFFFFu;
    } else if (kind == "district") {
        *reinterpret_cast<uint32_t*>(bld_addr + 0x10) = colony_id;
    } else if (kind == "zone") {
        *reinterpret_cast<uint32_t*>(bld_addr + 0x10) = colony_id;
        *reinterpret_cast<uint32_t*>(bld_addr + 0x14) = zone_id;
        *reinterpret_cast<uint32_t*>(bld_addr + 0x18) = 0;
    } else if (kind == "starbase_module" || kind == "starbase_building") {
        uint64_t packed = static_cast<uint64_t>(queue_id) | (static_cast<uint64_t>(zone_id) << 32);
        *reinterpret_cast<uint64_t*>(bld_addr + 0x10) = packed;
    } else if (kind == "starbase_upgrade") {
        *reinterpret_cast<uint32_t*>(bld_addr + 0x10) = queue_id;
    }

    std::string alloc_err;
    void* cmd = AllocateDefaultCommand(cmd_spec, &alloc_err);
    if (!cmd) {
        uintptr_t* bvt = *reinterpret_cast<uintptr_t**>(bld);
        reinterpret_cast<FnCmdDtorDel>(bvt[1])(bld);
        return reply(false, false, alloc_err);
    }
    uintptr_t cmd_addr = reinterpret_cast<uintptr_t>(cmd);
    *reinterpret_cast<void**>(cmd_addr + 0x20) = bld;
    *reinterpret_cast<uint32_t*>(cmd_addr + 0x28) = country_id;
    *reinterpret_cast<uint32_t*>(cmd_addr + 0x2c) = queue_id;

    std::string reason;
    bool valid = ValidateCommandOnMainThread(cmd, &reason);
    if (!valid || dry_run) {
        uintptr_t* vt = *reinterpret_cast<uintptr_t**>(cmd);
        reinterpret_cast<FnCmdDtorDel>(vt[1])(cmd);
        return reply(false, valid, reason);
    }

    auto fn_post = reinterpret_cast<FnPostCommand>(base + sc::sdk::fn::PostCommand);
    fn_post(cmd, false);
    return reply(true, true, reason);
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
            << ",\"game_date\":\"" << JsonEscape(st.game_date) << "\""
            << ",\"tick\":" << st.tick
            << ",\"open_event_count\":" << st.open_event_count
            << "}";
        return ok(oss.str());
    }

    if (method == "get_active_events") {
        return ok("{\"supported\":false,\"events\":[],\"diagnostic\":\"CInGameIdler open event-window array offset is not yet statically verified on Stellaris v4.6.2 (9281) arm64; live window enumeration gated off for safety. Resolved refs: CEventWindowOption::PostEventOptionSelection=0x0160ec80, CSelectEventOptionCommand ctor=0x0050f130, copy=0x0050f248, CEventWindow vtable=0x033d3cc0.\"}");
    }

    if (method == "select_event_option") {
        int64_t window_id = JsonGetInt(params, "window_id", 0);
        int64_t option_index = JsonGetInt(params, "option_index", -1);
        std::ostringstream oss;
        oss << "{\"accepted\":false"
            << ",\"window_id\":" << window_id
            << ",\"option_index\":" << option_index
            << ",\"reason\":\"live event window enumeration is gated off (supported=false) on v4.6.2 arm64; refusing to dereference unverified window_id\"}";
        return ok(oss.str());
    }

    if (method == "dry_run_command") {
        std::string cmd_name = JsonGetString(params, "command_class", "");
        if (cmd_name.empty()) return err("missing params.command_class");
        std::string payload_res;
        bool ran = RunOnMainThreadSync([&]() {
            payload_res = DryRunCommandOnMainThread(cmd_name, params);
        });
        if (!ran) return err("timed out waiting for main thread");
        return ok(payload_res);
    }

    if (method == "queue_buildable") {
        std::string kind = JsonGetString(params, "kind", "");
        if (kind.empty()) return err("missing params.kind");
        std::string payload_res;
        bool ran = RunOnMainThreadSync([&]() {
            payload_res = QueueBuildableOnMainThread(params);
        });
        if (!ran) return err("timed out waiting for main thread");
        return ok(payload_res);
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
