# 更新日志

## 版本号规则

`v26.12.1` 这样读：**2026 年 12 月 第 1 次更新**。

格式 `v<年后两位>.<月>.<该月第几次更新>`。**只在明确要发版时才递增**，日常修复不自动改版本号。

---

## v26.12.2 — 2026 年 12 月（第 2 次更新）

首次以 v26.12.1 推送（截至 commit `9cbf0ac`）之后的全部更新。

### 平台长期记忆

- `platforms/` 目录，一个 App 一个 Markdown：`_template.md` 定义格式，`人卫.md` 为实测记录**并作为包内自带的参考示例**。
  - 人卫.md 中的 resource-id / bounds / 按钮坐标来自**特定版本 + 1920×1080**，App 升级或换设备可能失效；以 `calibrate` / `inspect` 实测为准，不符即更新，不硬套旧坐标。
- `device.detect_platform()` 按包名识别（`com.pmph.irenwei` → 人卫），只认精确命中；未知返回 `confidence: unknown`，**必须询问用户，禁止按界面文字猜测**。
- 流程（SKILL.md 第 0.3 步）：`high` → 读对应文件并照做；`unknown` → 问用户后建档；边用边记（新题型 / 新控件 / 新坑 / 纠正旧记录）。
- 人卫经验入库：A 型整行 `FrameLayout`（1868×70，中心 x=960）、B 型 `choice_gv` 内 44×44 RadioButton（y=828，x=142/375/608/841/1074）、关键 resource-id、计时器含「天」、分组标题「共」字、像素判据阈值。

### 选项定位修正

- **A1/A3/A4 型题也能走控件树**：此前误判为「自绘、只能 OCR」，实为整行 `FrameLayout`（`clickable=true`，无 resource-id）。错因是只筛 `checkable`/RadioButton 类名，把整行容器全漏掉。`locate_choice_buttons` 改为两级布局：小号 Radio/CheckBox → 整行可点容器。
- **选中态判断优先控件树**：`checkable+checked` → `selected` → 像素。实测人卫 A 型题的 `checked`/`selected` **恒为 false**（选中态纯 canvas 绘制），只能像素；B 型题 `checked` 点完即变，不必截图。
- `row_is_selected` 由固定 `x_end=200` 改为按各选项 `x_hint` 取范围——原实现下 B1 型除 A 外的选项都落在检测范围外，会被误判为未选中。

### 补答与校准

- **补答空白题** `answer.py scan`：逐题翻页检查是否有选项处于选中态，只报告空白题并停在该题，已答的不碰。`--rewind` 可回第 1 题全卷扫。
- **禁止 AI 自行全卷核验**：`--rewind` 要翻上百题、数分钟且会挪走页面。核验交用户手动确认，仅用户明确要求才执行。
- **校准模式** `answer.py calibrate`：报屏幕比例 / 窗口状态 / 画面矩形 / 缩放，并用「OCR 文字中心 vs 控件树 bounds 中心」实测偏差，给出 `ok` 与建议。只报告，不点击、不动窗口。

### 校准启动逻辑（取代「无脑先校准」）

- 新增 **`answer.py probe`**：在 1080P 16:9 全屏下拿**第一题试一次点击**，点完截图复核。
  - `jumped`（App 自动跳下一题）→ 点击生效，不校准；
  - `selected`（选中态可识别）→ 环境可信，不校准；
  - 两者皆否 → **自动转 `calibrate`**。
  - 会真的点一个选项；不跳题的 App 后续正常作答会覆盖，跳题的则第一题定格，需如实告知用户。
- **非 F11 模式直接 `calibrate`**，不做首题探针（布局非标准，先把映射建起来）。

### F11 由强制改为建议

- 不再要求必须 F11。不用全屏可以，但**窗口位置与尺寸必须固定**；推荐 Win10/11 自带分屏（`Win+←/→` 左右、三分屏、四宫格）。
- 非 F11 → 直接校准；最大化仍会被拒（client 比屏幕宽 8px，截图被裁）。

### 记录题库 `answer.py record`

- `--mode pdf`：每题一页「原截图 + 页脚答案」，图片先落 `<名>_pages/`、记录进 `<名>.jsonl`，`--build` 一次性合并 PDF。
- `--mode txt`：题干 + 选项 + 答案文字的可读文本块，直接追加。
- **答案统一存选项文字**，不只存字母（选项顺序一变字母无意义）。
- 中文字体按 `msyh.ttc → simhei.ttf → simsun.ttc` 回退，实测加载到 msyh。

### 记录后的自检与智能导航

- **`answer.py lint`**：审计已记录的题库，按 `kind` 报告缺陷——`missing_question`（题号缺口）、`duplicate`、
  `short_stem`、`few_options`、`watermark`（水印被当选项）、`noisy_prefix`（`3，+中度…` 实为 `B.`，带 `suggest`）、
  `no_answer`、`answer_off_option`。SKILL 要求 AI 逐项修复后才交付。
- **`answer.py ui`**：列出全部可点控件的 `class` / `resource_id` / `text` / `desc` / `bounds` / `center` / `checked`
  以及过滤后的屏幕文字，供 AI 自行推断入口，**不再依赖固定关键词表**。屏幕文字已过 `strip_watermarks`，
  否则水印会像导航目标一样干扰判断。
- **`answer.py tap --x --y`**：按坐标点击并回报新屏幕。用于没有文字的目标（如成绩行 `layoutRoot`）。
- SKILL 新增「进入答案界面：先侦察，再决策」三步法（侦察 → 判断 → 执行确认），最多试 3 个候选，
  试不通就**问用户**；并明确禁止点「进入答题 / 重新答题 / 开始考试」（可能重置答卷）。
- **题型不再取页面标记**：`type` 改名 `detect_hint`（仅推测），新增 `kind` 由**答案字母个数**派生。
  实测铁证：100 题里 5 道多选（答案 ACDE / ABDE）全被 `detect_type` 标成 `single`，
  因为答案页整卷只印一个 `A1型题` 标签。PDF/TXT 标题已改为 `#96 [多选]` 这种形式。

### 代码审查（死代码 / bug）

**真 bug（会导致功能失效）**

- `advance()` 在**不显示题号的平台永远返回失败**：`read_progress()` 为 None 时
  `_progress_moved()` 恒 False，三种翻页机制全部"失败"，即使点成功了。
  实测这类平台很常见（只画上一题/下一题）。已加 `_screen_fp()` 兜底：无题号时用
  去水印后的屏幕文字变化确认翻页，返回值新增 `verified_by: progress|screen`。
- `record` / `inspect` / `score` / `tap` 未过滤水印：`inspect` 的选项会被水印顶掉，
  `record` 会把"人民卫生电子音像出版社"记进题库（之后还得靠 `lint` 手工清）。统一走 `strip_watermarks`。
- `profile` 缺 `colors` 时静默把所有格子判成 `unknown`，看起来像"平台没答题卡"；改为直接报错。

**死代码**

- 删除 `_build_pdf()` 的未使用参数 `args`（2 处调用同步）。
- 删除 `cmd_ui()` 未使用的解包变量 `root_doc`。
- 删除 profile 的 `columns` 字段——设了从头到尾没用过（代码、模板、文档一并去掉）。
- `cmd_record` 的 `jsonl.open('a')  # touch` 泄漏句柄，改 `Path.touch()`；
  两处 `sum(1 for _ in f.open())` 统计行数改为 `read_text().splitlines()`。

**健壮性**

- `_find_card_cells()` 的方块面积阈值 900–9000 px 写死等于只适配 1080p，
  改按画面比例（0.04%–0.6%），4K / 720p 不再静默找不到格子。
- SKILL 补一句：**无题号平台无法判断"选完是否自动跳题"**，advance 可能多翻一页，
  这类平台必须先问用户，是就完全不要调翻页。

**未修（判为不需要）**：`cb` / `fetch` 是回调不是死代码；`_fields_` 是 ctypes 必需；
`cmd_*` 由 `set_defaults(func=...)` 调用，静态计数看不到。

### 答题卡入口不再假设右上角

- 删除 `card` 里硬编码的入口兜底坐标 (1884,82)/(1831,82)。实测反例：同一 App **首页右上角是搜索按钮**、
  答题页右上角才是答题卡——按坐标猜会直接误触。
- `card` 现在只在**给了 profile** 或**给了 `--icon-x/--icon-y`** 时才自己点击；
  否则不点任何坐标，直接给出"先用 ui 找入口"的分步指引。
- `--icon-x/--icon-y` 默认值由 1884/82 改为 `None`；profile 的 `entry_icon` 改为必填，缺了直接报错。
- SKILL 改为固定三步：`ui` 列出控件 → 判断后 `tap` 点开 → `card` 解析（已在答题卡则直接读）。
  profile 模板的 `entry_icon` 用 `[0,0]` 占位并注明"人卫是 1884,82，仅作对照，别照抄"。
- 实测完整链路：ui → tap(1884,82) → card，100 题 / 77 对 / 23 错，无缺号。

### 考试模式 / 平台中立

- **新增考试模式**（场景问询第 1 问，作业模式 = 原流程）：
  - 考试模式**完全禁用 adb `screencap`**，只用宿主侧窗口截图 + 控件树 + 本地 OCR。
    原因：部分考试 App 会检测 screencap 调用并直接踢出考场；宿主截图对 Guest 不可见。
  - 开关：`answer.py --exam <子命令>`（全局参数，**必须在子命令前**）、`live.py --exam`。
  - `device.set_capture_mode('windows')` 使 `screenshot()` 直接走 `grab_windows`，
    **失败即报错、绝不回退 adb**（回退恰恰是会害人的行为）。
  - 前置条件：窗口必须可见不被遮挡、位置尺寸固定；`grab_windows` 有命中测试，被遮挡直接报错。
  - 额外禁令：不点交卷/重新答题等重置按钮、不反复翻页试探、拿不准就问用户。
  - 实测：本机答题卡页面 adb 直截已是黑图（FLAG_SECURE），普通模式自动回退 windows，
    考试模式强制 windows，两者输出一致、OCR 正常。
- **平台中立化**：skill 不再依赖特定 Agent 客户端的独家功能。
  - 连接器安装/授权改为通用描述（"用客户端自带的连接器/插件市场"，不再写死工具名）；
    IMA 走网页授权、无需 API key 的结论保留。
  - 本机 MuMu 路径缓存从 `~/.workbuddy/...` 迁至 `~/.shuikekuaida_mumu_path.txt`，
    旧路径仍兼容读取。
  - `preflight` 的 IMA 探测标注为"仅本地文件旁证"，以**当前会话是否可见 `ima-mcp` 工具**为准。

### 跨平台适配（答题卡 profile / 翻页三机制）

- **答题卡识别明确降级为「人卫示例」**：颜色阈值与入口坐标只对 `com.pmph.irenwei` 成立，
  换平台**不改代码**，改用 `--profile` 传一份 JSON（`entry_icon` / `entry_markers` / `colors` / `tolerance`）。
  新增 `--dump-colors` 输出每格 RGB 与 distinct 颜色，供没有图像经验的模型照着写 profile。
- 实测：同一份 profile（right/wrong/answered/blank 四色）复现内置结果 100 题 / 77 对 / 23 错。
- **回顶修正**：答题卡会停在上次位置，只滑 3 次只拿到 23 格、6 次拿到 75 格；
  改为最多 10 次并回读首格题号确认，实测恢复 100 题无缺号。
- **翻页三机制** `advance()`：按钮 → 滑动手势（左滑下一题/右滑上一题）→ 方向键 `keyevent 22/21`，
  以**题号变化**确认成功，点到按钮没翻页会继续试下一种。新增 `nav --dir next|prev`。
- `now --next` 先读题号：变了说明 App 自动跳转（返回 `method: auto`），不再二次翻页；
  `batch` / `goto` 同样走 `advance()`，无按钮平台无需额外参数。
- **IMA 接入说明纠错**：连接器配置为 `https://ima.qq.com/mcp`（streamable-http），走**网页授权**，
  **根本不存在申请 API key 这一步**。原文让用户去申请 key 是错的，已改为手把手四步：
  问清有无账号/资料 → 装连接器 → 面板点「连接」+ 浏览器登录授权 → `get_knowledge_base_list` 验证，
  并附「找不到 ima / 没弹浏览器 / 要我填 key / 扫码没反应 / 连上但空库」五种卡点对策。

### 自动刷分模式

- 第一遍作答时用 `record` 记下题干/选项/本次答案；`submit` 交卷后 `score` 读取分数。
- **分支 I**：先用 `ui` + `tap` 侦察入口进入答案页，再 `review` 逐页抓 `正确答案：X`（已在答案页则直接开抓）；无入口返回 `supported: false`。
- **分支 II**：无标准答案时按分数锁可疑题 → 重新查证 → `goto 1` 回到首题，只改可疑题。
- 答案解析正则支持 `正确答案/参考答案/标准答案/答案：`，用 `(?<!我的)` 避开「我的答案」；字母串统一清洗（`A、C` → `AC`）。
- **每次重答/二次交卷前都必须再询问用户**。

### 检查更新

- `preflight.py` 新增 `check_update()`，输出 `update` 块：只读版本号（git 源取 `SKILL.md` 的 `version`，SkillHub 取页面 `latestVersion.version`），**三源并行**（正常约 1.8 秒，全离线约 2 秒而非 3 倍），取最高值比较。
- 三个源：SkillHub `skillhub.cn/skills/user_0611a1f0/shuikekuaidaskill`、Gitee、GitHub（**master** 分支）。
- **已是最新或查不到 → 一个字都不提**；有新版才问一句；**绝不自行覆盖文件**，只告知更新方式。`--no-update` 可跳过检查。
- `update` 与 `all_ok` 完全解耦，检查失败不影响答题。

### 截图安全与环境要求

- **只截 MuMu 窗口，绝不截全屏**：`FLAG_SECURE` 使 adb 截图全黑时改用 Windows 截图——先试 `PrintWindow`（MuMu 走 Qt/GPU 必黑，校验后按 hwnd 记忆避免每题重试），再回退「客户区矩形截图」，且**截前用 `WindowFromPoint` 采样证明该矩形确实显示 MuMu**，否则报错。
- **绝不抢焦点**：已移除全部 `SetForegroundWindow` / `ShowWindow` 逻辑。为截图把 MuMu 拽到前台会打断无边框全屏游戏；窗口被遮挡就报错、要求用户手动切前。
- **必须 F11 全屏**：实测最大化会宽出 8px（client 1928×1044 vs 屏幕 1920×1080）致画面被裁；F11 恰好 `1920×1080 @ (0,0)`，与 adb 逐像素差 1.97、>30 像素仅 0.79%，OCR 与控件树中心偏差 ≤1px。
- **画面矩形三步定位** `_surface_box`：中间行带定左右（避开标签栏）→ 顶部跳过横跨近全宽的行（标签栏）→ 区间内定上下。修复了 **F11 沉浸式竖屏 letterbox 不裁黑边**的严重问题（原实现只找标签栏上沿，无标签栏时返回整块，画面被压扁到约 1/3 宽）。竖屏实测画面 `(656,0,1263,1080)` = 607×1080，放大 1.78× 还原，坐标偏差 y ≤3px。
- **多显示器**：按 MuMu 所在显示器（`MonitorFromWindow` + `GetMonitorInfoW`）判断尺寸 / 比例 / 超屏，不按主屏。
- **per-monitor DPI 感知**：导入时 `SetProcessDpiAwareness(2)`。此前进程 unaware，缩放屏 / 副屏下 `ClientToScreen` 与截图像素不在同一坐标空间，点击必偏。
- **竖屏 App 建议**（非强制）：16:9 横屏上跑手机竖屏 App 时，建议装《屏幕方向管理器》（北京快乐点屏科技有限公司）开启「横逆」模式强制横屏，提升清晰度。

### 修复

- **工具栏被当成选项 A**：`(0,42,1920,124)` 也是 `clickable=true` 且全屏宽，被整行判据误收，导致选项整体后移。整行判据加下界 `y0 > 屏高*0.18`。
- **全角字母未剥离**：OCR 常输出 `Ａ腰穿`，改用 `unicodedata.normalize('NFKC')` 归一化。
- **`calibrate` 静默失败**：缺少 `import re` 致 `re.match` 抛 `NameError` 被 `except` 吞掉，控件树解析全空、`samples=0`。已修，并把静默吞异常改为输出 `tree_error`。
- **画面矩形检测在窗口部分出屏时失效**：前几行为纯黑时集合过滤为空即返回原图，改为先跳过前导全黑行。
- **`scan` 到 `--limit` 时语义误导**：`note` 明确写「超出部分未检查」，不再暗示全卷无空白。

### 工程

- 删除死代码 `detect.find_stem`（已被 `find_stem_blocks` 取代）。
- `window_state` 去掉未使用的参数；`calibrate` 的 `fit` 去掉「拿宽度当布尔」的脆弱写法。
- `PrintWindow` 对 MuMu 必黑，按 hwnd 记入 `_PRINTWINDOW_DEAD`，常驻模式百题约省 20 秒。

### 分发安全

- **本机安装路径缓存移出 skill 目录**：改存 `%USERPROFILE%\.workbuddy\shuikekuaida_mumu_path.txt`。原先写在 `SKILL.md` 同级，打包时会被一并分发——既泄露本机路径，别人拿到也是无效缓存。旧位置仍兼容读取（`_LEGACY_CACHE`），不影响已装用户。
- **文档示例脱敏**：`preflight` 示例输出中的真实内网 IP 与本机安装路径，已换成通用占位值（模拟器串口号、标准安装目录）。
- README 新增「分发包自检」：给出 `grep` 命令，打包前扫盘符路径与内网 IP。

---

## v26.12.1 — 2026 年 12 月（第 1 次更新）

首个可用版本（commit `b5f054b` → `9cbf0ac`）。

### 核心能力

- **自动答题**：MuMu 模拟器上识题、点选、翻页，支持单选（A1–A4/B1–B2）、多选（X 型）、判断题。
- **选项定位双通道**：**控件树优先**（读 `RadioButton`/`CheckBox` 的精确 `bounds`，并可读 `checked` 校验）；控件树拿不到时回退 OCR 坐标。`inspect` 输出的 `options_source` 标明走的是 `tree` 还是 `ocr`。
- **点击生效校验**：
  - tree 通道 — 读 `checked`，未选中自动重试；
  - ocr 通道 — 截图做像素判定（选中后圆圈变蓝：未选中蓝色占比 0.00，已选中 0.66），未生效自动重试并报告 `retried` / `still_unselected`。
- **常驻模式** `live.py`：只加载一次 OCR，答案经 `ctl.txt` 收发，约 5–8 秒/题。
- **答案带题号**：`11:A` 形式会校验当前题号，页面已翻页则拒绝点击（`stale answer`），防止错位答题。
- **四级决策链**：用户给定 → 知识库 → 联网搜知识点 → 模型自身知识；另有**快速模式**（不查库不联网）。

### 环境与安装

- `preflight.py` 自检：MuMu 是否安装、官方 CLI 是否存在、**版本 ≥ V4.0.0.3179**、ADB 本地+远程、Python 依赖、IMA 连接器。
- 未装 MuMu 时给出官网与三步引导（安装 → 建实例 → ADB 设「本地+远程」），不代装。
- 选了 IMA 但本机没有时，自动安装连接器与 skill，再引导申请配置 key，并校验库中确有本学科内容，缺失则警告并询问是否转联网。

### 识别修复

- **计时器含中文单位**（`05天23:17:22`）此前漏网并抢占选项 A，导致整体错位一位。改为「含冒号 + 数字核 + 残留仅时间单位」判定。
- **题干/标题剔除**同时覆盖：末尾分值标记（`(1分)`、`（2 分）`、`(共3分)`）与题号开头（`78.`，且不误伤 `1.5倍`）。
- **B1/B2 型题**：「选项文字在上、按钮在下」的布局改用控件树 `choice_gv` 里的 5 个 RadioButton 定位，不再按文字坐标点击（原先会点在上半部空白处）。
- **非答题页**不再输出伪选项（此前会把作业列表条目当成 A–F），改为返回空并提示。
- **OCR 噪声对照表**：形近字（佝偻/黄疸/O形腿/Ⅲ型）、字母混入（`A广柑`）、计时器空格等，见 SKILL.md。

### 约束

- 禁止模型自写 `.py/.ps1/.bat` 绕过自带入口；`preflight` 会扫描并拦截。
- 禁止「先扫描全部题目再统一作答」——答题 App 只翻页不保存答案，扫完交卷是全空；且无纯翻页入口。
- 默认只作答**不交卷**。

### 工程

- 许可：MIT。
- 打包排除 `.git` 元数据（`package_skill.py` 用 `rglob('*')` 无排除能力，需临时移出）。
- `.gitattributes` 统一 LF，避免 Windows 提交 CRLF。
