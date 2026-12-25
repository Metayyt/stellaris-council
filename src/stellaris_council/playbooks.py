"""Toggleable community-sourced Stellaris 4.x gameplay strategy playbooks.

Stores user preferences (enabled playbook IDs, UI language, standing doctrine,
execution mode) in ``~/.config/stellaris-council/council_prefs.json`` and
compiles active rules into concise Chinese or English instructions injected
into the LLM strategist's system prompt.

License note: Strictly ``MIT + NO CLAUDE``.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PREFS_PATH = Path.home() / ".config" / "stellaris-council" / "council_prefs.json"

PLAYBOOK_CATEGORIES: List[Dict[str, str]] = [
    {
        "id": "economy_trade",
        "title_zh": "经济、贸易与防赤字",
        "title_en": "Economy, Trade & Deficit Safety",
    },
    {
        "id": "tech_unity_sprawl",
        "title_zh": "科研、凝聚力与规模节奏",
        "title_en": "Tech, Unity & Empire Size Pacing",
    },
    {
        "id": "colonies_pops",
        "title_zh": "殖民地特化、区划与人口",
        "title_en": "Colony Specialization, Zones & Pops",
    },
    {
        "id": "fleet_warfare",
        "title_zh": "舰队学说、配船与要道防御",
        "title_en": "Fleet Doctrine, Ship Meta & Chokepoints",
    },
    {
        "id": "diplomacy_senate",
        "title_zh": "外交、附庸与银河共同体",
        "title_en": "Diplomacy, Vassals & Galactic Community",
    },
    {
        "id": "council_ascension_crisis",
        "title_zh": "内阁议程、飞升与天灾备战",
        "title_en": "Council Agendas, Ascension & Crisis Prep",
    },
]

DEFAULT_ENABLED_PLAYBOOKS: List[str] = [
    "deficit_spiral_guard",
    "trade_logistics_market",
    "early_pacing_tech_unity",
    "colony_specialization_parboil",
    "stability_crime_amenities",
    "council_agendas_leaders",
]

STRATEGY_PLAYBOOKS: List[Dict[str, Any]] = [
    {
        "id": "deficit_spiral_guard",
        "category": "economy_trade",
        "title_zh": "防赤字雪崩与贸易协定护栏",
        "title_en": "Deficit Spiral & Trade Deal Safety",
        "summary_zh": "优先防止关键资源见底触发破产局势，并保护所有活跃月度外交贸易协定不断约。",
        "summary_en": "Prevent bankruptcies from resource exhaustion and safeguard all active monthly diplomatic trade deals.",
        "prompt_zh": (
            "1. 每次大额支出、切政策或启法令前，必须核查库存与月净值；对任何存在活跃贸易协定月流出的资源，保留至少 3 个月承诺流出量的安全底线，绝不因一次性消费导致月结断约。\n"
            "2. 严防能源、消费品与稀有资源跌至 0 触发赤字局势：当某资源月净为负且库存不足 12 个月缓冲时，优先止血（微调市场月度买入、调配区划/政策或暂停高耗能升级）再谈扩张。\n"
            "3. 避免对食物、矿物等纯中间投入品维持过高无效盈余，将多余劳动力转化为合金、科研或凝聚力。"
        ),
        "prompt_en": (
            "1. Check stockpiles and monthly net flow before any major spend, policy shift, or edict; keep at least a 3-month reserve floor for every resource committed in an active monthly trade deal so monthly ticks never cancel agreements.\n"
            "2. Prevent Energy, Consumer Goods, and Strategic Resources from hitting zero and triggering deficit situations: whenever a negative net flow leaves under 12 months of runway, stabilize first before expanding.\n"
            "3. Avoid bloated monthly surpluses of pure intermediate inputs (Food, excess Minerals beyond build needs); convert surplus labor into Alloys, Research, or Unity."
        ),
    },
    {
        "id": "trade_logistics_market",
        "category": "economy_trade",
        "title_zh": "4.x 贸易物流、市场限额与盈余政策",
        "title_en": "4.x Trade Logistics, Market Limits & Surplus Sales",
        "summary_zh": "将 4.x 贸易资源用于覆盖星球赤字与舰队后勤，严控市场月单量并善用自动出售盈余政策。",
        "summary_en": "Fund 4.x planetary/fleet logistics with Trade, stay below market inflation caps, and leverage auto-sell surplus policy.",
        "prompt_zh": (
            "1. 在 4.x 机制下，高度专业化的合金/科研球会产生本地资源赤字并以贸易支付物流维护费，舰队亦消耗后勤维护；保持贸易正净值，必要时设立专职贸易球或切换贸易政策。\n"
            "2. 市场月度买卖严控在价格不漂移阈值以下（银河市场约：基础资源 ≤42/月、消费品 ≤21/月、合金 ≤10/月；内部市场限额减半），且市场基础手续费达 30%，不可用超限月单硬扛赤字。\n"
            "3. 在资源接近仓库上限前启用自动出售盈余政策（surplus_policy_sell），避免满仓溢出浪费产出。"
        ),
        "prompt_en": (
            "1. In 4.x, specialized Forge/Tech worlds incur local-deficit logistics upkeep paid in Trade (alongside fleet logistics); keep Trade net-positive via Trade worlds or Trade Policy switches.\n"
            "2. Keep automated monthly market trades under price-drift limits (~42/mo basics, ~21/mo CG, ~10/mo Alloys on the Galactic Market; halve these on the Internal Market) and respect the 30% base market fee.\n"
            "3. Enable Auto-Sell Surpluses (`surplus_policy_sell`) before stockpiles cap out so monthly income is never wasted."
        ),
    },
    {
        "id": "strategic_resources_edicts",
        "category": "economy_trade",
        "title_zh": "稀有资源、电弧炉/戴森云与法令基金",
        "title_en": "Strategic Resources, Kilostructures & Edict Fund",
        "summary_zh": "避免无稀有资源支撑盲目升级高级建筑，优先建电弧炉/戴森云并用满免费法令基金。",
        "summary_en": "Gate building upgrades on rare-resource income, prioritize Arc Furnaces/Dyson Swarms, and saturate free Edict Fund.",
        "prompt_zh": (
            "1. 稀有资源（易爆微粒、奇异气体、稀有水晶）断供会立刻惩罚高级建筑与舰船战斗力；升级二级以上科研/冶炼建筑前，确保对应稀有资源月净值为正或有可靠矿脉/合成厂承接。\n"
            "2. 中期优先在多天体星系（15+ 岩石天体）建造电弧炉、在高能恒星建造戴森云，零人口产出矿物、合金与能源且不增加人口规模惩罚。\n"
            "3. 持续用满免费法令基金（Edict Fund）开启高收益法令，避免在非关键冲刺期长期大幅超额消耗凝聚力拖慢传统与飞升。"
        ),
        "prompt_en": (
            "1. Strategic resource shortages (Motes, Gases, Crystals) cripple upgraded buildings and fleet combat modifiers; never mass-upgrade Tier 2+ labs/foundries unless rare-resource income comfortably covers upkeep.\n"
            "2. Prioritize mid-game kilostructures—Arc Furnaces in high-body systems (15+ deposits) and Dyson Swarms on high-output stars—for pop-free output without sprawl penalties.\n"
            "3. Keep free Edict Fund saturated on high-ROI edicts while avoiding heavy Unity drains over the cap outside decisive war/sprint windows."
        ),
    },
    {
        "id": "early_pacing_tech_unity",
        "category": "tech_unity_sprawl",
        "title_zh": "前期发育节奏：太空矿科、水培港与产线平衡",
        "title_en": "Early-Game Tempo: Space Deposits, Hydroponics & Alloy/Tech Balance",
        "summary_zh": "开局靠水培港省农民、优先开发太空矿科并动态平衡合金、科研与凝聚力。",
        "summary_en": "Use Starbase Hydroponics to free farmers, rush space deposits early, and balance Alloys, Research, and Unity.",
        "prompt_zh": (
            "1. 前 20 年矿物与合金是首要瓶颈：尽早在恒星基地加装水培舱替代星球农业区划，把早期人口释放到矿物、合金与科研；安全和平时可切民用经济冲科，遇好战邻国立刻切军事经济备战。\n"
            "2. 早期太空科研与采矿站性价比极高，优先用工程船铺满高产星系矿站与科研站，再逐步扩张星球实验室。\n"
            "3. 避免「全科零凝聚」或「全合金零科研」的极端失衡：以 2230 年稳住核心咽喉与 2–3 个成型殖民地、2250 年前铺好飞升前置为阶段标尺。"
        ),
        "prompt_en": (
            "1. Minerals and Alloys are the primary early bottleneck: add Starbase Hydroponics Bays early to free Farmers into Mining, Alloys, and Research. Toggle Civilian Economy only when safe; pivot immediately to Militarized Economy near hostile borders.\n"
            "2. Early spaceborne mining and research stations deliver outsized ROI; build high-yield space stations before spamming labs that starve Minerals.\n"
            "3. Keep Alloys, Research, and Unity balanced—aim for secured chokepoints and 2–3 maturing colonies by 2230, and Ascension Path prerequisites lined up by ~2250."
        ),
    },
    {
        "id": "empire_size_discipline",
        "category": "tech_unity_sprawl",
        "title_zh": "帝国规模管控与精兵/铺张权衡",
        "title_en": "Empire Size Discipline & Tall/Wide Tradeoffs",
        "summary_zh": "严控 4.x 每颗殖民地 +20 的帝国规模开销，拒绝盲目铺垃圾星系并叠加人口规模减免。",
        "summary_en": "Respect the steep 4.x +20 Empire Size per colony penalty, skip junk systems, and stack pop-sprawl reductions.",
        "prompt_zh": (
            "1. 帝国规模超过 100 后，每 1 点提升 +0.2% 科技/传统成本与 +0.1% 议程成本；4.x 每颗殖民地直接增加 20 点规模，切忌无脑殖民低宜居小球或圈占无价值空星系。\n"
            "2. 扩张原则：新殖民地净科研与凝聚力增幅必须跑赢规模惩罚；低价值外围星域优先释放为附庸而非直接吞并。\n"
            "3. 中后期优先堆叠人口规模减免（和谐/同步 -10%、支配 -10%、领袖特性、行星飞升）维持高速科研迭代。"
        ),
        "prompt_en": (
            "1. Above 100 Empire Size, each point adds +0.2% Tech/Tradition cost and +0.1% Agenda cost; in 4.x every colony adds 20 Empire Size, so skip tiny low-habitability worlds and filler systems.\n"
            "2. Expand only when a colony's Research/Unity output outpaces its sprawl penalty; release low-value frontier sectors as Vassals.\n"
            "3. Stack Empire Size from Pops reductions (Harmony/Synchronicity -10%, Domination -10%, Planetary Ascension, ruler traits) for late-game tech velocity."
        ),
    },
    {
        "id": "colony_specialization_parboil",
        "category": "colonies_pops",
        "title_zh": "星球专业化与防岗位抽干节奏",
        "title_en": "Planetary Specialization & Avoiding Strata-Shift Shocks",
        "summary_zh": "依托星球规划与区划专精做强单职产出，循序建岗以防 4.x 工人瞬间升阶抽干基础资源。",
        "summary_en": "Maximize planetary designations and specializations while pacing job builds to prevent 4.x worker-drain shocks.",
        "prompt_zh": (
            "1. 成长期后坚持星球单一专业化（合金冶炼球、工厂球、科研球、贸易球、矿/电球、堡垒球），匹配正确规划与总督吃满百分比加成。\n"
            "2. 严禁在低人口星球一次性连造大量专家建筑/工业区划：工人会瞬间升阶导致能源/矿物/食物断崖波动；先稳基础岗位与住房，随人口到位逐批开专家岗。\n"
            "3. 检查天然地貌与稀有矿藏后再定球设，首都或大尺寸平庸星球优先转为科研/冶炼中心。"
        ),
        "prompt_en": (
            "1. Specialize mature worlds into dedicated roles (Forge, Factory, Tech, Trade, Mining/Generator, Unity, Fortress) with matching designations and Governors.\n"
            "2. Never bulk-queue specialist buildings ahead of available population: workers promote instantly and cause violent basic-resource deficit swings. Pace builds as pops arrive.\n"
            "3. Inspect natural features and rare deposits first; reserve capitals or large featureless worlds for Research, Alloys, or Unity."
        ),
    },
    {
        "id": "pop_growth_resettlement",
        "category": "colonies_pops",
        "title_zh": "人口增长曲线、宜居度与移民分流",
        "title_en": "Logistic Growth Curve, Habitability & Resettlement",
        "summary_zh": "把星球人口维持在承载力黄金区间，避开低宜居陷阱并用中转港破除迁移瓶颈。",
        "summary_en": "Keep worlds in the logistic growth sweet spot, avoid low-habitability traps, and break auto-resettlement bottlenecks.",
        "prompt_zh": (
            "1. 宜居度 70% 以下有明显惩罚，40% 以下为重度红球；未通过机器人、移民条约或改造解决宜居前严禁盲目殖民红球。\n"
            "2. 将成熟繁殖球维持在承载力 30%–70% 的高速增长段，并通过手动移民为新殖民地注入启动人口。\n"
            "3. 在有人口星系恒星基地建中转枢纽（Transit Hub）并连通超空间中继器，缓解核心球闲置平民堆积。"
        ),
        "prompt_en": (
            "1. Avoid colonizing red worlds (<40% habitability; penalties start below 70%) until Robots, Migration Treaties, or Terraforming solve habitability.\n"
            "2. Keep feeder worlds in the 30%–70% carrying-capacity growth sweet spot and jump-start fresh colonies with starter pops.\n"
            "3. Build Transit Hubs and Hyper Relays to ease auto-resettlement bottlenecks and prevent idle Civilians from clogging core worlds."
        ),
    },
    {
        "id": "stability_crime_amenities",
        "category": "colonies_pops",
        "title_zh": "稳定度、舒适度与犯罪底线管理",
        "title_en": "Stability, Amenities & Crime Floor Guard",
        "summary_zh": "守住 50% 稳定度与 30% 犯罪率红线，把舒适度维持在刚好略正以避免劳动力浪费。",
        "summary_en": "Hold Stability above 50% and Crime below 30%, while keeping Amenities just slightly positive to avoid wasted jobs.",
        "prompt_zh": (
            "1. 稳定度高于 50% 提供全产加成，低于 40% 严重减产，低于 25% 触发叛乱；任何星球稳定度 <50% 时立刻排查舒适度、宜居度与派系不满并优先补全息剧院。\n"
            "2. 舒适度只需小幅正值即可，严禁为超高溢出舒适度浪费过多娱乐员岗位。\n"
            "3. 犯罪率超过 30% 立刻补建警署（Precinct House）将犯罪率压回 0–15% 安全区。"
        ),
        "prompt_en": (
            "1. Intervene immediately on any colony below 50% Stability (check Amenities, habitability, unrest, faction approval) and prioritize Holo-Theatres or Martial Law.\n"
            "2. Keep Amenities modestly positive rather than hugely over-capped to avoid wasting workforce.\n"
            "3. Build Precinct Houses promptly whenever Crime exceeds 30% to push it back below 15%."
        ),
    },
    {
        "id": "chokepoint_starbase_defense",
        "category": "fleet_warfare",
        "title_zh": "咽喉要道堡垒与恒星基地上限纪律",
        "title_en": "Chokepoint Bastions & Starbase Cap Discipline",
        "summary_zh": "第一时间锁死星图咽喉建防线，严守恒星基地上限，善用被动舰队配合堡垒伏击。",
        "summary_en": "Lock down hyperlane chokepoints early, obey the starbase cap strictly, and ambush enemies with passive defense fleets.",
        "prompt_zh": (
            "1. 优先抢占仅 1–2 条对外航线的边界咽喉星系并建防御堡垒；前中期优先挂舰载机甲板配合通讯干扰器与超空间抑制器。\n"
            "2. 严守恒星基地上限（每超 1 座维护费 +25%），非咽喉基地优先改建锚地 + 海军后勤局扩军容。\n"
            "3. 防守战让主力舰队停在堡垒后方伏击，而非星系入口硬撞。"
        ),
        "prompt_en": (
            "1. Claim 1–2 lane border chokepoints early and fortify them into Bastions with Hangar Bays, Communications Jammers, and FTL Inhibitors.\n"
            "2. Strictly respect Starbase Capacity (+25% empire-wide upkeep per starbase over cap); convert non-chokepoint bases to Anchorages + Naval Logistics Offices.\n"
            "3. Stage defending fleets behind Bastions on Passive stance to counter-engage after the enemy locks onto the starbase."
        ),
    },
    {
        "id": "fleet_comp_counter_meta",
        "category": "fleet_warfare",
        "title_zh": "主流配船思路、穿透/硬化反制与战争学说",
        "title_en": "Ship Meta, Bypass vs. Hardening & War Doctrine",
        "summary_zh": "常规战采用穿透与远程风筝编队，面对高硬化堕落帝国或天灾时果断切换针对性配装。",
        "summary_en": "Use bypass and long-range kiting against standard AI, and pivot to counter-builds against high-Hardening FEs and Crises.",
        "prompt_zh": (
            "1. 常规对 AI 优先高效率穿透/风筝编队（前期导弹/裂解护卫，中期鱼雷/航母巡洋，后期电弧+航母+导弹战列），同舰队勿混近战与远程作战电脑。\n"
            "2. 面对高硬化堕落/觉醒帝国时切换动能火炮 + 等离子或中子发射器正面击穿。\n"
            "3. 完成至高传统后及时切换战争学说（弱势/拉锯选「打了就跑」，本土防守选「纵深防御」，压倒优势选「快速部署」）。"
        ),
        "prompt_en": (
            "1. Against standard AI, favor low-attrition bypass/kiting loadouts (Missile/Disruptor Corvettes → Missile/Hangar Cruisers → Arc Emitter/Carrier Battleships) without mixing combat computer ranges.\n"
            "2. Against high-Hardening Fallen/Awakened Empires, pivot to Kinetic Artillery + Plasma/Neutron Launchers.\n"
            "3. Tune War Doctrine after Supremacy (Hit and Run for attrition control, Defense in Depth for holds, Rapid Deployment for offense)."
        ),
    },
    {
        "id": "naval_cap_war_timing",
        "category": "fleet_warfare",
        "title_zh": "海军容量效能与战机把握",
        "title_en": "Naval Capacity Efficiency & War Timing",
        "summary_zh": "保持威慑舰队压制邻国宣战意愿，靠锚地与堡垒球扩军容，只在绝对准备就绪时开战。",
        "summary_en": "Maintain deterrent fleet strength, scale Naval Capacity via Anchorages and Fortress worlds, and strike only on clear power spikes.",
        "prompt_zh": (
            "1. 哪怕走种田路线也别让好战邻国长期处于压倒性相对军力；平时舰队停靠船员宿舍基地降 25% 维护费。\n"
            "2. 扩军前先通过锚地与堡垒球拉高海军容量，避免超额维护费拖垮财政，并确保主力舰队指派指挥官。\n"
            "3. 宣战前确认宣称/附庸借口已就绪、合金月产够持续补兵、且敌方处于孤立或多线窗口。"
        ),
        "prompt_en": (
            "1. Even in peaceful runs, avoid falling to Overwhelming disadvantage against hostile neighbors; dock idle fleets at Crew Quarters (-25% upkeep).\n"
            "2. Scale Naval Capacity via Anchorages and Fortress worlds before mass-building ships, and assign Commanders to battlefleets.\n"
            "3. Attack only with claims/CB ready, strong Alloy replenishment, and the target isolated or distracted."
        ),
    },
    {
        "id": "vassal_tribute_diplomacy",
        "category": "diplomacy_senate",
        "title_zh": "附庸反哺经济与特使外交杠杆",
        "title_en": "Vassal Tribute Economy & Diplomatic Leverage",
        "summary_zh": "以附庸上贡替代直接扩地免吃帝国规模，巧用特使稳住边疆与忠心并建立特化附庸体系。",
        "summary_en": "Extract basic resources and science from Vassals without Empire Size bloat while managing loyalty and border diplomacy.",
        "prompt_zh": (
            "1. 附庸化往往优于直接吞并：建立勘探国/学术国/壁垒国反哺核心区，不增加你的殖民地与人口规模。\n"
            "2. 平衡上贡率与附庸忠诚度，限制投票权换取银河共同体票仓，防范多附庸忠诚减值。\n"
            "3. 前期用特使改善关系签互不侵犯条约争取发育窗口，并同步维护反间谍与情报网。"
        ),
        "prompt_en": (
            "1. Subjugation beats annexation for scaling: specialize Vassals (Prospectorium, Scholarium, Bulwark) to funnel tribute without inflating Empire Size.\n"
            "2. Balance tribute rates against Loyalty, restrict vassal voting for Senate weight, and watch multi-vassal loyalty penalties.\n"
            "3. Deploy Envoys early to pacify strong neighbors while maintaining counter-intelligence and spy networks."
        ),
    },
    {
        "id": "galactic_community_custodian",
        "category": "diplomacy_senate",
        "title_zh": "银河共同体、常任理事与监护人路线",
        "title_en": "Galactic Community, Council & Custodian Meta",
        "summary_zh": "靠舰队权重主导银河议会，争取常任理事与永久监护人而非贸然称帝解散联邦。",
        "summary_en": "Leverage fleet-driven Diplomatic Weight to control the Galactic Council and favor Permanent Custodian over Galactic Imperium.",
        "prompt_zh": (
            "1. 舰队实力对外交权重拉动最大，结合姿态与有利议案抢占常任理事席位。\n"
            "2. 及时否决或反对会让你违规受制裁的议案，推动削减理事席位以掌握否决权。\n"
            "3. 通常优先选择「永久银河监护人」而非「称帝」：监护人可同时拥有 GDF 与 5 级联邦加成。"
        ),
        "prompt_en": (
            "1. Scale Diplomatic Weight through Fleet Power and stances to secure a Galactic Council seat.\n"
            "2. Oppose or veto resolutions that put your empire in breach of galactic law, and shrink Council size to lock down vetoes.\n"
            "3. Favor Permanent Galactic Custodian over proclaiming the Galactic Imperium to keep both the GDF and Level 5 Federation perks."
        ),
    },
    {
        "id": "council_agendas_leaders",
        "category": "council_ascension_crisis",
        "title_zh": "内阁议程节奏、合法性与领袖上限纪律",
        "title_en": "Council Agenda Cadence, Legitimacy & Leader Cap",
        "summary_zh": "保持内阁议程永不断档并维护高合法性，严控领袖上限以免经验指数衰减。",
        "summary_en": "Keep Council Agendas running non-stop with high Legitimacy and obey Leader Caps to avoid compounding XP penalties.",
        "prompt_zh": (
            "1. 内阁议程绝不能空转：完成或准备就绪时无缝启动下一项（单议程冷却 30 年），尽早开出「扩充内阁（Expand the Council）」拿到额外席位。\n"
            "2. 维持高内阁合法性（+25% 议程速度），优先委任具备全帝国增益特性与高支持派系伦理的领袖入阁。\n"
            "3. 严守各系领袖上限：超编会让经验获取按 0.85 次方衰减且凝聚力维护暴涨，宁精勿滥。"
        ),
        "prompt_en": (
            "1. Never leave the Council Agenda slot idle (30-year cooldown per agenda); launch Expand the Council early for extra councilor trait slots.\n"
            "2. Protect Council Legitimacy (+25% agenda speed) by seating leaders with empire-wide traits aligned with high-approval factions.\n"
            "3. Respect Leader Capacity caps—going over cap compounds an 0.85x XP penalty and spikes Unity upkeep."
        ),
    },
    {
        "id": "traditions_ascension_synergy",
        "category": "council_ascension_crisis",
        "title_zh": "传统解锁顺序与 4.x 飞升路线协同",
        "title_en": "Tradition Order & 4.x Ascension Path Synergy",
        "summary_zh": "先完结单棵传统拿满终结奖励，尽早围绕选定 4.x 飞升路线构建政体与星域规划。",
        "summary_en": "Finish one Tradition tree at a time for finisher bonuses and build your empire layout around your chosen 4.x Ascension Path.",
        "prompt_zh": (
            "1. 除极少数高回报开篇（如探索、商业）外，坚持「点满一棵再开下一棵」以尽早解锁终结奖励与飞升槽。\n"
            "2. 前 2–3 棵传统按局势选择探索、扩张、繁荣、治国或至高，并为飞升路线预留第 2/3 个飞升槽。\n"
            "3. 帝国规模必须与 4.x 飞升协同：虚拟飞升走极少数高密度精兵球；机械铺张选模块化/纳米；生物利用克隆/突变/纯粹；灵能走凝科双修。"
        ),
        "prompt_en": (
            "1. Finish one Tradition tree before opening the next (aside from rare openers like Discovery/Mercantile) to secure finisher bonuses and Perk slots early.\n"
            "2. Plan your first 2–3 trees purposefully (Discovery, Expansion, Prosperity, Statecraft, Supremacy) and reserve Perk slot 2 or 3 for your Ascension Path.\n"
            "3. Match empire shape to your 4.x Ascension Path: Virtuality demands few dense worlds; wide Machines pick Modularity/Nanotech; Bio leverages Cloning/Mutation/Purity; Psionics pair Shroud bonuses with high Unity/Tech."
        ),
    },
    {
        "id": "endgame_crisis_counterplay",
        "category": "council_ascension_crisis",
        "title_zh": "终局天灾与堕落帝国备战与反制配装",
        "title_en": "Endgame Crisis & Fallen Empire Prep & Counter-Refitting",
        "summary_zh": "提前百年扩建超空间交通网与巨型船坞，并依据具体天灾类型彻底重构全舰队攻防配置。",
        "summary_en": "Pre-build Gateways, Hyper Relays, and Mega Shipyards ahead of endgame, then hard-counter each Crisis's exact defense profile.",
        "prompt_zh": (
            "1. 距终局前 50–70 年启动备战：打通星门与超空间中继网，建巨型船坞与战略协调中心，囤积合金与稀有资源。\n"
            "2. 识别天灾后立刻针对性改装全军：原虫（纯甲+防空+等离子，禁带盾）；高维恶魔（纯盾+硬化+穿透/动能）；肃正协议（纯甲+电弧/裂解穿透）。\n"
            "3. 高倍天灾优先点「银河卫士」，优先斩首传送门/感染星/机械核心而非无限缠斗先锋舰队。"
        ),
        "prompt_en": (
            "1. Begin hardening 50–70 years before endgame: complete Gateways, Hyper Relays, Mega Shipyard, and Strategic Coordination Center, and stockpile Alloys plus Strategic Resources.\n"
            "2. Refit battlefleets to hard-counter the active Crisis: Scourge (pure Armor + Flak/PD + Plasma, zero shields); Unbidden (pure Shields + Hardening + Bypass/Kinetic); Contingency (pure Armor + Arc Emitters/Disruptors).\n"
            "3. Take Defender of the Galaxy for high crisis strength and snipe portals/anchors/hubs directly."
        ),
    },
]

_PLAYBOOK_BY_ID: Dict[str, Dict[str, Any]] = {p["id"]: p for p in STRATEGY_PLAYBOOKS}


def list_playbooks(enabled_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    enabled_set = set(enabled_ids if enabled_ids is not None else DEFAULT_ENABLED_PLAYBOOKS)
    return {
        "categories": list(PLAYBOOK_CATEGORIES),
        "playbooks": [
            {
                **p,
                "enabled": p["id"] in enabled_set,
                "default_enabled": p["id"] in DEFAULT_ENABLED_PLAYBOOKS,
            }
            for p in STRATEGY_PLAYBOOKS
        ],
        "enabled_ids": [p["id"] for p in STRATEGY_PLAYBOOKS if p["id"] in enabled_set],
    }


def compile_playbook_prompt(enabled_ids: Sequence[str], lang: str = "zh-CN") -> str:
    """Render enabled playbook modules into a concise system-prompt block."""
    is_en = str(lang).lower().startswith("en")
    lines: List[str] = []
    seen = set()
    for pid in enabled_ids:
        if pid in seen:
            continue
        seen.add(pid)
        item = _PLAYBOOK_BY_ID.get(pid)
        if not item:
            continue
        title = item["title_en"] if is_en else item["title_zh"]
        body = item["prompt_en"] if is_en else item["prompt_zh"]
        lines.append(f"### {title}\n{body}")
    if not lines:
        return ""
    header = (
        "Active Strategy Playbooks (selected by user):"
        if is_en
        else "已启用玩家策略技巧库（用户勾选注入）："
    )
    return header + "\n\n" + "\n\n".join(lines)


def load_council_prefs() -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "ui_language": "zh-CN",
        "enabled_playbooks": list(DEFAULT_ENABLED_PLAYBOOKS),
        "doctrine_text": "",
        "execution_mode": "semi_auto",
    }
    if not PREFS_PATH.is_file():
        return defaults
    try:
        data = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if data.get("ui_language") in ("zh-CN", "en-US"):
                defaults["ui_language"] = data["ui_language"]
            if isinstance(data.get("enabled_playbooks"), list):
                valid = [str(x) for x in data["enabled_playbooks"] if str(x) in _PLAYBOOK_BY_ID]
                defaults["enabled_playbooks"] = valid
            if isinstance(data.get("doctrine_text"), str):
                defaults["doctrine_text"] = data["doctrine_text"]
            if data.get("execution_mode") in ("advise", "semi_auto", "full_auto"):
                defaults["execution_mode"] = data["execution_mode"]
    except Exception:
        pass
    return defaults


def save_council_prefs(prefs: Dict[str, Any]) -> None:
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PREFS_PATH.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(prefs, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PREFS_PATH)
    try:
        os.chmod(PREFS_PATH, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
