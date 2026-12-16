"""device.py — MuMu emulator device layer.

Handles: locating mumu-cli, discovering the ADB serial, connecting
uiautomator2, screenshot, tap. Hardware-independent from any quiz app.
"""
import json
import re
import subprocess
import sys
import io
from pathlib import Path

if sys.platform == 'win32':
    # DPI awareness must be declared before any metrics/window call: an
    # unaware process gets virtualised coordinates, so on a scaled or
    # secondary monitor ClientToScreen and the screenshot disagree and every
    # tap drifts. Per-monitor v2, falling back to system-aware.
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)

import uiautomator2 as u2


# Kept in the user profile, NOT inside the skill directory: a local install path
# must never end up in a published package, and re-installing the skill should
# not lose it. Platform-neutral on purpose — this skill runs under any agent
# client, not just one vendor's.
CACHE_FILE = Path.home() / '.shuikekuaida_mumu_path.txt'
_LEGACY_CACHE = (
    Path(__file__).resolve().parent.parent / 'mumu_install_path.txt',
    Path.home() / '.workbuddy' / 'shuikekuaida_mumu_path.txt',
)


def find_mumu_root() -> str:
    """Locate MuMu install root. Returns path containing nx_main\\mumu-cli.exe."""
    candidates = []
    for cache in (CACHE_FILE,) + _LEGACY_CACHE:
        if cache.exists():
            try:
                v = cache.read_text(encoding='utf-8').strip()
            except Exception:
                v = ''
            if v:
                candidates.append(v)
            break
    # registry via winreg (no reg.exe dependency)
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer')
        val, _ = winreg.QueryValueEx(key, 'UninstallString')
        m = re.search(r'(.+?)\\uninstall\.exe', str(val), re.I)
        if m:
            candidates.append(m.group(1).strip())
    except Exception:
        pass
    # Standard install locations only. Per-machine custom paths belong in the
    # user-profile cache file, not in shipped code — a hard-coded drive path is
    # both useless to others and a fingerprint of the author's machine.
    candidates += [
        r'C:\Program Files\Netease\MuMu Player 12',
        r'D:\Program Files\Netease\MuMu Player 12',
        r'E:\Program Files\Netease\MuMu Player 12',
    ]
    for root in candidates:
        if not root:
            continue
        for rel in (r'nx_main\mumu-cli.exe', r'nx_main\MuMuManager.exe',
                    r'shell\MuMuManager.exe'):
            if (Path(root) / rel).exists():
                return root
    raise RuntimeError(
        'MuMu not found. Write the install root (one line) to '
        + str(CACHE_FILE))


MYMUU_MIN_VERSION = (4, 0, 0, 3179)  # official floor for the CLI, see SKILL.md


def cli_binary(root: str) -> str:
    """Path to the emulator CLI. Newer MuMu ships mumu-cli.exe in nx_main;
    older 12.x ships MuMuManager.exe (functionally identical)."""
    for rel in (r'nx_main\mumu-cli.exe', r'nx_main\MuMuManager.exe',
                r'shell\MuMuManager.exe'):
        p = Path(root) / rel
        if p.exists():
            return str(p)
    raise RuntimeError('No MuMu CLI found (mumu-cli.exe / MuMuManager.exe). '
                       'Upgrade to MuMu Player 12 V4.0.0.3179 or newer.')


def mumu_version(root: str):
    """Return the emulator version string, or None if it cannot be read.

    Tries `version` subcommand first, then the uninstall registry entry; the
    CLI subcommand does not exist on older builds, hence the fallback.
    """
    try:
        out = subprocess.run([cli_binary(root), 'version'], capture_output=True,
                             text=True, timeout=10, encoding='utf-8',
                             errors='replace').stdout
        m = re.search(r'"version"\s*:\s*"([\d.]+)"', out)
        if m:
            return m.group(1)
    except Exception:
        pass
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer')
        return str(winreg.QueryValueEx(key, 'DisplayVersion')[0])
    except Exception:
        return None


def version_tuple(v: str):
    """'6.8.8.0' -> (6, 8, 8, 0); None when unparseable."""
    if not v:
        return None
    parts = re.findall(r'\d+', v)
    if not parts:
        return None
    nums = [int(x) for x in parts[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)


def cli(root: str, *args, timeout: int = 30) -> str:
    exe = cli_binary(root)
    return subprocess.run([exe, *args], capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout).stdout


def discover_serial(root: str, vmindex: int = 0) -> str:
    """Find a working ADB serial.

    Strategy:
      1. info JSON adb_port -> try 127.0.0.1:<port> (works when host forwards).
      2. brute connect common ports.
      3. read emulator LAN IP via `sh ip addr show wlan0` -> <ip>:5555
         (MuMu bridged networking: adbd listens on 5555 inside guest).
    Verifies each candidate with a real adb devices check before returning.
    """
    adb = str(Path(root) / 'nx_main' / 'adb.exe')
    ports = []
    try:
        info = json.loads(cli(root, 'info', '-v', str(vmindex)))
        node = info.get(str(vmindex), info)
        p = node.get('adb_port')
        if p:
            ports.append(int(p))
    except Exception:
        pass
    ports += [16384, 5555, 16385, 16386]

    def try_connect(serial: str) -> bool:
        try:
            subprocess.run([adb, 'connect', serial], capture_output=True, text=True, timeout=8)
            out = subprocess.run([adb, 'devices'], capture_output=True, text=True, timeout=8).stdout
            return re.search(rf'^{re.escape(serial)}\s+device$', out, re.M) is not None
        except Exception:
            return False

    for p in ports:
        s = f'127.0.0.1:{p}'
        if try_connect(s):
            return s

    # Bridged LAN IP fallback
    try:
        out = cli(root, 'sh', '-v', str(vmindex), '-c', 'ip addr show wlan0')
        m = re.search(r'inet\s+(\d+\.\d+\.\d+\.\d+)/', out)
        if m:
            s = f'{m.group(1)}:5555'
            if try_connect(s):
                return s
    except Exception:
        pass
    raise RuntimeError('No working ADB serial found. Enable ADB debugging in MuMu settings.')


def connect(serial: str) -> u2.Device:
    d = u2.connect(serial)
    _ = d.info  # force handshake
    return d


def _device_size(d: u2.Device):
    info = d.info or {}
    w = info.get('displayWidth') or 1920
    h = info.get('displayHeight') or 1080
    return int(w), int(h)


def _is_blank(img) -> bool:
    """True when the capture is essentially black/uniform (FLAG_SECURE blocks adb)."""
    import numpy as np
    a = np.asarray(img.convert('RGB'))
    return a.std() < 5 or a.mean() < 12


def _find_mumu_hwnd():
    """Return the visible MuMu render window (largest client area), or None."""
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    best, best_area = None, 0

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        nonlocal best, best_area
        if not u32.IsWindowVisible(hwnd):
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(hwnd, buf, n + 1)
        if 'MuMu' not in buf.value:
            return True
        r = wintypes.RECT()
        u32.GetClientRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best_area:
            best, best_area = hwnd, area
        return True

    u32.EnumWindows(cb, 0)
    return best


def _looks_like_ui(img) -> bool:
    """Reject captures that are uniform or too dark to be a real screen.

    `PrintWindow` returns black for GPU-rendered windows (MuMu/Vulkan), and a
    black frame would silently poison OCR, so validity is checked before use.
    """
    import numpy as np
    a = np.asarray(img.convert('RGB')).astype(int)
    if a.size == 0 or a.std() < 5:
        return False
    lum = a.mean(axis=2)
    return float((lum > 120).mean()) > 0.08


def _client_visible_on_screen(u32, hwnd, w, h, need=1.0) -> bool:
    """Whether the emulator's client area is fully shown, nothing covering it.

    Samples points inside the client rect and asks which window is on top there.
    Any point owned by another window means the rect is (partly) covered, so a
    screen grab would mix that window's pixels into the frame. Points outside the
    emulator's own monitor are skipped rather than counted as misses.
    """
    import ctypes
    from ctypes import wintypes
    GA_ROOT = 2
    root = u32.GetAncestor(hwnd, GA_ROOT)
    mon = monitor_of(hwnd)
    ml, mt = mon.get('left', 0), mon.get('top', 0)
    mw, mh = mon.get('w') or 1920, mon.get('h') or 1080
    base = wintypes.POINT(0, 0)
    u32.ClientToScreen(hwnd, ctypes.byref(base))
    hits = total = 0
    for fx in (0.05, 0.25, 0.5, 0.75, 0.95):
        for fy in (0.05, 0.25, 0.5, 0.75, 0.95):
            px, py = int(base.x + w * fx), int(base.y + h * fy)
            if not (ml <= px < ml + mw and mt <= py < mt + mh):
                continue
            top = u32.WindowFromPoint(wintypes.POINT(px, py))
            total += 1
            if top and u32.GetAncestor(top, GA_ROOT) == root:
                hits += 1
    return total > 0 and (hits / total) >= need


def _fullscreen_app_active() -> bool:
    """True when a fullscreen app (typically a game) owns the screen.

    Uses the shell's notification state: QUNS_BUSY (2) or
    QUNS_RUNNING_D3D_FULL_SCREEN (3) mean something is running exclusively
    fullscreen. In that case we must NOT steal focus — doing so would yank the
    user out of the game.
    """
    import ctypes
    state = ctypes.c_int(0)
    try:
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    except Exception:
        return False
    return hr == 0 and state.value in (2, 3)


# HWNDs whose window cannot be captured by PrintWindow (MuMu paints via Qt/GPU
# and returns black). Remembered per process so the long-running live.py does
# not pay a wasted capture attempt on every question.
_PRINTWINDOW_DEAD = set()


def grab_windows(d: u2.Device):
    """Capture only the emulator window (never the whole screen).

    Quiz apps that set FLAG_SECURE make `adb screencap` return black, so we fall
    back to Windows. Invariants, in order of importance:

    1. **Only the instance's pixels.** The grab is always clipped to MuMu's
       client rect, so a game or any other window can never end up in the frame
       by accident.
    2. **Prove the rect really is MuMu.** Before reading pixels we hit-test the
       rect; if something else owns it, grabbing would capture *that*.
    3. **Don't interrupt an exclusive-fullscreen game.** When a fullscreen app
       is detected we raise instead of stealing focus. Otherwise the emulator is
       briefly brought to front, captured, and the previous window restored —
       a fraction of a second, and only when it was covered.

    The window must not be minimised. A **maximised** window is the most
    reliable; F11 fullscreen also works but is not required.
    """
    import ctypes
    from ctypes import wintypes
    import numpy as np
    from PIL import ImageGrab

    hwnd = _find_mumu_hwnd()
    if not hwnd:
        raise RuntimeError('MuMu window not found for Windows capture.')
    u32 = ctypes.windll.user32
    if u32.IsIconic(hwnd):
        raise RuntimeError(
            'MuMu 窗口已最小化，无法截图。请恢复窗口——建议 F11 全屏（1:1 最准），'
            '或用 Win+←/→ 分屏并把窗口固定在不变的位置。')

    wr = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(wr))
    rc = wintypes.RECT()
    u32.GetClientRect(hwnd, ctypes.byref(rc))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 0 or h <= 0:
        raise RuntimeError('MuMu 窗口尺寸为 0，无法截图（窗口可能已最小化）。')

    base = wintypes.POINT(0, 0)
    u32.ClientToScreen(hwnd, ctypes.byref(base))

    # A window larger than its monitor cannot be captured in full — the grab gets
    # clipped and every coordinate drifts. Measured on the emulator's own display
    # (multi-monitor safe); a plain F11 that fills that display exactly is fine.
    mon = monitor_of(hwnd)
    ml, mt = mon.get('left', 0), mon.get('top', 0)
    mw = mon.get('w') or u32.GetSystemMetrics(0)
    mh = mon.get('h') or u32.GetSystemMetrics(1)
    if (base.x < ml - 3 or base.y < mt - 3
            or base.x + w > ml + mw + 3 or base.y + h > mt + mh + 3):
        raise RuntimeError(
            'MuMu 的窗口超出了所在屏幕范围（{0}x{1} 窗口 @ ({2},{3})，该屏 {4}x{5}）。'
            '截图会被屏幕边界裁掉、坐标也会偏，因此已停止。\n'
            '请按 F11 全屏，或用 Win+←/→ 分屏把窗口固定在该屏之内——'
            'F11 的 client 恰好等于屏幕，最大化反而会宽出几像素。'.format(
                w, h, base.x, base.y, mw, mh))

    # 1) PrintWindow — free of overlap, but MuMu paints via Qt/GPU and usually
    #    returns black, so the frame is validated before being trusted.
    shot = None
    if hwnd not in _PRINTWINDOW_DEAD:
        try:
            cand = ImageGrab.grab(window=hwnd).convert('RGB')
            if _looks_like_ui(cand):
                win_w = max(wr.right - wr.left, 1)
                win_h = max(wr.bottom - wr.top, 1)
                sx, sy = cand.width / win_w, cand.height / win_h
                try:
                    shot = cand.crop((int((base.x - wr.left) * sx),
                                      int((base.y - wr.top) * sy),
                                      int((base.x - wr.left + w) * sx),
                                      int((base.y - wr.top + h) * sy)))
                except Exception:
                    shot = cand
            else:
                _PRINTWINDOW_DEAD.add(hwnd)
        except Exception:
            _PRINTWINDOW_DEAD.add(hwnd)

    # 2) Screen grab of the client rect — only with proof that the whole rect
    #    shows the emulator. FOCUS IS NEVER STOLEN: bringing MuMu to the front
    #    would interrupt whatever the user is doing (notably a borderless
    #    fullscreen game), which defeats the purpose of this tool. If the window
    #    is covered we stop and say so instead.
    if shot is None:
        if not _client_visible_on_screen(u32, hwnd, w, h):
            if _fullscreen_app_active():
                raise RuntimeError(
                    '检测到全屏应用正在运行，且 MuMu 的画面没有完整显示，无法在不打扰它的'
                    '前提下截图。请改用窗口模式运行游戏，或让 MuMu 窗口完整露出来。'
                    '本工具绝不会把 MuMu 抢到前台。')
            raise RuntimeError(
                'MuMu 的画面没有完整显示在屏幕上（被其他窗口挡住或移出屏幕）。'
                '为保证只截取模拟器内容、不截到别处的画面，已停止截图。\n'
                '请让 MuMu 窗口完整露出来：不要最小化；推荐「最大化窗口」，'
                '并与聊天窗口并排摆放、避免重叠。'
                '本工具不会把 MuMu 抢到前台，以免打断你的游戏。')
        shot = ImageGrab.grab(bbox=(base.x, base.y, base.x + w, base.y + h),
                              all_screens=True).convert('RGB')

    dev_w, dev_h = _device_size(d)
    left, top, right, bottom = _surface_box(np.asarray(shot))
    return shot.crop((left, top, right, bottom)).resize((dev_w, dev_h))


def _surface_box(a):
    """Locate the Android surface inside a window capture.

    MuMu's client area is the Android surface, optionally preceded by its own tab
    bar and surrounded by letterbox bars. Three steps, each avoiding a failure
    mode seen in practice:

    1. **Left/right** from the middle band — the tab bar, if present, is at the
       top and would widen the range if measured on row 0.
    2. **Top** by skipping rows that span nearly the full width: those are the
       tab bar. With a fullscreen (immersive) window there is no tab bar and the
       first row is already the surface, so top stays 0.
    3. **Bottom** inside the detected column range.

    Measuring only the tab-bar edge (an earlier version) returned the whole
    client for immersive fullscreen — leaving hundreds of pixels of letterbox in
    the frame and squashing every coordinate.
    """
    import numpy as np
    rows, cols = a.shape[0], a.shape[1]
    if a.ndim != 3 or rows < 20:
        return 0, 0, cols, rows
    lum = a[:, :, :3].astype(int).mean(axis=2)
    mask = lum > 12

    # 1) left / right from the middle band
    band = mask[max(rows // 2 - 60, 0): min(rows // 2 + 60, rows)]
    present = band.any(axis=0)
    idx = np.where(present)[0]
    if not len(idx):
        return 0, 0, cols, rows
    left, right = int(idx[0]), int(idx[-1]) + 1

    # 2) top: first row that is not a full-width bar
    full = cols * 0.97
    top = 0
    for y in range(min(140, rows)):
        ridx = np.where(mask[y])[0]
        if not len(ridx):
            continue
        if (ridx[-1] - ridx[0] + 1) < full:
            top = y
            break

    # 3) bottom within the column range
    colband = mask[:, left:right]
    rp = np.where(colband.any(axis=1))[0]
    bottom = int(rp[-1]) + 1 if len(rp) else rows

    if right <= left or bottom <= top:
        return 0, 0, cols, rows
    return left, top, right, bottom


NAV_WORDS = ('上一题', '下一题', '交卷', '返回', '提交', '确认', '取消', '保存', '退出')


# --- 控件树快照（一次画面只 dump 一次） --------------------------------
# 人卫实测（2026-12-16）：同一 u2 连接内，第 1 次 dump_hierarchy 完整、第 2 次残缺。
# 而 `now` 的流程是 read_progress → locate_choice_buttons：前者把第 1 次用掉，
# 后者拿到残缺树 → 选项行找不到 → 回退 OCR → 按文字中心点（人卫点不中）。
# 解法：同一画面内所有读取共用一份 tree；发生点击/翻页后显式失效。
_TREE = {'xml': None, 'serial': None}


def inspect_tree(d: u2.Device, refresh: bool = False) -> str:
    """Return the control-tree XML, reusing one dump per screen."""
    serial = getattr(d, 'serial', None)
    if not refresh and _TREE['xml'] is not None and _TREE['serial'] == serial:
        return _TREE['xml']
    # compressed=True（u2 默认）会把「无 text / 无 id 的 clickable 容器」整段过滤掉。
    # 实测内科 A1：压缩树里 5 个选项 FrameLayout 全没了（只剩 交卷/下一题），
    # compressed=False 才出现 [26,287][1894,357] … [26,603][1894,673]。
    # 人卫的选项行同样无 text，所以必须关掉压缩。
    xml = d.dump_hierarchy(compressed=False)
    _TREE['xml'] = xml
    _TREE['serial'] = serial
    return xml


def invalidate_tree():
    """Call after any action that changes the screen (tap / swipe / key)."""
    _TREE['xml'] = None


def warm_tree(d: u2.Device):
    """连接后立刻拿一次完整 dump，供紧接着的 read_progress / 选项定位复用。"""
    try:
        return inspect_tree(d, refresh=True)
    except Exception:
        return None


def locate_choice_buttons(d: u2.Device) -> list:
    """Tappable answer targets ordered A/B/C/D/E, read from the control tree.

    Two layouts exist in practice, tried in order:

    1. **Radio/Checkbox** (e.g. B1-type): the option text sits in a separate
       list, the real targets are 5 small radios in a row near the bottom.
    2. **Full-width clickable rows** (e.g. A1/A3-type): each option is a
       `FrameLayout` spanning almost the whole width, `clickable=true`, its own
       `text` empty because the label is painted by children. Missing these was
       an earlier bug — filtering only on `checkable`/`RadioButton` skipped them
       and the caller fell back to OCR unnecessarily.

    Returns [] when neither layout is found, so callers can fall back to OCR.
    """
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(inspect_tree(d))
    except (ET.ParseError, TypeError):
        return []
    try:
        dev_w, dev_h = _device_size(d)
    except Exception:
        dev_w, dev_h = 1920, 1080

    def bounds_of(n):
        m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', ''))
        return tuple(map(int, m.groups())) if m else None

    def as_cell(n, x0, y0, x1, y1):
        return {'x': (x0 + x1) // 2, 'y': (y0 + y1) // 2,
                'bounds': (x0, y0, x1, y1),
                'checkable': n.get('checkable') == 'true',
                'checked': n.get('checked') == 'true',
                'selected': n.get('selected') == 'true',
                'enabled': n.get('enabled') != 'false'}

    # --- Layout 1: checkable radios -------------------------------------------------
    radios = []
    for n in root.iter('node'):
        cls = n.get('class', '') or ''
        if not (cls.endswith('RadioButton') or cls.endswith('CheckBox')):
            continue
        txt = (n.get('text', '') or n.get('content-desc', '') or '').strip()
        if any(w in txt for w in NAV_WORDS):
            continue
        b = bounds_of(n)
        if not b:
            continue
        x0, y0, x1, y1 = b
        w, h = x1 - x0, y1 - y0
        if w <= 0 or h <= 0 or h > 140 or w > 420:
            continue
        radios.append(as_cell(n, x0, y0, x1, y1))
    if 2 <= len(radios) <= 8:
        radios.sort(key=lambda c: (c['y'], c['x']))
        for i, c in enumerate(radios):
            c['letter'] = chr(ord('A') + i)
        return radios

    # --- Layout 2: full-width clickable rows ---------------------------------------
    rows = []
    for n in root.iter('node'):
        if n.get('clickable') != 'true':
            continue
        txt = (n.get('text', '') or n.get('content-desc', '') or '').strip()
        if any(w in txt for w in NAV_WORDS):
            continue
        b = bounds_of(n)
        if not b:
            continue
        x0, y0, x1, y1 = b
        w, h = x1 - x0, y1 - y0
        # Option rows are tall-ish, nearly full width, between the header and
        # the footer bar. The bounds matter: the toolbar is also clickable and
        # full-width (0,42,1920,124), so without the upper bound it would be
        # taken as option A and shift every real option down by one.
        if not (40 <= h <= 160):
            continue
        if w < dev_w * 0.5:
            continue
        if y0 < dev_h * 0.18:
            continue
        if y0 > dev_h * 0.88:
            continue
        rows.append(as_cell(n, x0, y0, x1, y1))
    if 2 <= len(rows) <= 8:
        rows.sort(key=lambda c: (c['y'], c['x']))
        for i, c in enumerate(rows):
            c['letter'] = chr(ord('A') + i)
        return rows

    # --- Layout 3: full-width NON-clickable rows inside the option list ---------
    # Same visual option rows as Layout 2, but the app marks them
    # `clickable=false` (seen on the 妇产科 paper, 2026-12-16). They are still
    # real touch targets. Only reached when Layout 1 and 2 find nothing, so the
    # previously working papers are unaffected.
    for n in root.iter('node'):
        if not (n.get('resource-id') or '').endswith('do_subject_lv'):
            continue
        cand = []
        for k in list(n):
            if not (k.get('class', '') or '').endswith('FrameLayout'):
                continue  # the stem container is a LinearLayout, not a row
            b = bounds_of(k)
            if not b:
                continue
            x0, y0, x1, y1 = b
            w, h = x1 - x0, y1 - y0
            if w < dev_w * 0.5:
                continue
            if not (40 <= h <= 160):
                continue
            if y0 < dev_h * 0.18 or y0 > dev_h * 0.88:
                continue
            cand.append(as_cell(k, x0, y0, x1, y1))
        if 2 <= len(cand) <= 8:
            cand.sort(key=lambda c: c['y'])
            for i, c in enumerate(cand):
                c['letter'] = chr(ord('A') + i)
            return cand
    return []


def row_is_selected(img, y: int, x_hint=None, r: int = 26,
                    min_blue: int = 200) -> bool:
    """Whether the option row at height `y` shows the selected (blue) marker.

    Needed for A1/A3/A4-type questions, whose options are custom-drawn: there is
    no widget and no `checked` flag, so a swallowed tap looks identical to a
    successful one. The app fills the circle blue when chosen — measured on a
    real screen: unselected mean RGB ≈ (238,238,238) with 0% blue pixels,
    selected ≈ (136,196,240) with 66% blue.

    `x_hint` is the option's own x. It matters: B1-type buttons sit at
    x=142..1074, so a fixed right edge of 200 would only ever cover the first
    one and report the rest as unselected.
    """
    import numpy as np
    x_end = (int(x_hint) + 40) if x_hint is not None else 200
    box = (0, max(y - r, 0), max(x_end, 1), y + r)
    try:
        crop = np.array(img.crop(box).convert('RGB'))
    except Exception:
        return False
    if crop.size == 0:
        return False
    b = crop[:, :, 2].astype(int)
    rr = crop[:, :, 0].astype(int)
    return int(((b - rr) > 40).sum()) > min_blue


# Known packages -> platform short name used for platform memory files.
# Only exact hits count; anything unknown must be confirmed with the user.
KNOWN_PACKAGES = {
    'com.pmph.irenwei': '人卫',
}


def detect_platform(d: u2.Device) -> dict:
    """Identify the foreground app so platform-specific experience can be reused.

    Returns {'package', 'platform', 'confidence'}. `confidence` is 'high' only
    when the package is explicitly known; otherwise the caller MUST ask the user
    rather than guessing — a wrong platform means the wrong layout rules.
    """
    pkg = ''
    try:
        pkg = (d.app_current() or {}).get('package', '') or ''
    except Exception:
        pass
    if not pkg:
        return {'package': '', 'platform': None, 'confidence': 'none'}
    if pkg in KNOWN_PACKAGES:
        return {'package': pkg, 'platform': KNOWN_PACKAGES[pkg], 'confidence': 'high'}
    return {'package': pkg, 'platform': None, 'confidence': 'unknown'}


def monitor_of(hwnd) -> dict:
    """Bounds of the display the window sits on.

    `GetSystemMetrics` only describes the *primary* monitor, so on a multi-screen
    setup it reports the wrong size/aspect and the letterbox maths goes wrong.
    """
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    MONITOR_DEFAULTTONEAREST = 2

    class MONITORINFO(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                    ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]

    hmon = u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return {}
    r = mi.rcMonitor
    w, h = r.right - r.left, r.bottom - r.top
    return {'left': r.left, 'top': r.top, 'w': w, 'h': h,
            'ratio': round(w / h, 4) if h else 0}


def screen_info(hwnd=None) -> dict:
    """Metrics of the display holding the emulator (falls back to primary)."""
    import ctypes
    if hwnd:
        m = monitor_of(hwnd)
        if m:
            return {'w': m['w'], 'h': m['h'], 'ratio': m['ratio'],
                    'origin': [m['left'], m['top']], 'monitor': True}
    u32 = ctypes.windll.user32
    w, h = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
    return {'w': w, 'h': h, 'ratio': round(w / h, 4) if h else 0,
            'origin': [0, 0], 'monitor': False}


def window_state() -> dict:
    """Geometry and z-order facts about the emulator window.

    `on_top` means every sampled point of the client rect belongs to MuMu — i.e.
    nothing covers it. Focus is never taken by this module; if this is False the
    caller must ask the user to bring the window forward.
    """
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    hwnd = _find_mumu_hwnd()
    if not hwnd:
        return {'hwnd': None}
    rc = wintypes.RECT()
    u32.GetClientRect(hwnd, ctypes.byref(rc))
    base = wintypes.POINT(0, 0)
    u32.ClientToScreen(hwnd, ctypes.byref(base))
    mon = monitor_of(hwnd)
    mw, mh = mon.get('w', 0), mon.get('h', 0)
    if not mw or not mh:                       # no monitor info: fall back
        mw, mh = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
    ml, mt = mon.get('left', 0), mon.get('top', 0)
    w, h = rc.right, rc.bottom
    oversize = (base.x < ml - 3 or base.y < mt - 3
                or base.x + w > ml + mw + 3 or base.y + h > mt + mh + 3)
    style = u32.GetWindowLongW(hwnd, -16)   # GWL_STYLE
    has_caption = bool(style & 0x00C00000)  # WS_CAPTION
    is_max = bool(style & 0x01000000)       # WS_MAXIMIZE
    return {
        'hwnd': hwnd,
        'client': [w, h],
        'origin': [base.x, base.y],
        'minimised': bool(u32.IsIconic(hwnd)),
        'oversize': oversize,
        'exact_screen': (not oversize and base.x == ml and base.y == mt
                         and w == mw and h == mh),
        # True fullscreen drops the caption/frame; a maximised window keeps them
        # and on some setups (this machine) ends up 8px wider than the screen.
        'fullscreen': (not has_caption) and (not is_max),
        'maximised': is_max,
        'on_top': _client_visible_on_screen(u32, hwnd, w, h),
        'foreground': u32.GetForegroundWindow() == hwnd,
    }


def click_button(d: u2.Device, keywords) -> dict:
    """Tap a footer button via the accessibility tree (exact bounds, no OCR).

    Question content (stem/options) is painted by the app and exists only as
    pixels, but navigation buttons are real widgets carrying a resource-id and
    bounds — reading the tree is faster and cannot misread.
    """
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(inspect_tree(d))
    except (ET.ParseError, TypeError):
        return {'via': 'none'}
    for n in root.iter('node'):
        txt = n.get('text', '') or n.get('content-desc', '')
        if not any(k in txt for k in keywords):
            continue
        rid = n.get('resource-id', '')
        if rid:
            el = d(resourceId=rid)
            if el.exists:
                el.click()
                invalidate_tree()
                return {'via': 'tree', 'resource_id': rid, 'text': txt}
        m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', ''))
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            d.click((x1 + x2) // 2, (y1 + y2) // 2)
            invalidate_tree()
            return {'via': 'tree-bounds', 'text': txt}
    return {'via': 'none'}


def read_progress(d: u2.Device):
    """Question counter from the tree, e.g. (3, 20) for '3/20'; None if absent.

    Matches any resource-id ending in a progress-like suffix, so it is not tied
    to one app's package name.
    """
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(inspect_tree(d))
    except (ET.ParseError, TypeError):
        return None
    for n in root.iter('node'):
        rid = n.get('resource-id', '')
        if not rid or not any(rid.endswith(':' + s) or rid.endswith('/' + s)
                              for s in ('answer_progress', 'progress', 'tv_progress')):
            continue
        m = re.match(r'\s*(\d+)\s*/\s*(\d+)\s*$', n.get('text', '') or '')
        if m:
            return (int(m.group(1)), int(m.group(2)))
    return None


LAST_CAPTURE_MODE = 'adb'

# Capture policy. None = auto (adb, fall back to Windows when black).
# 'windows' = exam mode: never call adb screencap at all.
#
# Why it matters: some proctored exam apps detect screencap (polling the
# SurfaceFlinger/screencap pipe, or a FLAG_SECURE probe) and eject the candidate.
# A Windows-side window grab is invisible to the guest OS — the app only ever
# sees its own pixels being composed. It has a cost: the emulator window must be
# visible and unobstructed, because we can only capture what is actually painted
# on the host screen.
_CAPTURE_MODE = None


def set_capture_mode(mode):
    """'windows' forces host-side capture only; None restores auto."""
    global _CAPTURE_MODE
    if mode not in (None, 'windows', 'auto'):
        raise ValueError(f'unknown capture mode: {mode}')
    _CAPTURE_MODE = None if mode in (None, 'auto') else 'windows'


def screenshot(d: u2.Device):
    """Return a PIL RGB screenshot in device coordinates.

    auto: try adb, fall back to Windows capture when the frame is black.
    windows (exam mode): host-side capture only — adb is never touched, and a
    failure is raised instead of silently falling back, because falling back
    would be exactly the behaviour that gets a user ejected from an exam.
    """
    global LAST_CAPTURE_MODE
    if _CAPTURE_MODE == 'windows':
        image = grab_windows(d)
        LAST_CAPTURE_MODE = 'windows'
        return image
    image = d.screenshot()
    if not _is_blank(image):
        LAST_CAPTURE_MODE = 'adb'
        return image
    LAST_CAPTURE_MODE = 'windows'
    return grab_windows(d)
