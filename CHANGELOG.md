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
