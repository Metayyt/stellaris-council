<div align="center">

# Stellaris Council

[English](README.md) · **简体中文**

*为《群星》造一座运行在 macOS Apple Silicon 原生进程里的 AI 帝国战略议会——不作弊、不烧 token、能动嘴、能拖拽、直连引擎。*

![Platform](https://img.shields.io/badge/platform-macOS%20arm64-1b2b48)
![Stellaris](https://img.shields.io/badge/Stellaris-v4.6.2%20(9281)-1d5bd6)
![Python](https://img.shields.io/badge/python-3.9%2B%20零依赖-0d7a5f)
![MCP](https://img.shields.io/badge/MCP-v0.3.0-b45309)
![License](https://img.shields.io/badge/license-MIT%20%2B%20NO%20CLAUDE-52627a)

</div>

---

## 为什么做这个？

几乎所有 P 社大模型项目都会撞上同一堵墙：

1. 直接把存档丢给 LLM——恭喜，它一眼看穿堕落帝国舰队战力，战争迷雾当场报废；
2. 让 LLM 自己去点每一座全息剧院——恭喜，你刚刚烧掉 5 万 token 只为了修 4 个人口的宜居度；
3. 更现实的是——市面上开源的群星注入桥，**几乎全是 Windows 专属**。

**Stellaris Council** 在原生 macOS `arm64` 上把这套玩法重写了一遍，核心信条只有一句话：

> **LLM 决定帝国想成为什么，确定性总督负责把地种明白。**

你只要用文字——或者**直接按住麦克风说话**——告诉战略议会你的执政方针（比如 *"走精兵科研流，绝不毁掉当前贸易协定"*）。它**只能看到玩家真正能看到的情报**，花矿前自动核算月结贸易承诺，遇到奇怪事件会先翻本地 Clausewitz 脚本和官方 Wiki，再通过游戏自己的原生 UI 命令执行合法操作。界面还做成了类似 **Orch 的自由拖拽悬浮工作台**，配上 `Cmd+Shift+H` 置顶 macOS 悬浮小窗和标准 **MCP v0.3.0**，想自己用、还是接给任何外部 Agent 都随你。

---

## 我们的技术做法（硬核拆解）

不搞黑盒、不开虚拟机、不修改游戏本体 `stellaris.app`。下面每一步都是真代码实跑：

### 1. 零补丁 macOS `arm64` 原生注入（`native/macos_bridge/`）
- **纯 Python Mach-O SDK 导出器（`tools/dump_macos_sdk.py`）**：直接扫描本机通用二进制的 `arm64` 切片，解析 Itanium RTTI 虚表与 `WriteMembers`（槽位 21），自动生成 `stellaris_macos_sdk.hpp` 与 `sdk_v462_arm64.json`——在 321 个命令类中稳定解析出 **73/73 个原生命令与工厂** 以及 **12 个核实过的 `CDatabase` 全局指针**（建筑、区划、功能区、战略资源、星基、星海决议、遗珍、外交行动、战争目标、联邦法律）。
- **与多线程插件和平共处**：通过 `DYLD_INSERT_LIBRARIES` 加载，**零 `__TEXT` 机器码补丁**，可直接串联 `TrueMultiThreadingStellaris`。
- **多层安全锁**：启动即校验 `LC_UUID`（`7187791D-5227-3B7C-A4D1-E39760ED1DA2`），内存读取走 `mach_vm_read_overwrite`，单人锁拦截联机（`num_players <= 1`），所有变更只通过 `NSOpenGLContext::flushBuffer` + `CFRunLoopTimer` 在主线程且 `in_mid_tick == 0` 时派发。
- **真实引擎拒绝原因 + Dry-Run 预检**：向 `IsValid(&reason)` 传入栈上 `PdxString40`，直接拿回游戏原生的本地化拒绝理由，并支持零副作用的 `dry_run_command` 试算。
- **可建造队列虚表校验**：`queue_buildable` 通过引擎 `OperatorNew` 分配多态 `CBuildable*`，校验虚表槽位 3/4 后再提交 `CAddBuildableToQueueCommand`；尚未静态坐实的活体偏移诚实返回 `supported: false`，绝不冒险崩游戏。

### 2. 官方 Paradox 启动器沙盒挂载（`pdx_launcher.py`）
- 使用官方启动器的 `--pdxlGameDir` 参数指向 `runtime/pdxl_profile/` 下的只读符号链接目录。
- **完整保留你的 Mod、播放集、DLC 与 Paradox 账号登录**；点「开始游戏」时自动挂上注入桥，原版 `stellaris.app` 纹丝不动。

### 3. 22 倍速+ 的 C++17 流式存档解析器（`native/fast_parser/`）
- 《群星》4.6.2 存档动辄 **54 MB**，纯 Python 正则切片要 **130.6 秒**。
- 我们写了一个零依赖 C++17 流式解析器（`libstellaris_fastparse.dylib`），加上字段白名单、惰性 `ClausewitzBlock` 索引和 `kb_v5_` 脚本磁盘缓存，把**读档 + 本地化 + 战争迷雾 + 全量投影**压到了 **`1.86 秒`**（包含星海共同体、联邦、星基、60 支舰队、13 处考古遗址与 13 类 `common/` 百科目录）。

### 4. 严格战争迷雾 & 月结贸易防断护栏
- **反作弊迷雾（`fog_of_war.py`）**：严格屏蔽未探索深空、未建交帝国、AI 星基/舰队/传统/遗珍/领袖/派系、隐藏 `delayed_event` 计时器，以及情报 `< 90` 时的精确战力数值。
- **玩家–LLM–MCP 1:1 同源投影（`projection.py`）**：控制台、内置议会 AI 和外部 MCP Agent 看到的是完全同一份受迷雾保护的真相。
- **贸易协定防断账本（`economy_guard.py`）**：实时核算活跃月结贸易协定与当月未刷新支出（`UnrefreshedSpendLedger`），防止点一下建造或市场卖矿就把贸易协定弄断。
- **注意力循环、风险分级与 SQLite 日志（`attention.py` / `journal.py`）**：自动汇总空闲科研/议程/待答复外交/贸易警报并带一键跳转链接；**高危或未知 Mod 事件即使在全自动模式下也会强制暂停升级人工确认**；SQLite 记录 12 类战役变化差分，并对历史 AI 回复去数值脱敏，杜绝幻觉复读过时数字。

### 5. Orch 式自由拖拽工作台、原生语音与置顶 HUD
- **明亮书房风自由工作台（`ui/`）**：拒绝纯黑廉价风（普鲁士星图蓝仅用于银河星图画布）：
  - **4 套布局预设**：`标准工作台`、**`自由悬浮 (Orch)`**（模块窗口任意拖动、右下角自由缩放、折叠/最大化/关闭，底部模块坞一键唤回）、`星图聚焦`、`作战室`。
  - **可拖拽分割线 + 可折叠议会栏（`Cmd+\`）**、卡片标题 `⋮⋮` 拖拽重排、`⤢` 一键弹出悬浮窗，所有位置自动持久化到 `localStorage`。
  - **Spotlight 命令面板（`Cmd+K`）**：模糊搜索所有模块、布局预设、舰队与游戏时钟控制（`Space` 暂停/继续，`1`–`5` 调速）。
  - **macOS 原生置顶 `NSPanel` HUD（`Cmd+Shift+H`）**：悬浮在无边框群星窗口上方，主窗与悬浮窗共享**端侧连续多段 `SFSpeechRecognizer` 语音识别**（自动累积防截断、50s 自动无感续录、历史语音 `↺` 一键恢复、输入框拖拽调高），谁点麦克风就回填到谁。
- **预注入战略态势简报 & 双模式议会（`briefing.py` / `advisor.py`）**：把约 1.6K token 的帝国全局与空间索引（含**废弃巨构/环世界**、附近未殖民宜居星球方位与跳数、贸易防断与修正后的真实议程百分比）缓存预注入系统提示词——游戏未启动时自动进入 **`复盘讨论模式`**（**0–1 次工具调用**秒答战略讨论，配去重熔断与强制最终总结）；游戏启动后自动切换 **`实时指挥模式`**。
- **分级流式深度思考 & 无框 Markdown 对话（`llm_client.py` / `ui/markdown.js`）**：通过 `POST /api/chat/stream`（SSE）实时流式输出推理过程与工具调用时间线（旋转指示环 + 实时计时，完成后自动折叠、点击展开原文与参数），助手正文采用**无边框 Markdown 排版**（标题、GFM 表格、任务列表、代码块一键复制），用户提问独立圆角框区分，并支持**停止生成**、**智能贴底与回到底部按钮**、**重新生成**与**编辑重发**。
- **修正真实星图方向 + 框选星域**：实测验证 `+X=西 / +Y=南`（默认 `flipX=true, flipY=false`），支持翻转/旋转 90° 与圈选目标星域直接喂给 AI。
- **16 个可勾选社区策略技巧库（`playbooks.py`）**、**中英文双语 100% 键对齐（`i18n.js`）**、以及**沙盒化自我进化台（`self_evolve.py`）**——AI 可查源码、暂停游戏并提交 unified diff 补丁，**必须等你点批准**才会自动备份、跑编译与单测，**失败瞬间自动回滚**。

### 6. 原生多模型绑定 & 通用 MCP v0.3.0
- 零依赖 REST 客户端（`llm_client.py`）：原生预设 **Google Gemini**、**OpenAI GPT**、**DeepSeek**、**通义千问 Qwen**、**OpenRouter**、**本地 Ollama** 与自定义兼容端点；支持一键拉取模型、连通性测试，并完整保留 Gemini 思考模型的 **`thoughtSignature` 与并行工具响应合并**（彻底解决 HTTP 400）。
- **MCP v0.3.0（`mcp_server.py`）**：默认只读 `stdio`，`--control` 开启受护栏控制，打开控制台即自动提供 `POST http://127.0.0.1:8765/mcp`；同时暴露 **Tools**、**Resources**（`stellaris://status` / `schedule` / `active-events` / `attention` / `deltas`）、**Prompts**（`strategic-briefing` / `event-triage` / `war-prep`）与 `[attention]` 自动提醒块。

```text
           慢循环：执政方针、外交博弈、角色扮演、百科与事件分诊
  ┌─────────────────────────────────────────────────────────────────────┐
  │    内置战略议会 / 原生语音 / 外部 MCP v0.3.0 智能体                  │
  │    (Gemini · OpenAI · DeepSeek · Qwen · OpenRouter · Ollama)        │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ 高层指令 & 受控动作
  ┌───────────────────────────────▼─────────────────────────────────────┐
  │    PlanetGovernor + EconomyAndTradeGuard + Attention + SQLite 日志  │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ 玩家合法 C*Command + IsValid() 校验
  ┌───────────────────────────────▼─────────────────────────────────────┐
  │    libstellaris_bridge.dylib (macOS arm64, Unix JSON-RPC, 零补丁)   │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ DYLD_INSERT_LIBRARIES
                          [ Stellaris v4.6.2 ]
```

---

## 三步快速上手

```bash
# 1. 编译原生 macOS arm64 注入桥、C++ 快速解析器与桌面 App
PYTHONPATH=src python3 -m stellaris_council build-bridge
bash native/fast_parser/build_fastparse.sh
make app

# 2. 通过官方 Paradox 启动器挂载注入（完整保留 Mod / DLC / 账号）
PYTHONPATH=src python3 -m stellaris_council open-launcher

# 3. 启动控制台（同时在 http://127.0.0.1:8765/mcp 提供 HTTP MCP）
open "Stellaris Council.app"
# 或者直接在浏览器打开：
PYTHONPATH=src python3 -m stellaris_council ui --open
```

> **环境要求**：Python 3.9+（**零第三方依赖**），原生注入桥与桌面 App 面向 macOS Apple Silicon（`arm64`）；离线模拟、读档与 MCP 可跨平台运行。

### 常用快捷键

| 快捷键 | 功能 |
|---|---|
| `Cmd+K` / `Ctrl+K` | 打开 Spotlight 命令面板 |
| `Cmd+\` / `Ctrl+\` | 收起 / 展开右侧议会栏 |
| `Cmd+Shift+H` | 切换置顶悬浮精简 `NSPanel` HUD（桌面 App） |
| `Space` | 暂停 / 继续游戏 |
| `1` – `5` | 切换游戏速率 `1x` – `5x` |
| 双击中间分割线 | 重置议会栏宽度 |
| 双击悬浮窗标题栏 | 折叠 / 展开该模块窗 |

---

## 当前完成度矩阵（诚实透明）

| 能力模块 | 状态 |
|---|---|
| 4.6.2 大存档极速解析（54 MB）+ 严格战争迷雾 + 13 类 `kb_v5_` 目录 | 已实机验证（端到端 `1.86s`） |
| 73/73 原生命令工厂 + 12 个 DB 全局指针 + `IsValid(&reason)` | 已导出并通过 dummy-host 自检 |
| 政策、法令（严格过滤）、科技（含在研/取消/自动）、议程、传统、飞升、遗珍、局势、决议、市场、星海共同体、外交、舰队、宣称 | 已接入并通过单测 |
| `queue_buildable`（建筑 / 区划 / 功能区 / 星基模块与升级） | 已接入并做虚表校验（`ship`/`blocker` 安全门禁） |
| 活体内存 `CEventWindow` 枚举与 `PostEventOptionSelection` | 安全门禁（`supported: false`），待实机抓偏移后开放 |
| Orch 自由拖拽工作台、`Cmd+K`、置顶 `NSPanel` HUD、端侧语音、双语切换 | 已构建签名（`arm64`）并验证 |
| 自我进化（unified diff、审批门禁、自动单测、失败自动回滚） | 已验证并通过单测 |
| MCP v0.3.0（Tools + Resources + Prompts + `[attention]` 提醒） | 已验证并通过单测 |

---

## 开源生态对比

- [OGAS](https://github.com/V2t-Nostalgia/OGAS) — 治理理念最接近，但 Windows 专属且原生运行时闭源（GPL-3.0，仅思路对标，零代码拷贝）。
- [Yidhar/stellaris-mcp](https://github.com/Yidhar/stellaris-mcp) — 极佳的 Windows 执行层参考（MIT）。
- [WDRSJ/stellaris-ai-player](https://github.com/WDRSJ/stellaris-ai-player) — 覆盖面广的 Windows 命令参考（MIT）。
- [gitmaan/stellaris-companion](https://github.com/gitmaan/stellaris-companion) — 优秀的 macOS 只读伴侣与交互灵感（MIT）。

更多细节见 [docs/ECOSYSTEM.md](docs/ECOSYSTEM.md) 与 [docs/MCP.md](docs/MCP.md)。

---

## 许可证

**MIT + NO CLAUDE.** 详见 [LICENSE](LICENSE)。

本协议并非标准 MIT 许可证，亦非 OSI 认证许可证。MIT 授权附带额外限制：未经事先书面许可，本软件不得被 Claude、Anthropic PBC 或其 AI 产品与服务使用。第三方组件保持各自原有许可。

*本项目与 Paradox Interactive 无关。Stellaris（群星）为 Paradox Interactive AB 注册商标。*
