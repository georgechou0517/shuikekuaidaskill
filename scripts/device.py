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
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)

import uiautomator2 as u2


CACHE_FILE = Path(__file__).resolve().parent.parent / 'mumu_install_path.txt'


def find_mumu_root() -> str:
    """Locate MuMu install root. Returns path containing nx_main\\mumu-cli.exe."""
    candidates = []
    if CACHE_FILE.exists():
        candidates.append(CACHE_FILE.read_text(encoding='utf-8').strip())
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
    candidates += [
        r'C:\Program Files\Netease\MuMu Player 12',
        r'D:\Program Files\Netease\MuMu Player 12',
        r'E:\MuMuPlayer',
        r'D:\MuMuPlayer',
    ]
    for root in candidates:
        if not root:
            continue
        for rel in (r'nx_main\mumu-cli.exe', r'nx_main\MuMuManager.exe',
                    r'shell\MuMuManager.exe'):
            if (Path(root) / rel).exists():
                return root
    raise RuntimeError('MuMu not found. Set mumu_install_path.txt to the install root.')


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


def grab_windows(d: u2.Device):
    """Capture the emulator through the Windows screen instead of adb.

    Some quiz apps set FLAG_SECURE so `adb screencap` returns black. Windows
    capture still works, but includes MuMu's own tab bar. MuMu's tab bar is the
    only saturated (coloured) band near the top — the Android status bar below
    it is a flat colour — so we cut at the last coloured row and scale the rest
    to the device resolution, keeping adb coordinate space.
    """
    import ctypes
    from ctypes import wintypes
    import numpy as np
    from PIL import ImageGrab

    hwnd = _find_mumu_hwnd()
    if not hwnd:
        raise RuntimeError('MuMu window not found for Windows capture.')
    u32 = ctypes.windll.user32
    rc = wintypes.RECT()
    u32.GetClientRect(hwnd, ctypes.byref(rc))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    pt = wintypes.POINT(0, 0)
    u32.ClientToScreen(hwnd, ctypes.byref(pt))
    shot = ImageGrab.grab(bbox=(pt.x, pt.y, pt.x + w, pt.y + h),
                          all_screens=True).convert('RGB')
    dev_w, dev_h = _device_size(d)

    a = np.asarray(shot)
    top = 0
    # MuMu's tab bar is a thin strip of saturated icon pixels near the very top.
    # Require a real cluster (>20 coloured px in a row) so stray anti-aliased
    # pixels further down are not mistaken for the bar.
    scan = a[: min(80, h)]
    sat = scan.max(axis=2).astype(int) - scan.min(axis=2).astype(int)
    rows = np.where((sat > 40).sum(axis=1) > 20)[0]
    if len(rows) and rows.max() <= 60:
        top = int(rows.max()) + 2
    return shot.crop((0, top, w, h)).resize((dev_w, dev_h))


NAV_WORDS = ('上一题', '下一题', '交卷', '返回', '提交', '确认', '取消', '保存', '退出')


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
        root = ET.fromstring(d.dump_hierarchy())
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
    return []


def row_is_selected(img, y: int, x_end: int = 200, r: int = 26,
                    min_blue: int = 200) -> bool:
    """Whether the option row at height `y` shows the selected (blue) marker.

    Needed for A1/A3/A4-type questions, whose options are custom-drawn: there is
    no widget and no `checked` flag, so a swallowed tap looks identical to a
    successful one. The app fills the circle blue when chosen — measured on a
    real screen: unselected mean RGB ≈ (238,238,238) with 0% blue pixels,
    selected ≈ (136,196,240) with 66% blue.
    """
    import numpy as np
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


def click_button(d: u2.Device, keywords) -> dict:
    """Tap a footer button via the accessibility tree (exact bounds, no OCR).

    Question content (stem/options) is painted by the app and exists only as
    pixels, but navigation buttons are real widgets carrying a resource-id and
    bounds — reading the tree is faster and cannot misread.
    """
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(d.dump_hierarchy())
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
                return {'via': 'tree', 'resource_id': rid, 'text': txt}
        m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', ''))
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            d.click((x1 + x2) // 2, (y1 + y2) // 2)
            return {'via': 'tree-bounds', 'text': txt}
    return {'via': 'none'}


def read_progress(d: u2.Device):
    """Question counter from the tree, e.g. (3, 20) for '3/20'; None if absent.

    Matches any resource-id ending in a progress-like suffix, so it is not tied
    to one app's package name.
    """
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(d.dump_hierarchy())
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


def screenshot(d: u2.Device):
    """Return a PIL RGB screenshot in device coordinates.

    Tries adb; if the result is black (FLAG_SECURE), falls back to Windows capture.
    """
    global LAST_CAPTURE_MODE
    img = d.screenshot()
    if not _is_blank(img):
        LAST_CAPTURE_MODE = 'adb'
        return img
    LAST_CAPTURE_MODE = 'windows'
    return grab_windows(d)
