"""preflight.py — first-run environment check for shuikekuaida-skill.

Checks four things and emits structured JSON:
  1. MuMu emulator installed (find_mumu_root)
  2. Official CLI present (nx_main\\mumu-cli.exe)
  3. Android instance running + ADB debugging enabled (can reach a serial)
  4. Python deps installed

Also (unless --no-update) emits an `update` block comparing the local version
against SkillHub / Gitee / GitHub. That check reads only version strings, runs
in parallel, and never affects all_ok.
"""
import json
import re
import sys
import importlib.util
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from device import (find_mumu_root, discover_serial, cli, cli_binary,  # noqa: E402
                    mumu_version, version_tuple, MYMUU_MIN_VERSION)

MIN_VER_STR = '.'.join(str(x) for x in MYMUU_MIN_VERSION)
# Best-effort hint only. A skill must run under any agent client, so we cannot
# assume one vendor's plugin layout: these are just the locations we know how to
# look at. The authoritative check is whether `ima-mcp` tools are visible in the
# current session — if this says "not found" but the tools are there, ignore it.
IMA_MARKERS = (
    Path.home() / '.workbuddy' / 'plugins' / 'cache' /
    'workbuddy-connector-plugins-official' / 'ima-mcp',
    Path.home() / '.config' / 'mcp' / 'ima-mcp',
    Path.home() / 'AppData' / 'Roaming' / 'mcp' / 'ima-mcp',
)


def stage(name, ok, detail, fix):
    return {'name': name, 'ok': bool(ok), 'detail': detail, 'fix': fix}


# The only script files this skill ships. Anything else inside the skill folder
# was created by the model instead of using the existing entry points — that is
# exactly the failure mode this check exists to catch.
OWNED_SCRIPTS = {
    'scripts/answer.py', 'scripts/detect.py', 'scripts/device.py',
    'scripts/live.py', 'scripts/preflight.py',
}
SCRIPT_SUFFIXES = {'.py', '.ps1', '.bat', '.sh', '.cmd'}


def scan_stray_scripts():
    """Return skill-relative paths of scripts that are not part of the skill."""
    root = Path(__file__).resolve().parent.parent
    stray = []
    for p in root.rglob('*'):
        if not p.is_file() or p.suffix.lower() not in SCRIPT_SUFFIXES:
            continue
        if '__pycache__' in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        if rel not in OWNED_SCRIPTS:
            stray.append(rel)
    return sorted(stray)


SOURCES = {
    # Each entry: how to read ONLY the version, never the whole package.
    'gitee': ('https://gitee.com/georgechou17/shuikekuaidaskill/raw/master/SKILL.md',
              r'^version:\s*v?([\d.]+)'),
    'github': ('https://raw.githubusercontent.com/georgechou0517/shuikekuaidaskill/master/SKILL.md',
               r'^version:\s*v?([\d.]+)'),
    'skillhub': ('https://skillhub.cn/skills/user_0611a1f0/shuikekuaidaskill',
                 r'"latestVersion":\{[^}]*?"version":"([\d.]+)"'),
}


def local_version() -> str:
    """Version declared in this skill's own frontmatter."""
    try:
        txt = (Path(__file__).resolve().parent.parent / 'SKILL.md').read_text(
            encoding='utf-8')
        m = re.search(r'^version:\s*v?([\d.]+)', txt, re.M)
        return m.group(1) if m else '0'
    except Exception:
        return '0'


def _ver_tuple(s: str):
    return tuple(int(x) for x in re.findall(r'\d+', s)[:4])


def check_update(timeout: float = 4.0) -> dict:
    """Compare the local version against the three release sources.

    Reads only the version string — SKILL.md frontmatter for the git hosts, the
    `latestVersion` field for SkillHub. Never downloads or unpacks the skill.
    The three fetches run in parallel so being offline costs one timeout, not
    three; every failure is swallowed because answering must not depend on it.
    """
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    def fetch(item):
        name, (url, pat) = item
        try:
            req = urllib.request.Request(
                url, headers={'User-Agent': 'shuikekuaida-skill-update-check'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(400000).decode('utf-8', 'replace')
            m = re.search(pat, body, re.M)
            return name, (m.group(1) if m else None), (None if m else 'version not found')
        except Exception as e:
            return name, None, type(e).__name__

    local = local_version()
    found, errs = {}, {}
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as ex:
        for name, ver, err in ex.map(fetch, SOURCES.items()):
            if ver:
                found[name] = ver
            else:
                errs[name] = err

    latest = max(found.values(), key=_ver_tuple) if found else None
    return {
        'local': 'v' + local,
        'latest': ('v' + latest) if latest else None,
        'sources': found,
        'unreachable': errs,
        'has_update': bool(latest and _ver_tuple(latest) > _ver_tuple(local)),
    }


def main():
    vmindex = 0
    results = []

    # 0: no self-written scripts inside the skill (checked first on purpose)
    stray = scan_stray_scripts()
    if stray:
        results.append(stage(
            'no_extra_scripts', False,
            '发现非本 skill 自带的脚本: ' + ', '.join(stray),
            '删除这些文件，改用自带入口（scripts/answer.py、scripts/live.py 等）。'
            '本 skill 已封装截图/OCR/点击，不允许另写脚本'))
    else:
        results.append(stage('no_extra_scripts', True,
                             '仅包含自带的 5 个脚本', None))

    # 1+2: MuMu install + official CLI (both come from find_mumu_root)
    try:
        root = find_mumu_root()
        results.append(stage('mumu_installed', True, root, None))
        exe = cli_binary(root)
        results.append(stage('official_cli', True, exe, None))
    except Exception as e:
        results.append(stage('mumu_installed', False, str(e),
                             '询问用户：是否安装 MuMu 模拟器（官网 https://mumu.163.com/），'
                             '安装后创建安卓实例；或提供已安装路径写入 mumu_install_path.txt'))
        results.append(stage('official_cli', False, '随 MuMu 内置，无需单独下载',
                             f'询问用户：升级到 MuMu Player 12 V{MIN_VER_STR} 或更高版本'
                             '（该版本起自带命令行工具；旧版 MuMuManager.exe 亦可）'))
        print(json.dumps({
            'all_ok': False,
            'checks': results,
            'missing': [r['name'] for r in results if not r['ok']],
            'mumu_min_version': MIN_VER_STR,
            'mumu_download': 'https://mumu.163.com/',
        }, ensure_ascii=False, indent=2))
        sys.exit(1)

    # 2b: CLI version floor — the official CLI needs emulator V4.0.0.3179+
    ver = mumu_version(root)
    vt = version_tuple(ver)
    if vt and vt >= MYMUU_MIN_VERSION:
        results.append(stage('cli_version', True, f'{ver} (>= {MIN_VER_STR})', None))
    elif vt:
        results.append(stage('cli_version', False, f'{ver} < {MIN_VER_STR}',
                             f'询问用户：当前 MuMu {ver} 低于官方 CLI 最低要求 {MIN_VER_STR}，'
                             '是否升级（https://mumu.163.com/）？升级前部分实例管理命令不可用'))
    else:
        results.append(stage('cli_version', False, '版本号无法读取',
                             f'询问用户：确认 MuMu 版本是否 >= {MIN_VER_STR}'
                             '（官网下载最新版 https://mumu.163.com/）'))

    # 3: instance running + ADB debugging
    adb_ok, adb_detail, serial = False, '', None
    try:
        info = cli(root, 'info', '-v', str(vmindex))
        data = json.loads(info)
        node = data.get(str(vmindex), data)
        running = node.get('is_process_started') and node.get('is_android_started')
        if not running:
            adb_detail = f"实例{vmindex}未启动(is_process_started={node.get('is_process_started')}, is_android_started={node.get('is_android_started')})"
        else:
            serial = discover_serial(root, vmindex)
            adb_ok = True
            adb_detail = f'实例{vmindex}已启动, ADB串口={serial}'
    except Exception as e:
        adb_detail = f'ADB探测失败: {e}'
    if adb_ok:
        results.append(stage('adb_debug', True, adb_detail, None))
    else:
        results.append(stage('adb_debug', False, adb_detail,
                             '询问用户：①启动安卓实例；②在 MuMu 设置里开启 ADB 调试「本地+远程连接」，然后重试'))

    # 4: python deps
    mods = {
        'uiautomator2': 'uiautomator2', 'rapidocr_onnxruntime': 'rapidocr_onnxruntime',
        'PIL': 'pillow', 'cv2': 'opencv-python', 'numpy': 'numpy',
    }
    missing = [pkg for mod, pkg in mods.items() if importlib.util.find_spec(mod) is None]
    if missing:
        results.append(stage('python_deps', False, '缺失: ' + ', '.join(missing),
                             '询问用户：是否用国内镜像安装 pip install -i https://mirrors.cloud.tencent.com/pypi/simple '
                             + ' '.join(missing)))
    else:
        results.append(stage('python_deps', True, '全部就绪', None))

    # 5: IMA connector presence — informational only. It is NOT part of all_ok
    # because fast mode / local-folder mode do not need it; the workflow decides.
    ima_dir = next((p for p in IMA_MARKERS if p.exists()), None)
    results.append(stage(
        'ima_installed', bool(ima_dir),
        (str(ima_dir) if ima_dir else
         '未在已知路径找到 IMA 连接器（仅本地文件的旁证，不代表不可用）'),
        None if ima_dir else
        '若用户选择 IMA 知识库：以**当前会话能否调用 ima-mcp 工具**为准；'
        '不能则用客户端自带的连接器/插件市场安装，再引导用户完成网页授权'
        '（IMA 不需要 API key），最后用 get_knowledge_base_list 校验库是否存在'))

    missing_names = [r['name'] for r in results if not r['ok']]
    # Version check is informational: it must never affect all_ok, and when the
    # skill is already current the caller is told explicitly not to mention it.
    upd = {'local': 'v' + local_version(), 'has_update': False,
           'latest': None, 'sources': {}, 'unreachable': {}}
    if '--no-update' not in sys.argv:
        try:
            upd = check_update()
        except Exception as e:
            upd['error'] = f'{type(e).__name__}: {e}'
    print(json.dumps({
        'all_ok': not missing_names,
        'checks': results,
        'missing': missing_names,
        'mumu_root': root,
        'mumu_version': ver,
        'mumu_min_version': MIN_VER_STR,
        'serial': serial,
        'ima_ready': bool(ima_dir),
        'update': upd,
    }, ensure_ascii=False, indent=2))
    sys.exit(0 if not missing_names else 1)


if __name__ == '__main__':
    main()
