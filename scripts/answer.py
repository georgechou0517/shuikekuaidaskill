"""answer.py — main entry: detect question, map answer, tap cells.

Usage:
  # inspect current screen
  python answer.py inspect

  # answer current question
  python answer.py now --answer A              # single: A
  python answer.py now --answer ACE            # multi: A,C,E
  python answer.py now --answer 正确            # judge: correct
  python answer.py now --answer 错误 --flip      # judge: wrong, swapped layout

  # batch from an answer sheet (one answer per line, blank = skip)
  python answer.py batch --file answers.txt

  # force type when auto-detect is wrong
  python answer.py now --answer B --type judge
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from device import find_mumu_root, discover_serial, connect, screenshot  # noqa: E402
import device as dev  # noqa: E402
import detect  # noqa: E402


def _click(d, x, y):
    d.click(x, y)
    dev.invalidate_tree()


def _swipe(d, *a):
    d.swipe(*a)
    dev.invalidate_tree()


def get_device(vmindex: int = 0):
    root = find_mumu_root()
    serial = discover_serial(root, vmindex)
    d = connect(serial)
    # 人卫同样的坑：连接后第 1 次 dump_hierarchy 完整、第 2 次开始残缺。
    # 先在这里把「第 1 次完整树」拿下来缓存，后面的 read_progress / 选项定位
    # 共用这份快照，不再各自 dump（否则某个读操作会先吃掉第 1 次）。
    dev.warm_tree(d)
    return root, serial, d


def parse_answer(ans: str, qtype: str) -> dict:
    """Normalize answer string to a structured action."""
    a = ans.strip().upper()
    if qtype == 'judge':
        if a in ('正确', 'TRUE', 'T', '对', '√', 'YES', 'A'):
            return {'kind': 'judge', 'value': 'correct'}
        if a in ('错误', 'FALSE', 'F', '错', '×', 'NO', 'B'):
            return {'kind': 'judge', 'value': 'wrong'}
        raise ValueError(f'Unrecognized judge answer: {ans}')
    # single/multi: letters (a is already uppercased)
    letters = [c for c in a if c.isalpha() and c.isascii()]
    if not letters:
        raise ValueError(f'No option letter found in: {ans}')
    if qtype == 'single' and len(letters) > 1:
        raise ValueError(f'Single-choice needs one letter, got: {ans}')
    return {'kind': qtype, 'letters': letters}


def tap_single_or_multi(d, img, letters, expected_count, blocks=None):
    ocr_cells = detect.locate_options(img, expected_count=expected_count, blocks=blocks)
    # Real widgets win: exact bounds, plus a `checked` flag we can verify.
    # OCR is only needed for the *text*, which the app paints as pixels.
    buttons = dev.locate_choice_buttons(d)
    if not buttons:
        # The tree lags a frame behind the screen right after a page turn, and a
        # question answered in that gap lands nowhere (measured: question 1 left
        # blank). Wait for the rows before giving up and falling back to OCR.
        for _ in range(5):
            time.sleep(0.4)
            buttons = dev.locate_choice_buttons(d)
            if buttons:
                break
    if buttons:
        by_letter = {b['letter']: b for b in buttons}
        tapped = []
        for L in letters:
            b = by_letter.get(L)
            if not b:
                raise RuntimeError(f'Option {L} not found in tree (got {list(by_letter)})')
            _click(d, b['x'], b['y'])
            time.sleep(0.25)
            tapped.append({'letter': L, 'x': b['x'], 'y': b['y'], 'source': 'tree'})
        cells = []
        for b in buttons:
            i = ord(b['letter']) - 65
            cells.append({**b,
                          'text': ocr_cells[i]['text'] if i < len(ocr_cells) else '',
                          'raw_text': ocr_cells[i].get('raw_text', '') if i < len(ocr_cells) else ''})
        # Confirm the tap registered. Prefer the radio `checked` flag, but only
        # when the widget actually maintains it: full-width FrameLayout rows
        # (A1/A3-type) are clickable yet have no `checked`, so they stay False
        # and would look like failed taps forever. In that case verify by pixels.
        after = {c['letter']: c['checked'] for c in dev.locate_choice_buttons(d)}
        if any(after.values()):
            missed = [L for L in letters if not after.get(L)]
        else:
            shot = screenshot(d)
            missed = [L for L in letters
                      if not dev.row_is_selected(shot, by_letter[L]['y'], by_letter[L]['x'])]
        if missed:
            for L in missed:
                b = by_letter[L]
                _click(d, b['x'], b['y'])
                time.sleep(0.3)
            shot = screenshot(d)
            still = [L for L in letters
                     if not dev.row_is_selected(shot, by_letter[L]['y'], by_letter[L]['x'])]
            tapped.append({'retried': missed, 'still_unselected': still})
        return {'cells': cells, 'tapped': tapped, 'source': 'tree'}
    if not ocr_cells:
        raise RuntimeError('No option cells located (neither tree nor OCR)')
    by_letter = {c['letter']: c for c in ocr_cells}
    tapped = []
    for L in letters:
        c = by_letter.get(L)
        if not c:
            raise RuntimeError(f'Option {L} not found (got {list(by_letter)})')
        # OCR fallback taps the circled letter left of the text.
        x, y = (c['circle_x'] or c['x']), c['y']
        _click(d, x, y)
        time.sleep(0.25)
        tapped.append({'letter': L, 'x': x, 'y': y, 'text': c['text']})
    # Custom-drawn options expose no `checked`, so verify by pixels and retry:
    # otherwise a swallowed tap is indistinguishable from success (this is how
    # an A3-type question ended up with nothing selected).
    check = screenshot(d)
    missed = [L for L in letters if not dev.row_is_selected(check, by_letter[L]['y'], by_letter[L]['x'])]
    if missed:
        for L in missed:
            # Retry on the other coordinate: if the circle was wrong, the
            # text centre (full-width row) is the one that still works.
            b = by_letter[L]
            _click(d, b['x'], b['y'])
            time.sleep(0.3)
        check = screenshot(d)
        still = [L for L in letters if not dev.row_is_selected(check, by_letter[L]['y'], by_letter[L]['x'])]
        tapped.append({'retried': missed, 'still_unselected': still})
    return {'cells': ocr_cells, 'tapped': tapped, 'source': 'ocr'}


def tap_judge(d, img, correct: bool, flip: bool, blocks=None):
    loc = detect.locate_judge(img, flip=flip, blocks=blocks)
    target = loc['correct'] if correct else loc['wrong']
    _click(d, target[0], target[1])
    return {'method': loc['method'], 'target': target, 'correct': correct}


def cmd_inspect(args):
    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    qtype = detect.detect_type(img, blocks)
    quiz = detect.is_quiz_page(img, blocks)
    # Off a quiz page the "options" are really list rows / menu items; returning
    # them invites tapping a table of contents, so report none.
    cells, source = [], None
    if quiz:
        # Same precedence as the tap path: tree buttons first, OCR for text.
        buttons = dev.locate_choice_buttons(d)
        ocr_cells = detect.locate_options(img, expected_count=args.count, blocks=blocks)
        if buttons:
            # 原实现按行序 index 取 OCR 文字：OCR 漏一行就整体错位（D 的文字
            # 标到 C 上）。merge_options 改按 y 坐标匹配，并补上 OCR 漏掉的行。
            cells, source = detect.merge_options(ocr_cells, buttons), 'tree'
        else:
            cells, source = ocr_cells, 'ocr'
    print(json.dumps({
        'serial': serial,
        'mumu_root': root,
        'capture': dev.LAST_CAPTURE_MODE,
        'platform': dev.detect_platform(d),
        'progress_from_tree': dev.read_progress(d),
        'is_quiz_page': quiz,
        'hint': None if quiz else 'NOT a quiz page: options hidden. Open a question first.',
        'type': qtype,
        'options_source': source,
        'screen_text': [b['text'] for b in blocks],
        'options': cells,
        'judge_icons': detect.detect_judge_icons(img),
    }, ensure_ascii=False, indent=2))


def question_state(d, img=None, blocks=None):
    """Whether the question on screen already has an option chosen.

    The control tree is authoritative whenever it carries a usable selection
    flag, so it is checked first — pixels are the last resort, not the default:
      1. `checkable` + `checked`  (radios, e.g. B1-type)      -> read `checked`
      2. `selected`               (some apps use this)        -> read `selected`
      3. pixels on the option row (full-width FrameLayout, e.g. A1/A3-type —
         their `checked`/`selected` stay False even when visibly chosen)
    """
    buttons = dev.locate_choice_buttons(d)
    if buttons and any(b.get('checkable') for b in buttons):
        sel = [b['letter'] for b in buttons if b['checked']]
        return bool(sel), sel, 'checked'
    if buttons and any(b.get('selected') for b in buttons):
        sel = [b['letter'] for b in buttons if b['selected']]
        return bool(sel), sel, 'selected'
    if buttons:
        if img is None:
            img = screenshot(d)
        sel = [b['letter'] for b in buttons if dev.row_is_selected(img, b['y'], b['x'])]
        return bool(sel), sel, 'pixel'
    # No usable widgets: fall back to OCR cells and test their rows.
    if img is None:
        img = screenshot(d)
    cells = detect.locate_options(img, expected_count=6, blocks=blocks)
    sel = [c['letter'] for c in cells
           if dev.row_is_selected(img, c['y'], c['circle_x'] or c['x'])]
    return bool(sel), sel, 'pixel-ocr'


def _median(vals):
    v = sorted(vals)
    if not v:
        return 0
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def cmd_calibrate(args):
    """Check that screen -> emulator -> screenshot mapping really lands where
    the control tree says it does.

    Motivated by non-16:9 monitors and portrait apps, where the Android surface
    is letterboxed and a wrong crop shifts every coordinate. Verification is
    empirical: match OCR text boxes against control-tree bounds and report the
    median offset. Reports only — never clicks, never moves windows.
    """
    root, serial, d = get_device(args.vmindex)
    win = dev.window_state()
    scr = dev.screen_info(win.get('hwnd'))
    dev_w, dev_h = dev._device_size(d)
    img = screenshot(d)
    cap = dev.LAST_CAPTURE_MODE

    import numpy as np
    import xml.etree.ElementTree as ET
    box = None
    if cap == 'windows':
        try:
            import ctypes
            from ctypes import wintypes
            from PIL import ImageGrab
            u32 = ctypes.windll.user32
            hwnd = win.get('hwnd')
            rc = wintypes.RECT()
            u32.GetClientRect(hwnd, ctypes.byref(rc))
            base = wintypes.POINT(0, 0)
            u32.ClientToScreen(hwnd, ctypes.byref(base))
            raw = ImageGrab.grab(
                bbox=(base.x, base.y, base.x + rc.right, base.y + rc.bottom),
                all_screens=True).convert('RGB')
            box = list(dev._surface_box(np.asarray(raw)))
        except Exception:
            box = None

    # --- empirical check: OCR text centres vs control-tree centres -------------
    blocks = detect._ocr(img)
    tree = {}
    tree_err = None
    try:
        troot = ET.fromstring(dev.inspect_tree(d))
        for n in troot.iter('node'):
            t = (n.get('text', '') or '').strip()
            if not t or len(t) > 10:
                continue
            m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', ''))
            if not m:
                continue
            x0, y0, x1, y1 = map(int, m.groups())
            tree.setdefault(t, ((x0 + x1) // 2, (y0 + y1) // 2))
    except Exception as e:                       # surfaced, not swallowed
        tree_err = f'{type(e).__name__}: {e}'

    dxs, dys, pairs = [], [], []
    for b in blocks:
        t = b['text'].strip()
        if t not in tree:
            continue
        oc = ((b['x0'] + b['x1']) / 2, (b['y0'] + b['y1']) / 2)
        tc = tree[t]
        dx, dy = abs(oc[0] - tc[0]), abs(oc[1] - tc[1])
        dxs.append(dx)
        dys.append(dy)
        pairs.append({'text': t, 'tree': [tc[0], tc[1]],
                      'ocr': [round(oc[0]), round(oc[1])],
                      'dx': round(dx), 'dy': round(dy)})

    ok = None
    if len(pairs) >= 3:
        ok = _median(dxs) <= args.tol and _median(dys) <= args.tol

    # --- advice ---------------------------------------------------------------
    is_16_9 = abs(scr['ratio'] - 16 / 9) < 0.02
    portrait_app = dev_h > dev_w
    advice = []
    if not is_16_9:
        advice.append(
            '屏幕 {0}x{1}（比例 {2}）不是 16:9，安卓画面必然带 letterbox，'
            '偏移风险更高。建议临时把显示分辨率调成 16:9；若不方便，'
            '请以本命令的 check 结果为准，并核对选项坐标是否落在圆圈上。'.format(
                scr['w'], scr['h'], scr['ratio']))
    if win.get('hwnd') and not win.get('fullscreen'):
        advice.append(
            '当前不是 F11 全屏（窗口带标题栏/边框{0}）。不算错，但**布局必须固定**：'
            '用 Win+←/→ 左右分屏或三分屏，之后不要再改窗口位置和大小。'
            '非 F11 模式下坐标映射需要校准，本次结果即校准依据。'.format(
                '，且已超出屏幕' if win.get('oversize') else ''))
    if portrait_app and is_16_9:
        advice.append(
            '当前 App 是竖屏（{0}x{1}），在 16:9 横屏里画面只占约 {2}px 宽、需放大 1.78x，'
            '清晰度偏低。建议安装《屏幕方向管理器》（北京快乐点屏科技有限公司），'
            '开启「横逆」模式后重新打开该 App，可把 App 强制横屏、画面更大更准。'
            '（仅为建议，不强制；不装也能用，只是 OCR 容错略低）'.format(
                dev_w, dev_h, int(1080 * dev_w / dev_h)))
    if win.get('hwnd'):
        if win.get('minimised'):
            advice.append('MuMu 已最小化：请恢复窗口并按 F11 全屏。')
        if win.get('oversize'):
            advice.append('MuMu 窗口超出屏幕，截图会被裁：请按 F11 全屏，'
                          '或用 Win+←/→ 分屏把窗口放进屏幕内。')
        if not win.get('on_top'):
            advice.append('MuMu 没有显示在最前面：请手动把它切到最前。'
                          '本工具不会抢焦点，以免打断你正在玩的全屏游戏。')
    if cap == 'adb':
        advice.append('当前走 adb 截图（App 未防截屏），坐标天然精确，无需校准。')
    if ok is False:
        advice.append('校验未通过：OCR 文字位置与控件树偏差偏大。请先按上面建议调整窗口，'
                      '再运行一次 calibrate；若仍不过，把 check.pairs 贴出来分析。')

    fit = {'fills_screen': win.get('exact_screen'), 'scale_x': None, 'scale_y': None}
    if box:
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw > 0 and bh > 0:
            fit['scale_x'] = round(dev_w / bw, 3)
            fit['scale_y'] = round(dev_h / bh, 3)

    print(json.dumps({
        'screen': scr,
        'android': {'size': [dev_w, dev_h],
                    'orientation': 'portrait' if portrait_app else 'landscape'},
        'window': win,
        'capture': cap,
        'surface_box': box,
        'fit': fit,
        'check': {
            'samples': len(pairs),
            'median_dx': _median(dxs),
            'median_dy': _median(dys),
            'tolerance': args.tol,
            'ok': ok,
            'tree_error': tree_err,
            'pairs': pairs[:12],
        },
        'advice': advice,
    }, ensure_ascii=False, indent=2))


def _stem_text(blocks):
    """Best-guess stem text from OCR blocks (widest non-option line)."""
    cands = detect.find_stem_blocks(blocks)
    return max(cands, key=lambda b: b['width'])['text'] if cands else ''


def _option_cells(d, img, blocks, count=6):
    """Option cells with text, same precedence as the tap path.

    控件树优先；文字从 OCR 取，并**按 y 坐标匹配**（detect.merge_options）。
    不能按字母 index 取：OCR 漏掉中间一行后剩余行会被重编号（D 变 C），
    按 index 回填会把 D 的文字标到 C 上。
    """
    buttons = dev.locate_choice_buttons(d)
    ocr_cells = detect.locate_options(img, expected_count=count, blocks=blocks)
    if buttons:
        return detect.merge_options(ocr_cells, buttons), 'tree'
    return ocr_cells, 'ocr'


def cmd_probe(args):
    """First-question tap probe: does a tap actually stick?

    Verifies the whole chain (screenshot->coords->tap->visual state) on the very
    first question instead of trusting calibration output. Three outcomes:

      * `jumped`   — the app auto-advanced, so the tap landed; nothing to check.
      * `selected` — the option is visibly chosen; the environment is sound.
      * neither    — the tap vanished; calibration is required.

    Note it taps a real option, which may set a wrong answer. The normal flow
    re-taps the correct one immediately after, which overwrites it (radio
    buttons replace). On auto-advancing apps the first answer stays — accepted
    cost of probing.
    """
    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect._ocr(img)
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page; open the first question first.')

    before = dev.read_progress(d)
    qtype = args.type or detect.detect_type(img, blocks)['type']
    letter = (args.letter or 'A').upper()

    tapped = None
    if qtype == 'judge':
        loc = detect.locate_judge(img, flip=args.flip, blocks=blocks)
        x, y = loc['correct']
        _click(d, x, y)
        tapped = {'target': 'judge:正确', 'x': x, 'y': y}
    else:
        cells, source = _option_cells(d, img, blocks, args.count)
        if not cells:
            raise RuntimeError('No option cells found; cannot probe.')
        cell = next((c for c in cells if c['letter'] == letter), cells[0])
        x = cell.get('x', cell.get('circle_x'))
        y = cell['y']
        _click(d, x, y)
        tapped = {'letter': cell['letter'], 'x': x, 'y': y, 'source': source}

    time.sleep(args.delay)
    after_img = screenshot(d)
    after_blocks = detect._ocr(after_img)
    after = dev.read_progress(d)
    jumped = bool(before and after and after[0] != before[0])

    answered, sel, via = (False, [], None)
    if not jumped:
        answered, sel, via = question_state(d, after_img, after_blocks)

    result = {
        'serial': serial,
        'qtype': qtype,
        'tapped': tapped,
        'progress_before': before,
        'progress_after': after,
        'jumped': jumped,
        'selected': answered,
        'selected_letters': sel,
        'detected_via': via,
        'need_calibration': (not jumped) and (not answered),
    }
    if args.keep:
        after_img.save(args.keep)
        result['screenshot'] = args.keep
    print(json.dumps(result, ensure_ascii=False, indent=2))


RECORD_FONT_CANDIDATES = (
    r'C:\Windows\Fonts\msyh.ttc',
    r'C:\Windows\Fonts\simhei.ttf',
    r'C:\Windows\Fonts\simsun.ttc',
)


def _record_font(size=34):
    from PIL import ImageFont
    for p in RECORD_FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _record_paths(out: Path):
    return out.with_suffix('.jsonl'), out.parent / (out.stem + '_pages')


def cmd_record(args):
    """Append the current question to a question bank.

    Two layouts, chosen with --mode:
      txt — one readable block per question (stem, options, answer text)
      pdf — each page is the real screenshot with the answer printed beneath;
            images are collected now and merged on `record --build`

    Always stores the answer as OPTION TEXT, not just the letter: letters are
    meaningless once options are shuffled, and the follow-up review/retake flow
    matches by text.
    """
    out = Path(args.out)
    jsonl, pages = _record_paths(out)

    if args.build:
        info = _build_pdf(out, jsonl, pages)
        print(json.dumps(info, ensure_ascii=False))
        return

    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    # Strip watermarks here too: this path is usually an answering page (clean),
    # but some apps watermark every screen, and a bank full of 出版社 noise is
    # exactly what `lint` then has to clean up by hand.
    blocks = detect.strip_watermarks(detect._ocr(img))
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page; nothing to record.')

    qtype = args.type or detect.detect_type(img, blocks)['type']
    cells, source = _option_cells(d, img, blocks, args.count)
    progress = dev.read_progress(d)
    index = progress[0] if progress else None
    stem = _stem_text(blocks)

    letters = [x.strip().upper() for x in (args.answer or '').replace(',', '').split()
               if x.strip()] if args.answer else []
    by_letter = {c['letter']: c for c in cells}
    answer_text = ' / '.join(
        (by_letter.get(L, {}).get('text') or '').strip() for L in letters
    ).strip(' /')

    rec = {
        'index': index,
        # detect_type only reads on-screen tags; on review screens every question
        # carries the same tag, so this is a hint, not a type. Real type is
        # derived from answer count (see _kind_of).
        'detect_hint': qtype,
        'kind': '多选' if len(letters) > 1 else ('单选' if letters else None),
        'stem': stem,
        'options': [{'letter': c['letter'], 'text': (c.get('text') or '').strip()}
                    for c in cells],
        'answer_letters': letters,
        'answer_text': answer_text,
        'options_source': source,
        'figure': args.figure,
        'ts': int(time.time()),
    }

    out.parent.mkdir(parents=True, exist_ok=True)
    jsonl.touch()                      # ensure the file exists for the count below
    if args.mode == 'pdf':
        pages.mkdir(parents=True, exist_ok=True)
        n = len(jsonl.read_text(encoding='utf-8').splitlines()) + 1
        name = f'{n:04d}.png'
        img.save(pages / name)
        rec['page'] = name

    with jsonl.open('a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')

    if args.mode == 'txt':
        block = _txt_block(rec)
        with out.open('a', encoding='utf-8') as f:
            f.write(block)

    print(json.dumps({
        'saved': str(out if args.mode == 'txt' else jsonl),
        'mode': args.mode,
        'question': rec,
        'total': len(jsonl.read_text(encoding='utf-8').splitlines()),
        'hint': ('run `record --out ... --build` to merge pages into PDF'
                 if args.mode == 'pdf' else None),
    }, ensure_ascii=False, indent=2))


def _kind_of(rec: dict) -> str:
    """Single/multi derived from how many answer letters there are.

    NOT from detect_type: on review screens the app prints one type tag for the
    whole paper (e.g. "A1型题" on all 100 questions), so detect_type returns its
    default 'single' for genuinely multi-answer questions too. Measured: 5
    questions with answers like ACDE were all labelled 'single'. Counting letters
    is the only reliable signal here.
    """
    n = len([x for x in (rec.get('answer_letters') or []) if x])
    if n > 1:
        return '多选'
    if n == 1:
        return '单选'
    return ''


def _txt_block(rec: dict) -> str:
    kind = _kind_of(rec)
    head = f"#{rec['index']}" if rec.get('index') else "[-]"
    if kind:
        head += f"  [{kind}]"
    lines = [head, f"题干：{rec['stem']}"]
    for o in rec['options']:
        lines.append(f"  {o['letter']}. {o['text']}")
    if rec.get('figure'):
        lines.append(f"  [含图] {rec['figure']}")
    ans = rec.get('answer_text') or '(未记录)'
    letters = ''.join(rec.get('answer_letters') or [])
    lines.append(f"答案：{letters}  {ans}".rstrip())
    lines.append('-' * 60)
    return '\n'.join(lines) + '\n'


def _build_pdf(out: Path, jsonl: Path, pages: Path):
    """Merge collected screenshots into one PDF, answer printed under each."""
    from PIL import Image, ImageDraw
    if not jsonl.exists():
        raise RuntimeError(f'No records at {jsonl}')
    recs = [json.loads(l) for l in jsonl.read_text(encoding='utf-8').splitlines() if l.strip()]
    frames = []
    fig_errors = []
    font = _record_font(34)
    for rec in recs:
        p = pages / rec.get('page', '')
        if not rec.get('page') or not p.exists():
            continue
        im = Image.open(p).convert('RGB')
        # normalise width so the PDF has a consistent page shape
        target_w = 1240
        if im.width != target_w:
            im = im.resize((target_w, int(im.height * target_w / im.width)))
        bar_h = 120 if rec.get('answer_text') else 60
        canvas = Image.new('RGB', (im.width, im.height + bar_h), 'white')
        canvas.paste(im, (0, 0))
        d = ImageDraw.Draw(canvas)
        letters = ''.join(rec.get('answer_letters') or [])
        kind = _kind_of(rec)
        head = f"#{rec.get('index') or '?'}"
        if kind:
            head += f"  {kind}"
        d.text((16, im.height + 8), head, fill='black', font=font)
        if rec.get('answer_text'):
            d.text((16, im.height + 56), f"答案 {letters}：{rec['answer_text']}",
                   fill='black', font=font)
        frames.append(canvas)

        # The stem thumbnail is unreadable in the screenshot; the zoomed copy is
        # what the user actually needs for image questions, so give it its own
        # page instead of shrinking it next to the answer line.
        figp = rec.get('figure')
        if figp and Path(figp).exists():
            try:
                fim = Image.open(figp).convert('RGB')
                if fim.width != target_w:
                    fim = fim.resize((target_w, int(fim.height * target_w / fim.width)))
                pad = 66
                cv = Image.new('RGB', (fim.width, fim.height + pad), 'white')
                cv.paste(fim, (0, 0))
                ImageDraw.Draw(cv).text(
                    (16, fim.height + 14), f"#{rec.get('index') or '?'} 题图",
                    fill='black', font=font)
                frames.append(cv)
            except Exception as e:
                # Swallowing this silently would let the user believe the figure
                # made it into the PDF; report it instead.
                fig_errors.append({'index': rec.get('index'),
                                   'error': f'{type(e).__name__}: {e}'})
    if not frames:
        raise RuntimeError('No page images found; record with --mode pdf first.')
    out.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(out, 'PDF', save_all=True, append_images=frames[1:], resolution=150)
    return {'pdf': str(out), 'pages': len(frames), 'figure_errors': fig_errors or None,
            'size_kb': round(out.stat().st_size / 1024)}


CORRECT_PAT = re.compile(
    r'(?:正确答案|参考答案|标准答案|(?<!我的)答案)\s*[:：]?\s*'
    r'([A-Ea-e](?:\s*[,，、]?\s*[A-Ea-e]){0,4})')
SCORE_PAT = re.compile(r'(?:得分|分数|成绩|总得分)\D{0,6}(\d+(?:\.\d+)?)')
REVIEW_KEYWORDS = ('查看答案', '查看解析', '试题解析', '全部解析', '错题解析',
                   '答案与解析', '查看解析与答案', '解析')


def _letters_only(text: str) -> str:
    """'A、C' / 'A, c' / 'A B' -> 'AC'."""
    return re.sub(r'[^A-E]', '', (text or '').upper())


def cmd_score(args):
    """Read the score shown after submitting (OCR, with a screenshot fallback)."""
    _, _, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    text = ' '.join(b['text'] for b in blocks)
    m = SCORE_PAT.search(text)
    if args.keep:
        img.save(args.keep)
    out = {
        'score': m.group(1) if m else None,
        'text_excerpt': text[:300],
        'hint': None if m else 'score not found by OCR; check the screenshot',
    }
    if args.keep:
        out['screenshot'] = args.keep
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_goto(args):
    """Walk to a given question index with 上一题/下一题."""
    _, _, d = get_device(args.vmindex)
    start = dev.read_progress(d)
    if not start:
        raise RuntimeError('Progress not readable; open the paper first.')
    cur = start[0]
    method = None
    for _ in range(args.max_steps):
        if cur == args.index:
            print(json.dumps({'ok': True, 'index': cur, 'from': start[0],
                              'method': method}, ensure_ascii=False))
            return
        direction = 'prev' if cur > args.index else 'next'
        # First successful mechanism is reused for the rest of the walk: probing
        # all three on every one of 100 pages would triple the runtime.
        r = advance(d, direction, args.delay,
                    allow=(method,) if method else ('button', 'swipe', 'key'))
        if not r['ok']:
            raise RuntimeError(f"cannot move {direction} from {cur}: {r.get('hint')}")
        method = r.get('method')
        cur = r['to'][0]
    raise RuntimeError(f'gave up after {args.max_steps} steps (at {cur})')


def cmd_review(args):
    """Record correct answers from the answer-review screen.

    Works whether or not we are already there: if the page shows 正确答案 we start
    straight away, otherwise we hunt for the entry (查看答案/查看解析/查看答案详情…)
    with the control tree first and OCR second. Every page is stored the same way
    `record` stores questions — screenshot + JSONL — so `_build_pdf`/`_txt_block`
    can turn the run into a PDF or a text bank.

    Reports `supported: false` when no review entry exists; the caller then falls
    back to the score-based strategy.
    """
    pdf_path = Path(args.pdf) if args.pdf else None
    txt_path = Path(args.txt) if args.txt else None
    base = pdf_path or txt_path or (Path(args.out) if args.out else None)
    out = base
    jsonl = pages = None
    if out:
        jsonl, pages = _record_paths(out)
        pages.mkdir(parents=True, exist_ok=True)

    _, _, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    text = ' '.join(b['text'] for b in blocks)

    entry = {'via': 'already-there'}
    if '正确答案' not in text:
        entry = {'via': 'none'}
        for kw in REVIEW_KEYWORDS:
            hit = dev.click_button(d, (kw,))
            if hit['via'] != 'none':
                entry = hit
                break
        time.sleep(args.delay)
        img = screenshot(d)
        blocks = detect.strip_watermarks(detect._ocr(img))
        text = ' '.join(b['text'] for b in blocks)
        if '正确答案' not in text:
            print(json.dumps({
                'supported': False,
                'entry_clicked': entry,
                'view_text': text[:200],
                'hint': 'no answer-review entry / page; use the score-based strategy',
            }, ensure_ascii=False, indent=2))
            return

    records, missed = [], 0
    for _ in range(args.limit):
        blocks = detect.strip_watermarks(detect._ocr(img))
        page_text = ' '.join(b['text'] for b in blocks)
        m = CORRECT_PAT.search(page_text)
        letters = _letters_only(m.group(1)) if m else None
        if letters == '':
            letters = None
        prog = dev.read_progress(d)
        index = prog[0] if prog else None

        qtype = detect.detect_type(img, blocks)['type']
        cells, _src = _option_cells(d, img, blocks, args.count)
        by_letter = {c['letter']: c for c in cells}
        correct_text = ' / '.join(
            (by_letter.get(L, {}).get('text') or '').strip() for L in (letters or '')
        ).strip(' /')

        if not letters:
            missed += 1
        rec = {
            'index': index,
            'detect_hint': qtype,
            'kind': '多选' if len(letters or '') > 1 else ('单选' if letters else None),
            'stem': _stem_text(blocks),
            'options': [{'letter': c['letter'], 'text': (c.get('text') or '').strip()}
                        for c in cells],
            'answer_letters': list(letters or ''),
            'answer_text': correct_text,
            'ts': int(time.time()),
        }
        if pages:
            name = f'{(index or len(records) + 1):04d}.png'
            img.save(pages / name)
            rec['page'] = name
            with jsonl.open('a', encoding='utf-8') as f:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        records.append(rec)

        nxt = dev.click_button(d, ('下一题', '下一页'))
        if nxt['via'] == 'none' or (index and args.limit == 1):
            break
        time.sleep(args.delay)
        img = screenshot(d)
        if not detect._ocr(img):
            break

    if txt_path:
        txt_path.parent.mkdir(parents=True, exist_ok=True)
        with txt_path.open('a', encoding='utf-8') as f:
            for r in records:
                f.write(_txt_block(r))
    pdf_info = None
    if pdf_path and jsonl.exists():
        try:
            pdf_info = _build_pdf(pdf_path, jsonl, pages)
        except Exception as e:
            pdf_info = {'error': f'{type(e).__name__}: {e}'}

    print(json.dumps({
        'supported': True,
        'entry': entry,
        'pages_read': len(records),
        'unparsed': missed,
        'jsonl': str(jsonl) if jsonl else None,
        'pdf': str(pdf_path) if pdf_path else None,
        'txt': str(txt_path) if txt_path else None,
        'pdf_build': pdf_info,
        'sample': records[:3],
        'hint': None if not missed else
        'some pages had no 正确答案 pattern; check `sample` for the real layout',
    }, ensure_ascii=False, indent=2))


def cmd_ui(args):
    """Dump clickable widgets + on-screen text so the model can reason about
    navigation on an unseen app.

    No keyword guessing here: fixed entry lists ("查看答案"/"查看解析") only cover
    the apps they were written for. This hands over the raw material — widget
    text, content-desc, resource-id, bounds, checked state — plus OCR lines, and
    lets the model decide what to tap. Pair with `tap` then re-run `ui`/`inspect`
    to confirm the screen actually changed.
    """
    _, serial, d = get_device(args.vmindex)
    import xml.etree.ElementTree as ET
    nodes, err = [], None
    try:
        troot = ET.fromstring(dev.inspect_tree(d))
        for n in troot.iter('node'):
            if n.get('clickable') != 'true':
                continue
            m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', '') or '')
            if not m:
                continue
            x0, y0, x1, y1 = map(int, m.groups())
            nodes.append({
                'class': (n.get('class') or '').split('.')[-1],
                'resource_id': (n.get('resource-id') or '').split('/')[-1],
                'text': (n.get('text') or '').strip(),
                'desc': (n.get('content-desc') or '').strip(),
                'bounds': [x0, y0, x1, y1],
                'center': [(x0 + x1) // 2, (y0 + y1) // 2],
                'checkable': n.get('checkable') == 'true',
                'checked': n.get('checked') == 'true',
            })
    except Exception as e:
        err = f'{type(e).__name__}: {e}'

    img = screenshot(d)
    # Watermark fragments would look like navigation targets to the model.
    blocks = detect.strip_watermarks(detect._ocr(img))
    print(json.dumps({
        'serial': serial,
        'progress': dev.read_progress(d),
        'is_quiz_page': detect.is_quiz_page(img, blocks),
        'clickable': nodes,
        'screen_text': [b['text'] for b in blocks],
        'tree_error': err,
        'hint': 'Decide the target from these; tap it with `tap --x .. --y ..`, '
                'then re-run `ui` to confirm the screen changed.',
    }, ensure_ascii=False, indent=2))


def cmd_tap(args):
    """Tap raw coordinates, then report what is on screen afterwards.

    Needed when the target has no usable text (e.g. a score row that opens the
    answer sheet). Deliberately dumb: the model picks the point from `ui`.
    """
    _, _, d = get_device(args.vmindex)
    _click(d, args.x, args.y)
    time.sleep(args.delay)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    print(json.dumps({
        'tapped': [args.x, args.y],
        'progress': dev.read_progress(d),
        'is_quiz_page': detect.is_quiz_page(img, blocks),
        'screen_text': [b['text'] for b in blocks][:40],
    }, ensure_ascii=False, indent=2))


NOISE_PREFIX = re.compile(r'^\s*(?:\d+\s*[，,、．.：:]|[A-Za-z]\s*[，,、．.：:])\s*')
WATERMARK_HINTS = ('出版社', '音像', 'ISBN')


def _lint_records(recs):
    """Find the defects that actually showed up in practice.

    Written from a real 100-question run: missing question numbers, options that
    were really watermark fragments, options carrying a mangled letter prefix
    ("3，+中度…" from "B."), and answers pointing at a letter that has no option.
    """
    issues = []
    idxs = [r.get('index') for r in recs if r.get('index')]
    if idxs:
        for i in range(min(idxs), max(idxs) + 1):
            if i not in idxs:
                issues.append({'index': i, 'kind': 'missing_question',
                               'detail': '该题号没有记录'})
    seen = set()
    for r in recs:
        i = r.get('index')
        if i in seen:
            issues.append({'index': i, 'kind': 'duplicate', 'detail': '题号重复'})
        seen.add(i)

        stem = (r.get('stem') or '').strip()
        if len(stem) < 4:
            issues.append({'index': i, 'kind': 'short_stem',
                           'detail': f'题干过短或为空: {stem!r}'})
        opts = [o for o in (r.get('options') or []) if (o.get('text') or '').strip()]
        if len(opts) < 4:
            issues.append({'index': i, 'kind': 'few_options',
                           'detail': f'有效选项只有 {len(opts)} 条'})
        for o in opts:
            t = o['text']
            if any(w in t for w in WATERMARK_HINTS) or (
                    re.fullmatch(r'[A-Za-z0-9/\-\. ]+', t) and len(re.sub(r'\D', '', t)) >= 6):
                issues.append({'index': i, 'kind': 'watermark',
                               'field': f"options.{o['letter']}", 'value': t[:40]})
            elif NOISE_PREFIX.match(t):
                issues.append({'index': i, 'kind': 'noisy_prefix',
                               'field': f"options.{o['letter']}", 'value': t[:40],
                               'suggest': NOISE_PREFIX.sub('', t)})

        letters = [x for x in (r.get('answer_letters') or []) if x]
        if not letters:
            issues.append({'index': i, 'kind': 'no_answer', 'detail': '没有答案'})
        else:
            have = {o['letter'] for o in opts}
            missing = [L for L in letters if L not in have]
            if missing:
                issues.append({'index': i, 'kind': 'answer_off_option',
                               'detail': f'答案 {missing} 在选项里不存在'})
    return issues


def cmd_lint(args):
    """Audit a recorded bank before the user trusts it."""
    path = Path(args.out)
    jsonl = path if path.suffix == '.jsonl' else path.with_suffix('.jsonl')
    if not jsonl.exists():
        raise RuntimeError(f'No records at {jsonl}')
    recs = [json.loads(l) for l in jsonl.read_text(encoding='utf-8').splitlines() if l.strip()]
    issues = _lint_records(recs)
    counts = {}
    for x in issues:
        counts[x['kind']] = counts.get(x['kind'], 0) + 1
    print(json.dumps({
        'file': str(jsonl),
        'records': len(recs),
        'issue_count': len(issues),
        'by_kind': counts,
        'issues': issues[:args.limit],
        'hint': 'Fix these with the model: fill missing questions via `record`, '
                'drop watermark/noisy options, correct short stems by re-reading '
                'the screenshot in <name>_pages/.',
    }, ensure_ascii=False, indent=2))


CARD_MARKERS = ('题目列表', '已答', '未答', '答对', '答错')


def _classify_block(rgb):
    """Map a card cell's background colour to a state.

    Measured on 人卫: right ≈ (108,195,138) green, wrong ≈ (232,115,74) orange,
    answered ≈ (91,141,239) blue, blank ≈ (204,204,204) grey. Thresholds are
    relative (channel ordering) rather than exact, so theme tweaks still land.
    """
    r, g, b = [float(x) for x in rgb]
    if g > r + 15 and g > b + 10 and g > 110:
        return 'right'
    if r > g + 50 and r > b + 50:
        return 'wrong'
    if b > r + 25 and b > g + 10:
        return 'answered'
    if abs(r - g) < 22 and abs(g - b) < 22 and r > 150:
        return 'blank'
    return 'unknown'


def _find_card_cells(img):
    """Locate the numbered squares on a card screen.

    Uses colour connected-components rather than OCR: the digits are small and
    white-on-colour, but the squares themselves are large solid blobs, so shape
    detection is far more reliable than text here.

    Blob area is expressed as a fraction of the screen, not in absolute pixels —
    a hard-coded 900..9000 works at 1920x1080 and silently finds nothing at 4K
    or on a 720p profile. Measured square is ~43x56 px at 1080p ≈ 0.12% of frame.
    """
    import numpy as np
    import cv2
    arr = np.array(img.convert('RGB'))
    h, w = arr.shape[:2]
    area_px = float(w * h)
    min_area, max_area = area_px * 0.0004, area_px * 0.006
    # Anything clearly not the white page background and not black text.
    mx = arr.max(axis=2).astype(int)
    mn = arr.min(axis=2).astype(int)
    mask = ((mx < 248) & (mn > 40)).astype('uint8') * 255
    n, labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    cells = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if not (min_area <= area <= max_area):
            continue
        if x < w * 0.02 or y < h * 0.15 or y + ch > h * 0.98:
            continue
        fill = area / float(cw * ch)
        if fill < 0.65:                       # text strokes / thin rules
            continue
        if not (0.45 <= cw / float(ch) <= 1.35):
            continue
        crop = arr[y:y + ch, x:x + cw].reshape(-1, 3)
        sel = (crop.max(axis=1) < 250) & (crop.min(axis=1) > 45)
        if sel.sum() < 50:
            continue
        med = np.median(crop[sel], axis=0)
        cells.append({
            'x': int(x), 'y': int(y), 'w': int(cw), 'h': int(ch),
            'center': [int(cents[i][0]), int(cents[i][1])],
            'rgb': [int(v) for v in med],
            'status': _classify_block(med),
            'hollow': False,
        })

    # Unanswered squares are drawn as an OUTLINE with a white inside (measured on
    # the 内科学 card: blue 1-2px border, white fill). The fill-based pass above
    # can never see them — border area is far below the blob threshold and its
    # fill ratio fails too — so a card with one answered question reported exactly
    # one cell. Detect outlines separately.
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 60, 160)
    contours, _hier = cv2.findContours(edges, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
    for cnt in contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        if not (0.55 * min_area ** 0.5 <= min(bw, bh) and max(bw, bh) <= 160):
            continue
        if not (0.65 <= bw / float(bh) <= 1.5):
            continue
        if not (min_area * 0.5 <= bw * bh <= max_area * 2.5):
            continue
        if x < w * 0.02 or y < h * 0.15 or y + bh > h * 0.98:
            continue
        # inner fill: white inside means "hollow" (unanswered); coloured means the
        # outline belongs to a filled square already picked up above.
        inner = arr[y + 5:y + bh - 5, x + 5:x + bw - 5]
        if inner.size < 100:
            continue
        med_in = np.median(inner.reshape(-1, 3), axis=0)
        if float(med_in.min()) < 232:
            continue                      # not hollow; the fill pass owns it
        cells.append({
            'x': int(x), 'y': int(y), 'w': int(bw), 'h': int(bh),
            'center': [int(x + bw / 2), int(y + bh / 2)],
            'rgb': [int(v) for v in med_in],
            'status': 'blank',
            'hollow': True,
        })

    # A filled square has an outline too, so the same cell can appear twice.
    dedup = []
    for c in cells:
        if any(abs(c['center'][0] - d['center'][0]) <= 18 and
               abs(c['center'][1] - d['center'][1]) <= 18 for d in dedup):
            continue
        dedup.append(c)
    return dedup


def _fill_grid(cells, col_tol=70, row_tol=25):
    """Reconstruct the full grid so unanswered cells are not invisible.

    Unanswered squares are white (or very pale), and `_find_card_cells` looks for
    non-white blobs — so a blank question simply does not exist in the result.
    Measured consequence: a whole paper reported 100/100 answered while question 1
    was empty. Fix: derive the column and row centres from the cells that *were*
    found, then emit every (row, col) intersection, marking absent ones as blank.

    Risk accepted: if a paper's last row is short, the reconstruction pads it with
    blanks. Callers sanity-check `total_cells` against the real question count.
    """
    if len(cells) < 5:
        return cells

    def cluster(values, tol):
        out = []
        for v in sorted(values):
            if out and v - out[-1][-1] <= tol:
                out[-1].append(v)
            else:
                out.append([v])
        return [sum(g) / len(g) for g in out]

    cols = cluster([c['center'][0] for c in cells], col_tol)
    rows = cluster([c['center'][1] for c in cells], row_tol)
    if not (2 <= len(cols) <= 12) or not (1 <= len(rows) <= 40):
        return cells

    grid = []
    for ry in rows:
        for cx in cols:
            near = None
            for c in cells:
                if abs(c['center'][1] - ry) <= row_tol and abs(c['center'][0] - cx) <= col_tol:
                    near = c
                    break
            grid.append(near if near else {
                'center': [int(cx), int(ry)],
                'status': 'blank',
                'rgb': [255, 255, 255],
                'x': int(cx) - 30, 'y': int(ry) - 25, 'w': 60, 'h': 50,
                'inferred': True,
            })
    return grid


def _row_major(cells):
    """Sort squares into reading order (row band, then left to right)."""
    if not cells:
        return []
    cells.sort(key=lambda c: c['center'][1])
    rows, cur, last_y = [], [], None
    for c in cells:
        if cur and abs(c['center'][1] - last_y) > 20:
            rows.append(cur)
            cur = []
        cur.append(c)
        last_y = c['center'][1]
    if cur:
        rows.append(cur)
    out = []
    for row in rows:
        out.extend(sorted(row, key=lambda x: x['center'][0]))
    return out


def _number_cells(cells, blocks, start=1):
    """Give every square its question number, anchored on OCR digits.

    Numbering by position alone double-counts: successive swipes overlap, so the
    same square reappears on the next screen and a running counter turns 100
    questions into 285 (measured). OCR digits are unique, so they are the anchor;
    squares whose digit was missed are interpolated from the nearest anchors in
    reading order. Only when a screen yields no digits at all does it fall back
    to a positional run from `start`.
    """
    ordered = _row_major(cells)
    nums = []
    for b in blocks:
        t = b['text'].replace(' ', '')
        if re.fullmatch(r'\d{1,3}', t):
            nums.append((int(t), b['center_x'], b['center_y']))

    for c in ordered:
        cx, cy = c['center']
        best, bd = None, 1e9
        for n, nx, ny in nums:
            d2 = (nx - cx) ** 2 + (ny - cy) ** 2
            if d2 < bd:
                bd, best = d2, n
        c['ocr_num'] = best if (best is not None and bd <= 50 ** 2) else None

    anchors = [(i, c['ocr_num']) for i, c in enumerate(ordered) if c['ocr_num']]
    if not anchors:
        for i, c in enumerate(ordered):
            c['index'] = start + i
        return ordered

    for i, c in enumerate(ordered):
        if c['ocr_num']:
            c['index'] = c['ocr_num']
            continue
        prev = None
        nxt = None
        for ai, an in anchors:
            if ai < i:
                prev = (ai, an)
            elif ai > i and nxt is None:
                nxt = (ai, an)
        if prev:
            c['index'] = prev[1] + (i - prev[0])
        elif nxt:
            c['index'] = nxt[1] - (nxt[0] - i)
        else:
            c['index'] = start + i
    return ordered


def _load_profile(path):
    """Read a platform profile describing a card screen.

    Deliberately JSON, not Python: adapting to a new app must not require writing
    code. Everything that differs between platforms — where the card entry is,
    what the colours mean — lives here.
    """
    p = json.loads(Path(path).read_text(encoding='utf-8'))
    if 'entry_icon' not in p:
        raise RuntimeError(
            'profile 缺少 entry_icon。答题卡按钮每个平台位置都不一样'
            '（右上角 / 底部工具栏 / 设置里 / 根本没有），不能默认。'
            '先用 `ui` 找到入口控件的 center 坐标再填进来。')
    p.setdefault('entry_markers', list(CARD_MARKERS))
    p.setdefault('tolerance', 40)
    if not p.get('colors'):
        raise RuntimeError('profile 缺少 colors：至少给出每种状态的参考 RGB'
                           '（先用 `card --dump-colors` 采样）。')
    return p


def _classify_by_profile(rgb, colors, tol):
    """Nearest reference colour within `tol` (Euclidean, per channel)."""
    best, bd = 'unknown', tol
    for status, refs in colors.items():
        for ref in (refs if isinstance(refs, list) and refs and isinstance(refs[0], list)
                    else [refs]):
            d = sum((float(a) - float(b)) ** 2 for a, b in zip(rgb, ref)) ** 0.5
            if d <= bd:
                bd, best = d, status
    return best


FIGURE_BACK_IDS = ('student_preview_back', 'iv_back', 'back', 'back_btn')


def _figure_region(img, blocks):
    """Locate an inline thumbnail in the stem area.

    The picture is embedded in rich text, so the control tree shows no ImageView
    at all (verified on 人卫: the stem row is a bare LinearLayout). It has to be
    found in pixels: the stem area minus the text boxes minus near-white background.

    Three failure modes fixed here, all measured on an A4-type question (73-76
    shared stem, thumbnail trailing the sub-question line):

    1. `top=150` started inside the page header, whose countdown clock is a solid
       icon — bigger than a thin thumbnail, so it was returned as "the image".
       Start from the first stem text block instead.
    2. `bottom = first option centre - 35` clipped the thumbnail: the option row is
       ~88px tall, so 35px only clears half of it. Use a full half-row.
    3. A thumbnail of an ECG is a few faint 1px lines; connected components split
       it into slivers well under the area floor. Dilate first to judge *where*,
       then tighten back to the real pixels for the box.
    """
    import numpy as np
    import cv2

    arr = np.array(img.convert('RGB'))
    h, w = arr.shape[:2]
    opts = detect.locate_options(img, expected_count=6, blocks=blocks)
    if not opts:
        return None
    # The option label sits ~16px below its row centre, and the row itself starts
    # ~44px above it. Stopping 50px above the centre ate the bottom of a thumbnail
    # trailing the stem line (measured: image ends at y=373, cut-off sat at 356).
    bottom = int(min(o['y'] for o in opts)) - 30
    # Only *wide* text counts as the stem start. The "76/100" counter at the top
    # right is short, and taking it as the first line dragged `top` up into the
    # page header, where the countdown clock is — a solid icon that outbid the
    # faint thumbnail and got reported as the image.
    stems = [b for b in blocks if 100 < b['y0'] < bottom
             and (b['x1'] - b['x0']) > 300]
    top = max(190, int(min(b['y0'] for b in stems)) - 8) if stems else 235
    if bottom <= top + 20:
        return None

    area = np.zeros((h, w), np.uint8)
    area[top:bottom, :] = 255
    for b in blocks:                      # text is not the picture
        cv2.rectangle(area, (int(b['x0']) - 3, int(b['y0']) - 3),
                      (int(b['x1']) + 3, int(b['y1']) + 3), 0, -1)
    raw = ((arr.max(axis=2) < 245)).astype(np.uint8) * 255
    raw[area == 0] = 0

    # A thumbnail is not one blob. Measured on an ECG: its strokes fragment into
    # a dozen pieces of 8-190px (the largest alone is 26x43, i.e. one spike), while
    # a full-width 1px separator rule spans the row at y=314 with area 1868.
    # So: drop hairlines and specks, then group the remaining fragments by position
    # — dilating instead glued the rule and the fragments into one 1880px band.
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(raw, 8)
    frags = []
    for i in range(1, n):
        x, y, cw, ch, a = stats[i]
        if ch <= 2 or cw <= 2:            # separator rules / single-pixel noise
            continue
        if a < 8:
            continue
        frags.append([int(x), int(y), int(cw), int(ch), int(a)])
    if not frags:
        return None

    frags.sort(key=lambda f: f[0])
    groups = []
    for f in frags:
        merged = False
        for g in groups:
            x_overlap = f[0] - g['x1'] <= 40 and g['x0'] - (f[0] + f[2]) <= 40
            y_overlap = not (f[1] + f[3] < g['y0'] - 22 or f[1] > g['y1'] + 22)
            if x_overlap and y_overlap:
                g['x0'] = min(g['x0'], f[0]); g['x1'] = max(g['x1'], f[0] + f[2])
                g['y0'] = min(g['y0'], f[1]); g['y1'] = max(g['y1'], f[1] + f[3])
                g['px'] += f[4]
                merged = True
                break
        if not merged:
            groups.append({'x0': f[0], 'x1': f[0] + f[2],
                           'y0': f[1], 'y1': f[1] + f[3], 'px': f[4]})

    best = None
    for g in groups:
        gw, gh = g['x1'] - g['x0'], g['y1'] - g['y0']
        if gw < 20 or gh < 12:
            continue
        if gw > w * 0.55 or gh > (bottom - top) * 0.85:
            continue
        if g['px'] < 100:
            continue
        if best is None or g['px'] > best['px']:
            best = g
    if best is None:
        return None
    return (best['x0'], best['y0'], best['x1'], best['y1'], best['px'])


def _figure_back(d):
    """Tap the '<' button on the full-size image screen.

    Prefers the control tree (exact bounds, no guessing); falls back to the
    top-left corner, which is where every Android photo viewer puts it.
    """
    hit = dev.click_button(d, ('返回', '返回上一级'))
    if hit.get('via') != 'none':
        return hit
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(dev.inspect_tree(d))
        for n in root.iter('node'):
            rid = (n.get('resource-id') or '').split('/')[-1]
            if rid in FIGURE_BACK_IDS and n.get('clickable') == 'true':
                m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', '') or '')
                if m:
                    x0, y0, x1, y1 = map(int, m.groups())
                    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                    _click(d, cx, cy)
                    return {'via': 'tree-id', 'resource_id': rid, 'x': cx, 'y': cy}
    except Exception:
        pass
    _click(d, 48, 84)
    return {'via': 'corner', 'x': 48, 'y': 84}


def _trim_figure(img, min_width=900):
    """Crop the white margin off a viewer screenshot and scale the图 up.

    The viewer shows the picture at its native size in the middle of a 1920x1080
    canvas — measured: a 290x210 ECG surrounded by empty white. Handing that to a
    multimodal model wastes most of its input tokens on nothing, and the waveform
    stays unreadably small. Crop first, then scale up (LANCZOS) so thin QRS
    strokes survive; scaling cannot add detail but it does make the pixels the
    model sees worth its attention.
    """
    import numpy as np
    import cv2
    from PIL import Image as _Image
    arr = np.array(img.convert('RGB'))
    mask = ((arr.min(axis=2) < 250)).astype(np.uint8) * 255
    # Not the overall bounding box: the status bar clock and the back arrow are
    # also non-white, and taking min/max of every pixel yields nearly the whole
    # screen (measured 1920x756 instead of the ~290x210 image).
    # The picture is by far the largest connected blob on a viewer screen.
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return img, False, '整屏都是白的，没找到图片块'
    best = max(range(1, n), key=lambda i: stats[i][4])
    x0, y0, cw, ch, area = stats[best]
    if cw < 60 or ch < 60:
        return img, False, f'最大块只有 {cw}x{ch}，不像图片（可能查看器布局不同）'
    out = img.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch)))
    if out.width < min_width:
        scale = min_width / float(out.width)
        out = out.resize((int(out.width * scale), int(out.height * scale)),
                         _Image.LANCZOS)
    return out, True, None


def cmd_figure(args):
    """Handle a question whose stem embeds a picture.

    人卫 puts a thumbnail inside the stem text; tapping it opens a full-screen
    viewer with a '<' back button. Only a multimodal model can read it, so the
    command serves both cases:

      --detect : report whether this question has one, and (with --log) append a
                 skip record so the run can tell the user at the end
      --save   : tap in, capture the full-size image, come back

    Text-only models must NOT answer these questions: skip them, keep the paper
    unsubmitted, and report at the end.
    """
    if not args.detect and not args.save:
        raise RuntimeError('需要 --detect（只判断有没有图）或 --save <路径>（取大图）；'
                           '两个都不给就没事可做。')

    _, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page; open the question first.')

    box = _figure_region(img, blocks)
    progress = dev.read_progress(d)
    index = progress[0] if progress else None

    if box is None:
        print(json.dumps({'has_figure': False, 'index': index,
                          'hint': '这道题没有图，按普通题作答即可'},
                         ensure_ascii=False, indent=2))
        return

    x0, y0, x1, y1, area = box
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    result = {'has_figure': True, 'index': index,
              'thumbnail': [x0, y0, x1, y1], 'area': area,
              'center': [cx, cy]}

    if args.detect:
        skipped = []
        if args.log and index is not None:
            p = Path(args.log)
            p.parent.mkdir(parents=True, exist_ok=True)
            recs = []
            if p.exists():
                recs = [json.loads(l) for l in p.read_text(encoding='utf-8').splitlines()
                        if l.strip()]
            # --unskip removes this question: a text-only model that later reads
            # the image (or the user answering by hand) must be able to clear the
            # record, otherwise the skip list drifts out of sync with reality.
            recs = [r for r in recs if r.get('index') != index]
            if not args.unskip:
                recs.append({'index': index, 'reason': '题干含图片',
                             'ts': int(time.time())})
            p.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in recs),
                         encoding='utf-8')
            skipped = [r['index'] for r in recs]
        result['action'] = 'skip'
        result['skipped'] = skipped
        result['hint'] = ('纯文本模型：跳过此题，不要作答；全部答完后告知用户这些题号，'
                          '并且即使开了自动交卷也不要交卷')
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    # --- capture the full-size image ---
    # The thumbnail is an ImageSpan inside a custom-drawn stem: the control tree
    # exposes no node for it at all, and its hit area is exactly the picture's
    # pixels. Measured on the A4 question: dead 16px to the left of the box,
    # dead on the text, dead on the blank space right of it — only inside works.
    # So if the centre misses, try other points inside the box before giving up.
    candidates = [(cx, cy),
                  (x0 + (x1 - x0) // 3, y0 + (y1 - y0) // 2),
                  (x0 + 2 * (x1 - x0) // 3, y0 + (y1 - y0) // 2),
                  (x0 + (x1 - x0) // 2, y0 + (y1 - y0) // 3)]
    full = screenshot(d)
    opened = False
    hits = []
    for px, py in candidates:
        if dev.read_progress(d) is None:      # already inside the viewer
            opened = True
            break
        _click(d, px, py)
        hits.append([px, py])
        for _ in range(5):
            time.sleep(0.5)
            if dev.read_progress(d) is None:
                full = screenshot(d)
                opened = not detect.is_quiz_page(full, detect._ocr(full))
                break
        if opened:
            break
    result['tapped_points'] = hits
    if not opened:
        result['opened'] = False
        result['hint'] = ('点了缩略图但没进入大图（可能坐标偏了）。'
                          '可用 tap 手动点，或把缩略图位置报给用户。')
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    out = Path(args.save)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.raw:
        trimmed, cropped, crop_note = full, False, '--raw 指定保留整屏'
    else:
        trimmed, cropped, crop_note = _trim_figure(full)
    trimmed.save(out)
    back = _figure_back(d)
    time.sleep(args.delay)
    after = dev.read_progress(d)

    result.update({
        'opened': True,
        'image': str(out),
        'image_size': list(trimmed.size),
        'screen_size': list(full.size),
        # If cropping failed the saved file is the whole screen; say so instead of
        # handing the model a 1920x1080 blank-margin canvas and calling it an image.
        'cropped': cropped,
        'crop_note': crop_note,
        'back': back,
        'back_to_question': bool(after),
        'progress': after,
        'hint': '把这张图连同题干一起判断；答完这题再翻页',
    })
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_card(args):
    """Read the answer card: which questions are right / wrong / blank.

    ---------------------------------------------------------------- 中文说明
    ⚠️ 内置的颜色是**人卫 App 的实测值**（见 platforms/人卫.md），只作**示例**。
    **入口位置没有任何默认值**——各平台差别极大（右上角/底部工具栏/菜单里/根本没有），
    本命令不会去猜。换平台不要改这个文件，改用 `--profile` 传一份 JSON：

        {
          "platform": "某平台",
          "entry_icon": [1884, 82],          // 打开答题卡的图标坐标（必填，来自 ui）
          "entry_markers": ["题目列表"],      // 出现这些字说明已经打开了
          "tolerance": 40,                    // 颜色容差
          "colors": {                         // 每种状态的参考 RGB，可多给几个
            "right":    [[93,195,136]],
            "wrong":    [[232,115,74]],
            "answered": [[91,141,239]],
            "blank":    [[204,204,204]]
          }
        }

    不知道颜色就先用 `card --dump-colors` 把每格的 RGB 打出来，对着截图判断。
    ----------------------------------------------------------------
    """
    profile = _load_profile(args.profile) if args.profile else None
    markers = profile['entry_markers'] if profile else CARD_MARKERS
    # Where the entry lives is a per-platform fact, never a default. Only two
    # sources are trusted: an explicit profile, or an explicit --icon-x/--icon-y
    # that the caller got from `ui`. No guessing at (1884,82)-style corners —
    # some apps put it bottom-left, some in a menu, some have no card at all.
    if profile:
        entry = tuple(profile['entry_icon'])
    elif args.icon_x is not None and args.icon_y is not None:
        entry = (args.icon_x, args.icon_y)
    else:
        entry = None

    _, _, d = get_device(args.vmindex)
    img = screenshot(d)
    text = ' '.join(b['text'] for b in detect._ocr(img))
    if not any(k in text for k in markers):
        if entry is None:
            raise RuntimeError(
                '当前不在答题卡界面，且没有指定入口位置。\n'
                '答题卡按钮的位置各平台完全不同（右上角 / 底部工具栏 / 菜单里），\n'
                '也可能这个平台根本没有答题卡，所以本工具不会去猜坐标。\n\n'
                '按顺序做：\n'
                '  1) `answer.py ui`            找到可点控件，判断哪个是答题卡入口\n'
                '  2) `answer.py tap --x .. --y ..`  点开并确认出现题号网格\n'
                '  3) 重新执行本命令（已在答题卡时会直接解析）\n'
                '或者用 --icon-x/--icon-y 指定坐标，或写 profile（推荐，可复用）。')
        _click(d, entry[0], entry[1])
        time.sleep(args.delay)
        img = screenshot(d)
        text = ' '.join(b['text'] for b in detect._ocr(img))
        if not any(k in text for k in markers):
            raise RuntimeError(
                f'点了 ({entry[0]},{entry[1]}) 但没有出现答题卡，界面里没有 '
                + ' / '.join(markers) + ' 这些字样。'
                '换一个候选，或用 `ui` 重新确认入口；也可能这个平台没有答题卡。')

    # Numbering only starts at 1 if the grid is at the top. A card reopens where
    # it was left (and may already be open), so always scroll up first. A 100
    # question card is ~20 rows ≈ 2500px, and one swipe moves ~600px, so keep
    # swiping until the first row really is question 1 (measured: 3 swipes left
    # 23 cells, 6 swipes left 75 — must be enough to reach the top, not a guess).
    if not args.dump_colors:
        for _ in range(10):
            _swipe(d, 960, 280, 960, 940, 0.2)
            time.sleep(0.22)
        img = screenshot(d)
        probe = _number_cells(_find_card_cells(img), detect._ocr(img), 1)
        if probe and probe[0].get('index', 1) > 1:
            # still not at the top: nudge further and take a second look
            for _ in range(6):
                _swipe(d, 960, 280, 960, 940, 0.2)
                time.sleep(0.22)
            img = screenshot(d)

    raw_cells = _find_card_cells(img)
    if not raw_cells:
        raise RuntimeError('没找到题号方块；把截图存下来看看（--keep）。')

    if args.dump_colors:
        print(json.dumps({
            'mode': 'dump-colors',
            'hint': '对截图判断每格该算哪种状态，再把 RGB 写进 profile.colors',
            'cells': [{'center': c['center'], 'rgb': c['rgb']} for c in raw_cells],
            'distinct': sorted({tuple(c['rgb']) for c in raw_cells}),
        }, ensure_ascii=False, indent=2))
        if args.keep:
            img.save(args.keep)
        return

    for c in raw_cells:
        # White inside = nothing selected, regardless of profile (profiles usually
        # only list the pale grey used by other apps, so white would come back
        # 'unknown' and hide exactly the empty questions we care about).
        if c.get('hollow') or min(c['rgb']) > 245:
            c['status'] = 'blank'
        else:
            c['status'] = (_classify_by_profile(c['rgb'], profile['colors'],
                                                profile['tolerance'])
                           if profile else _classify_block(c['rgb']))

    raw_cells = _fill_grid(raw_cells)
    cells = _number_cells(raw_cells, detect._ocr(img), 1)

    # A card is a scrolling grid: one screen holds ~30 questions, so sweep until
    # the numbers stop growing. Each sweep is numbered from the last collected
    # number, because a scrolled screen no longer starts at 1.
    collected = {c['index']: c for c in cells}
    sweeps = 1
    while args.scroll and sweeps < args.max_sweeps:
        before = len(collected)
        start = max(collected) + 1
        _swipe(d, 960, 800, 960, 260, 0.25)
        time.sleep(args.delay)
        img = screenshot(d)
        got = _find_card_cells(img)
        for c in got:
            if c.get('hollow') or min(c['rgb']) > 245:
                c['status'] = 'blank'
            else:
                c['status'] = (_classify_by_profile(c['rgb'], profile['colors'],
                                                    profile['tolerance'])
                               if profile else _classify_block(c['rgb']))
        got = _number_cells(_fill_grid(got), detect._ocr(img), start)
        for c in got:
            collected.setdefault(c['index'], c)
        sweeps += 1
        if len(collected) == before:
            break
    cells = [collected[k] for k in sorted(collected)]

    by = {'right': [], 'wrong': [], 'blank': [], 'answered': [], 'unknown': []}
    for c in cells:
        by[c['status']].append(c['index'])
    # Inferred cells are reconstructed from the grid, not seen; a row cut off by
    # scrolling also looks "missing", so they must be reported apart from real.
    inferred = [c['index'] for c in cells if c.get('inferred')]

    if args.keep:
        img.save(args.keep)

    out = {
        'total_cells': len(cells),
        'counts': {k: len(v) for k, v in by.items() if v},
        'wrong': by['wrong'],
        'blank': by['blank'],
        'inferred_blank': inferred,
        'answered_unmarked': by['answered'],
        'unknown': by['unknown'],
        'cells': [{'index': c['index'], 'status': c['status'],
                   'center': c['center'], 'rgb': c['rgb']} for c in cells],
        'screenshot': args.keep,
    }

    if args.jump and args.jump != 'no':
        target = None
        if args.jump == 'first-wrong' and by['wrong']:
            target = by['wrong'][0]
        elif args.jump == 'first-blank' and by['blank']:
            target = by['blank'][0]
        elif args.jump.isdigit():
            target = int(args.jump)
        if target:
            cell = next((c for c in cells if c['index'] == target), None)
            if cell:
                _click(d, cell['center'][0], cell['center'][1])
                time.sleep(args.delay)
                out['jumped_to'] = target
                out['progress_after'] = dev.read_progress(d)
        elif not by['wrong'] and not by['blank']:
            out['jump_note'] = '没有错题/空题可跳'

    print(json.dumps(out, ensure_ascii=False, indent=2))


GUESS_STATE = Path.home() / '.shuikekuaida_last_guess.json'


def _multi_upper(n):
    """Upper bound for how many options to pick in a multi-choice question.

    Never equals n (selecting everything is never the right answer and makes the
    pattern trivial to spot) — except with only two options, where "pick 2" is the
    sole way to answer at all. Measured bug this replaces: 3 options returned 3.
      n=2 → 2   n=3 → 2   n=4 → 3   n=5 → 4   n=6 → 4
    """
    if n <= 2:
        return n
    if n >= 5:
        return min(n - 1, 4)
    return n - 1


def _norm_text(t):
    """Normalize a stem/option for cross-paper matching.

    Second attempts reshuffle question AND option order, so neither index nor
    letter may be trusted — only the text. Strip whitespace/punctuation and a
    leading question number so OCR noise and "1." vs "1、" do not break matches.
    """
    t = (t or '').strip()
    t = re.sub(r'[\s\u3000]+', '', t)
    t = re.sub(r'[，,。.、；;：:（）()【】\[\]…—\-·“”"‘’\']', '', t)
    t = re.sub(r'^\d+[\.、．]', '', t)
    return t


def _load_bank(path):
    """Read a question bank in either the .txt or .jsonl format that `record` writes."""
    p = Path(path)
    if not p.exists():
        raise RuntimeError(f'题库不存在: {p}')
    if p.suffix.lower() in ('.jsonl', '.json'):
        out = []
        for l in p.read_text(encoding='utf-8').splitlines():
            if l.strip():
                r = json.loads(l)
                out.append({'index': r.get('index'), 'kind': r.get('kind') or '',
                            'stem': r.get('stem') or '',
                            'options': r.get('options') or [],
                            'answer_letters': r.get('answer_letters') or [],
                            'answer_text': r.get('answer_text') or ''})
        return out
    # txt: "#1  [单选] / 题干：... / A. ... / 答案：B  text / ----"
    out, cur = [], None
    for raw in p.read_text(encoding='utf-8').splitlines():
        line = raw.rstrip()
        if not line.strip() or set(line.strip()) <= set('-—= '):
            continue
        m = re.match(r'^#\s*(\d+)\s*(?:\[([^\]]+)\])?', line)
        if m:
            cur = {'index': int(m.group(1)), 'kind': (m.group(2) or '').strip(),
                   'stem': '', 'options': [], 'answer_letters': [], 'answer_text': ''}
            out.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith('题干：') or line.startswith('题干:'):
            cur['stem'] = line.split('：', 1)[1] if '：' in line else line.split(':', 1)[1]
            continue
        m = re.match(r'^\s*([A-E])[\.、．]\s*(.*)$', line)
        if m:
            cur['options'].append({'letter': m.group(1), 'text': m.group(2).strip()})
            continue
        if line.strip().startswith('[含图]'):
            cur['figure'] = line.split(']', 1)[-1].strip()
            continue
        m = re.match(r'^\s*答案[：:]\s*(.*)$', line)
        if m:
            body = m.group(1).strip()
            # 字母段必须与正文由空白隔开：原来 [A-Ea-e、,，\s]* 会把正文的
            # 前导 "A3，A11同等表达" 吃成第二个 A（第 15 条就是这么错的）。
            mm = re.match(r'^([A-E](?:[、,，]?[A-E])*)\s+(.+)$', body)
            if mm:
                cur['answer_letters'] = [c for c in dict.fromkeys(mm.group(1)) if c.isalpha()]
                cur['answer_text'] = mm.group(2).strip()
            elif re.fullmatch(r'[A-E](?:[、,，]?[A-E])*', body):
                cur['answer_letters'] = [c for c in dict.fromkeys(body) if c.isalpha()]
                cur['answer_text'] = ''
            else:
                cur['answer_text'] = body
    return out


def _text_sim(a, b):
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def _match_bank(bank, stem, opts):
    """Best bank entry for the current page: option contents 75% + stem 25%."""
    ns = _norm_text(stem)
    cur = [_norm_text(o['text']) for o in opts if o.get('text')]
    best = None
    for e in bank:
        bo = [_norm_text(o['text']) for o in e['options'] if o.get('text')]
        if cur and bo:
            osim = sum(max(_text_sim(c, b) for b in bo) for c in cur) / len(cur)
        else:
            osim = 0.0
        ssim = _text_sim(ns, _norm_text(e['stem'])) if ns and e.get('stem') else 0.0
        score = osim * 0.75 + ssim * 0.25
        if best is None or score > best[0]:
            best = (score, ssim, osim, e)
    return best


def cmd_bank(args):
    """题库答题：按「内容」找答案并映射到当前页面选项字母。

    第二次/之后的作答，题序和选项顺序都会变 —— 字母（题库里的 B）和题号都不能用。
    本命令拿当前页题干+选项去题库里找最像的一条，再取题库的 answer_text
    （选项内容），在当前页选项里按文本找到它现在的位置，输出当前页字母。

    用法：bank --file 题库.txt  → 得到 answer_letters → now --answer <letters>
    """
    bank = _load_bank(args.file)
    if not bank:
        raise RuntimeError(f'题库为空: {args.file}')

    _, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page; open a question first.')

    ocr_blocks = detect._ocr(img)
    cells = detect.locate_options(img, expected_count=args.count, blocks=ocr_blocks)
    buttons = dev.locate_choice_buttons(d)
    opts = detect.merge_options(cells, buttons) if buttons else cells

    stem_blocks = detect.find_stem_blocks(ocr_blocks)
    stem = ' '.join(b.get('text', '') for b in stem_blocks)
    if not stem:
        stem = ' '.join((o.get('text') or '') for o in opts)  # fallback: 题干常被截断

    hit = _match_bank(bank, stem, opts)
    if not hit:
        print(json.dumps({'matched': False, 'reason': '题库中没有可比较的条目'},
                         ensure_ascii=False, indent=2))
        return
    score, ssim, osim, e = hit
    res = {'file': str(args.file), 'entries': len(bank),
           'matched': score >= args.min_score,
           'bank_index': e['index'], 'kind': e.get('kind'),
           'score': round(score, 3), 'stem_sim': round(ssim, 3),
           'options_sim': round(osim, 3),
           'bank_answer_text': e.get('answer_text'),
           'bank_letters': e.get('answer_letters'),
           'page_options': [{'letter': o['letter'], 'text': (o.get('text') or '')[:60]}
                            for o in opts]}

    if (e.get('kind') or '').strip() == '判断' or re.fullmatch(r'(正确|错误)', (e.get('answer_text') or '').strip()):
        want = (e.get('answer_text') or '').strip()
        page_has_judge = any((o.get('text') or '').strip() in ('正确', '错误') for o in opts) or \
                         any('正确' in (o.get('text') or '') or '错误' in (o.get('text') or '') for o in opts)
        if page_has_judge:
            res['judge'] = want
            res['action'] = {'kind': 'judge', 'value': 'correct' if want == '正确' else 'wrong'}
        else:
            res['judge'] = want
    else:
        texts = [t.strip() for t in re.split(r'\s*/\s*', e.get('answer_text') or '') if t.strip()]
        mapped, missed = [], []
        for t in texts:
            nt = _norm_text(t)
            cand = [(_text_sim(nt, _norm_text(o.get('text') or '')), o) for o in opts if o.get('text')]
            cand.sort(key=lambda x: -x[0])
            if cand and cand[0][0] >= 0.6:
                mapped.append({'letter': cand[0][1]['letter'],
                               'text': (cand[0][1].get('text') or '')[:60],
                               'sim': round(cand[0][0], 3)})
            else:
                missed.append(t)
        res['mapped'] = mapped
        res['missed'] = missed
        res['answer_letters'] = [m['letter'] for m in mapped]

    res['hint'] = ('按 answer_letters 作答（当前页字母，不是 bank_letters）'
                   if res.get('answer_letters') else
                   ('判断题见 judge/action' if res.get('judge') else
                    '未能映射到当前页选项，检查 page_options 与 bank_answer_text'))
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_guess(args):
    """蒙题：随机选，但不要形成规律。

    Reads nothing from the knowledge base or the network — this is the "I have no
    idea, just don't leave it blank" mode. Still has to be *right* about the type:
    picking one letter on a multi-answer question scores zero, so the type comes
    from the on-screen tag (overridable with --type).

    Anti-pattern rule: the pick must differ from the previous question's pick,
    otherwise a run of 100 questions degenerates into "B B B B …". For judge
    questions only two answers exist, so an immediate repeat is unavoidable and
    allowed.
    """
    import random
    _, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page; open a question first.')

    qtype = args.type or detect.detect_type(img, blocks)['type']
    progress = dev.read_progress(d)
    index = progress[0] if progress else None

    prev = None
    try:
        prev = json.loads(GUESS_STATE.read_text(encoding='utf-8'))
    except Exception:
        pass

    result = {'serial': serial, 'index': index, 'type': qtype,
              'previous_pick': (prev or {}).get('pick')}

    if qtype == 'judge':
        pick = random.choice(['正确', '错误'])
        # Two options only: repeating is unavoidable, so it is not blocked.
        result['pick'] = pick
        result['tap'] = tap_judge(d, img, pick == '正确', args.flip, blocks)
        chosen = [pick]
    else:
        cells, source = _option_cells(d, img, blocks, args.count)
        n = len(cells)
        if n < 2:
            raise RuntimeError(f'只找到 {n} 个选项，无法蒙。先 inspect 看看页面。')
        upper = _multi_upper(n) if qtype == 'multi' else 1
        lower = 2 if qtype == 'multi' else 1
        previous = (prev or {}).get('pick') or []
        chosen_idx = None
        trial = []
        for _ in range(20):
            k = random.randint(lower, upper)
            trial = sorted(random.sample(range(n), k))
            if [chr(65 + i) for i in trial] != previous:
                chosen_idx = trial
                break
        if chosen_idx is None:                 # every try matched the last pick
            chosen_idx = trial
        letters = [chr(65 + i) for i in chosen_idx]
        result.update({'pick': letters, 'option_count': n,
                       'options_source': source})
        result['tap'] = tap_single_or_multi(d, img, letters, n, blocks)
        chosen = letters

    try:
        GUESS_STATE.write_text(json.dumps(
            {'index': index, 'pick': chosen, 'ts': int(time.time())},
            ensure_ascii=False), encoding='utf-8')
    except Exception:
        pass

    if getattr(args, 'next', False):
        time.sleep(0.3)
        moved, cur = _progress_moved(d, progress, wait=0.8)
        if moved:
            result['next'] = {'ok': True, 'method': 'auto', 'to': cur}
        else:
            result['next'] = advance(d, 'next', getattr(args, 'delay', 1.2))
        result['progress'] = dev.read_progress(d)

    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_scan(args):
    """Walk the paper and stop at the first question with nothing selected.

    Only reports — it never answers. Intended for repairing questions left blank
    by a failed click or an interrupted run.
    """
    root, serial, d = get_device(args.vmindex)
    start = dev.read_progress(d)
    if not start:
        print(json.dumps({'error': 'progress not readable (not on a quiz page?)'},
                         ensure_ascii=False))
        sys.exit(1)
    total = start[1]
    page = start[0]

    # Optionally rewind to Q1 so nothing before the cursor is skipped.
    if args.rewind:
        for _ in range(total + 2):
            p = dev.read_progress(d)
            if p and p[0] <= 1:
                page = 1
                break
            if dev.click_button(d, ('上一题',)).get('via') == 'none':
                break
            time.sleep(0.35)
        page = (dev.read_progress(d) or (page, total))[0]

    scanned = 0
    limit = args.limit
    while scanned < limit and scanned < total + 1:
        img = screenshot(d)
        blocks = detect._ocr(img)
        if not detect.is_quiz_page(img, blocks):
            print(json.dumps({'error': 'left the quiz page', 'at': page,
                              'scanned': scanned}, ensure_ascii=False))
            return
        answered, sel, via = question_state(d, img, blocks)
        if not answered:
            cells = detect.locate_options(img, expected_count=6, blocks=blocks)
            buttons = dev.locate_choice_buttons(d)
            if buttons:
                for b in buttons:
                    i = ord(b['letter']) - 65
                    b['text'] = cells[i]['text'] if i < len(cells) else ''
                shown = buttons
            else:
                shown = cells
            print(json.dumps({
                'found_unanswered': True,
                'progress': dev.read_progress(d),
                'scanned': scanned,
                'detected_via': via,
                'type': detect.detect_type(img, blocks),
                'screen_text': [b['text'] for b in blocks],
                'options': shown,
                'judge_icons': detect.detect_judge_icons(img),
            }, ensure_ascii=False, indent=2))
            return
        scanned += 1
        if dev.click_button(d, ('下一题',)).get('via') == 'none':
            break
        time.sleep(0.35)
        newp = dev.read_progress(d)
        if not newp or newp[0] == page:
            break
        page = newp[0]
    note = ('stopped at --limit {0}: range beyond it was NOT checked'.format(limit)
            if scanned >= limit else
            'no blank question found in the scanned range')
    print(json.dumps({
        'found_unanswered': False,
        'scanned': scanned,
        'progress': dev.read_progress(d),
        'note': note,
    }, ensure_ascii=False, indent=2))


NAV_KEY = {'next': 22, 'prev': 21}      # KEYCODE_DPAD_RIGHT / DPAD_LEFT
NAV_SWIPE = {'next': (1700, 540, 300, 540),   # finger moves left  -> next page
             'prev': (300, 540, 1700, 540)}   # finger moves right -> previous page
NAV_TEXT = {'next': ('下一题', '下一页', '下一'), 'prev': ('上一题', '上一页', '上一')}


def _progress_moved(d, before, wait=0.0):
    """Did the question number change? Optionally keep polling for `wait` seconds.

    A fixed sleep-then-check is unreliable: page-turn animation plus view pager
    settle time varies, so a change that lands 1.2s later was read as a failure —
    that is how `goto 1` reported "all mechanisms failed" while the tap had in
    fact worked. Polling costs one dump per tick (cheap) and removes the guess.
    """
    deadline = time.time() + wait
    while True:
        now = dev.read_progress(d)
        if before and now and now[0] != before[0]:
            return True, now
        if time.time() >= deadline:
            return False, now
        time.sleep(0.3)


def _screen_fp(d):
    """Textual fingerprint of the screen, for apps that print no question number.

    Plenty of quiz apps show only 上一题/下一题, so read_progress returns None and
    a question-number check can never succeed. Comparing the OCR text is the only
    available proof that the tap did something. Watermarks are stripped first,
    otherwise a blinking timestamp would make every screen look different.
    """
    try:
        blocks = detect.strip_watermarks(detect._ocr(screenshot(d)))
        return hash(' | '.join(b['text'] for b in blocks)) if blocks else None
    except Exception:
        return None


def advance(d, direction='next', delay=0.8, allow=('button', 'swipe', 'key')):
    """Move one question, however this app happens to do it.

    Three patterns exist and a single skill must cover all of them:
      * a 下一题 button (人卫, most apps);
      * nothing at all — picking an option auto-advances (that case is handled
        by the caller checking progress first, before calling this);
      * swipe / arrow key only (some apps wire 左滑 to next, or listen for the
        Android DPAD keys).

    Confirmation: by question number when the app shows one, otherwise by screen
    text changing. Without the fallback every app that hides its progress would
    report "navigation failed" forever even though the tap worked.
    """
    before = dev.read_progress(d)
    fp = _screen_fp(d) if before is None else None
    tried = []
    for method in allow:
        if method == 'button':
            hit = dev.click_button(d, NAV_TEXT[direction])
            tried.append({'method': 'button', 'via': hit.get('via')})
            if hit.get('via') == 'none':
                continue
        elif method == 'swipe':
            x1, y1, x2, y2 = NAV_SWIPE[direction]
            _swipe(d, x1, y1, x2, y2, 0.15)
            tried.append({'method': 'swipe'})
        else:
            d.shell(f'input keyevent {NAV_KEY[direction]}')
            dev.invalidate_tree()
            tried.append({'method': 'keyevent'})
        time.sleep(min(delay, 0.4))
        if before is not None:
            moved, after = _progress_moved(d, before, wait=max(delay, 1.2))
            via = 'progress'
        else:
            new_fp = _screen_fp(d)
            moved = bool(fp is not None and new_fp is not None and new_fp != fp)
            after, via = None, 'screen'
        if moved:
            return {'ok': True, 'method': method, 'from': before, 'to': after,
                    'verified_by': via, 'tried': tried}
    after = dev.read_progress(d)
    return {'ok': False, 'method': None, 'from': before, 'to': after,
            'tried': tried,
            'hint': 'all mechanisms failed to change the screen; '
                    'ask the user which gesture this app uses'}


def cmd_nav(args):
    """Explicit one-step navigation (useful when the app has no on-screen button)."""
    _, _, d = get_device(args.vmindex)
    allow = args.allow.split(',') if args.allow else ('button', 'swipe', 'key')
    print(json.dumps(advance(d, args.dir, args.delay, allow), ensure_ascii=False, indent=2))


def cmd_now(args):
    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect._ocr(img)
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page (no 交卷/下一题/进度). '
                           'Open a question first, then retry.')
    qtype = args.type or detect.detect_type(img, blocks)['type']
    action = parse_answer(args.answer, qtype)
    progress_before = dev.read_progress(d)
    result = {
        'serial': serial, 'detected_type': qtype,
        'answer': args.answer, 'action': action,
    }
    if qtype == 'judge':
        result['tap'] = tap_judge(d, img, action['value'] == 'correct', args.flip, blocks)
    else:
        result['tap'] = tap_single_or_multi(d, img, action['letters'], args.count, blocks)
    # Optionally advance in the same process: saves a whole reconnect + startup
    # cycle per question when driving a long list one item at a time.
    if getattr(args, 'next', False):
        time.sleep(0.3)
        # Pattern A: the app advances by itself once an option is chosen. Tapping
        # "下一题" here would skip a question, so check the number first.
        moved, cur = _progress_moved(d, progress_before, wait=0.8)
        if moved:
            result['next'] = {'ok': True, 'method': 'auto', 'to': cur}
            result['progress'] = cur
        else:
            result['next'] = advance(d, 'next', getattr(args, 'delay', 1.2))
            result['progress'] = dev.read_progress(d)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_batch(args):
    answers = [ln.strip() for ln in Path(args.file).read_text(encoding='utf-8').splitlines()]
    _, serial, d = get_device(args.vmindex)
    print(f'batch: {len(answers)} answers, serial={serial}', file=sys.stderr)
    for i, ans in enumerate(answers):
        if not ans or ans.startswith('#'):
            print(f'[{i+1}] skip (no next-page advance)', file=sys.stderr)
            continue
        img = screenshot(d)
        blocks = detect._ocr(img)
        if not detect.is_quiz_page(img, blocks):
            raise RuntimeError(f'[{i+1}] not on a quiz page; stop batch. '
                               'Open the question list and start from a question.')
        qtype = args.type or detect.detect_type(img, blocks)['type']
        action = parse_answer(ans, qtype)
        if qtype == 'judge':
            info = tap_judge(d, img, action['value'] == 'correct', args.flip, blocks)
        else:
            info = tap_single_or_multi(d, img, action['letters'], args.count, blocks)
        print(f'[{i+1}] {qtype} {ans} -> {info}', file=sys.stderr)
        if i < len(answers) - 1:
            # Next button: accessibility tree first (exact bounds, no OCR),
            # then OCR text, then explicit coordinates.
            hit = dev.click_button(d, ('下一题',))
            if hit['via'] == 'none':
                img = screenshot(d)
                blocks = detect._ocr(img)
                btn = detect.find_button(blocks, ('下一题',))
                if btn:
                    _click(d, int(btn['center_x']), int(btn['center_y']))
                elif args.next_x is not None:
                    _click(d, args.next_x, args.next_y)
                else:
                    raise RuntimeError('Next button not found; pass --next-x/--next-y')
            time.sleep(args.delay)
    if args.submit:
        print('batch done, submitting (user opted in)...', file=sys.stderr)
        cmd_submit(argparse.Namespace(
            vmindex=args.vmindex, delay=args.delay, after=None))
    else:
        print('batch done (not submitted; submit=false)', file=sys.stderr)


SERIES_STATE = Path.home() / '.shuikekuaida_series.json'


def _series_load():
    try:
        st = json.loads(SERIES_STATE.read_text(encoding='utf-8'))
    except Exception:
        return {'names': [], 'done': 0, 'current': None}
    if isinstance(st.get('done'), list):          # 旧格式兼容（按名字 → 序号）
        st['done'] = len(st['done'])
    st.setdefault('done', 0)
    st.setdefault('current', None)
    return st


def _series_save(st):
    SERIES_STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding='utf-8')


def _flat(t):
    return re.sub(r'\s+', '', t or '')


def _series_find_text(d, blocks, needle):
    """当前屏找文本（tree 文本优先、OCR 兜底）→ 可点坐标。"""
    n = _flat(needle)
    if not n:
        return None
    try:
        root = ET.fromstring(dev.inspect_tree(d))
        for node in root.iter('node'):
            t = _flat((node.get('text') or '') + (node.get('content-desc') or ''))
            if n in t:
                m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', node.get('bounds', '') or '')
                if m:
                    x0, y0, x1, y1 = map(int, m.groups())
                    return {'x': (x0 + x1) // 2, 'y': (y0 + y1) // 2, 'via': 'tree'}
    except Exception:
        pass
    for b in blocks:
        if n in _flat(b['text']):
            return {'x': int(b['center_x']), 'y': int(b['center_y']), 'via': 'ocr'}
    return None


def _on_study_page(blocks):
    txt = ' '.join(b['text'] for b in blocks)
    return ('学习中心' in txt or '最近学习' in txt) and ('作业' in txt or '全部' in txt)


def _series_home(d):
    """回到「学习」页（底栏中间 layoutStudy / 否则 back）。"""
    bl = []
    for _ in range(6):
        img = screenshot(d)
        bl = detect.strip_watermarks(detect._ocr(img))
        if _on_study_page(bl):
            return True, bl
        acted = False
        try:
            root = ET.fromstring(dev.inspect_tree(d, refresh=True))
            for n in root.iter('node'):
                rid = n.get('resource-id') or ''
                if rid.endswith('layoutStudy') or rid.endswith('layoutHome'):
                    m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.get('bounds', '') or '')
                    if m:
                        x0, y0, x1, y1 = map(int, m.groups())
                        _click(d, (x0 + x1) // 2, (y0 + y1) // 2)
                        acted = True
                        break
        except Exception:
            pass
        if not acted:
            d.shell('input keyevent 4')
            dev.invalidate_tree()
        time.sleep(0.9)
    return False, bl


def _series_in_quiz(d):
    """在答题页：有题号进度（1/100 之类）。不能用 is_quiz_page（作业分析页误判 True）。"""
    return dev.read_progress(d) is not None


def _series_enter(d, name):
    """从学习页进入目标卷的答题页（人卫 2026-12-17 实测）。"""
    clicked = None
    for _ in range(6):
        if _series_in_quiz(d):
            return {'entered': True, 'via': 'already'}
        img = screenshot(d)
        bl = detect.strip_watermarks(detect._ocr(img))
        p = _series_find_text(d, bl, name)
        if p:
            _click(d, p['x'], p['y'])
            time.sleep(1.6)
            clicked = p
            break
        if not _on_study_page(bl):
            ok, _bl = _series_home(d)
            if ok:
                continue
            return {'entered': False, 'why': '不在学习页且回不去',
                    'screen': [b['text'][:16] for b in bl[:12]]}
        d.swipe(960, 820, 960, 300, 0.3)
        time.sleep(1.0)
    if not clicked:
        return {'entered': False, 'why': '学习页滚动 6 次也没找到卷名',
                'screen': [b['text'][:16] for b in bl[:12]]}

    if _series_in_quiz(d):
        return {'entered': True, 'via': 'name'}

    img = screenshot(d)
    bl = detect.strip_watermarks(detect._ocr(img))
    for kw in ('进入答题', '继续答题', '开始答题', '开始做题', '去答题'):
        q = _series_find_text(d, bl, kw)
        if not q:
            continue
        _click(d, q['x'], q['y'])
        time.sleep(1.6)
        if _series_in_quiz(d):
            return {'entered': True, 'via': kw}
    return {'entered': False, 'why': '点了卷名但未到答题页（已做过会进作业分析）',
            'screen': [b['text'][:16] for b in bl[:12]]}


def _series_submit(d):
    """自动交卷（确认弹窗全部点确定）；用 progress 判是否已离开答题页。"""
    hit = dev.click_button(d, ('交卷', '提交试卷'))
    if hit['via'] == 'none':
        return {'ok': False, 'why': '找不到交卷按钮'}
    time.sleep(1.6)
    for _ in range(2):
        if not _series_in_quiz(d):
            break
        btn = dev.click_button(d, ('确定', '确认', '是', '好的'))
        if btn['via'] == 'none':
            break
        time.sleep(1.6)
    ok = not _series_in_quiz(d)
    img = screenshot(d)
    bl = detect.strip_watermarks(detect._ocr(img))
    return {'ok': ok, 'screen': [b['text'][:16] for b in bl[:8]]}


def cmd_series(args):
    """多套卷子连刷（按队列序号推进；同名卷也能依次做）。

    --set "A,B" 设队列；--next 进 [done] 索引那套；--finish 交卷并 done+1、自动进下一套。
    """
    st = _series_load()
    if args.set:
        names = [x.strip() for x in re.split(r'[,，\n;]', args.set) if x.strip()]
        st = {'names': names, 'done': 0, 'current': None}
        _series_save(st)
        print(json.dumps({'ok': True, 'queue': names}, ensure_ascii=False))
        return
    if not st.get('names'):
        print(json.dumps({'ok': False, 'why': '队列为空；先 series --set "卷A,卷B"'},
                         ensure_ascii=False))
        return
    names = st['names']
    done = st.get('done', 0)
    remain = names[done:]
    if args.status:
        print(json.dumps({'queue': names, 'done': names[:done], 'remaining': remain,
                          'current': names[st['current']] if st.get('current') is not None
                          else None, 'done_count': done},
                         ensure_ascii=False))
        return

    _, _, d = get_device(args.vmindex)

    if args.finish:
        cur = st.get('current')
        if cur is None:
            print(json.dumps({'ok': False, 'why': '当前没有进行中的卷（先 --next）'},
                             ensure_ascii=False))
            return
        r = _series_submit(d)
        if not r['ok']:
            st['last_error'] = r
            _series_save(st)
            print(json.dumps({'ok': False, 'submit': r, 'current': names[cur]},
                             ensure_ascii=False))
            return
        st['done'] = cur + 1
        st['current'] = None
        _series_save(st)
        remain = names[st['done']:]
        if not remain:
            print(json.dumps({'ok': True, 'submitted': names[cur] if cur < len(names) else cur,
                              'all_done': True, 'done': names[:st['done']]},
                             ensure_ascii=False))
            return

    if _series_in_quiz(d):
        cur = st.get('current')
        if cur is not None and 0 <= cur < len(names) and cur >= done:
            print(json.dumps({'ok': True, 'phase': 'answering', 'current': names[cur],
                              'index': cur, 'remaining': remain,
                              'hint': '已在当前卷答题页；答完用 series --finish 交卷并进下一套'},
                             ensure_ascii=False))
            return
        print(json.dumps({'ok': True, 'phase': 'answering_unknown',
                          'why': '在答题页但 current 不在未完成队列',
                          'current': names[cur] if cur is not None else None,
                          'remaining': remain}, ensure_ascii=False))
        return

    ok, bl = _series_home(d)
    if not ok:
        print(json.dumps({'ok': False, 'why': '回不到学习页',
                          'screen': [b['text'][:16] for b in bl[:10]]},
                         ensure_ascii=False))
        return
    target_idx = st['done']
    if target_idx >= len(names):
        print(json.dumps({'ok': True, 'all_done': True, 'done': names}, ensure_ascii=False))
        return
    target = names[target_idx]
    r = _series_enter(d, target)
    if not r.get('entered'):
        print(json.dumps({'ok': False, 'target': target, 'index': target_idx, 'enter': r},
                         ensure_ascii=False))
        return
    st['current'] = target_idx
    _series_save(st)
    print(json.dumps({'ok': True, 'phase': 'answering', 'current': target,
                      'index': target_idx, 'remaining': remain,
                      'hint': '已进入答题页；答完用 series --finish 交卷并自动进下一套'},
                     ensure_ascii=False))


def cmd_goto_missing(args):
    """交卷 → 确认 → 漏答提示 → 确定 → App 自动跳到第一道未答题（不交卷）。

    人卫**非考试**答题界面的行为（用户 2026-12-15 告知）：
      点「交卷」→ 弹「是否交卷」→ 点确定 → 弹「还有 N 题未答」→ 点确定
      → 自动跳到第一道未答题（程序没有真的交卷）。

    与 goto 的区别：goto 逐题翻页（100→1 要 99 步，约 2 分钟），本命令弹两次窗直达。

    ⚠️ 前提：**已知存在未答题**（card 的 blank / inferred_blank 非空）。
       如果其实没有漏答，确认这一步会**真的交卷**。所以不要无条件调用。
    """
    _, _, d = get_device(args.vmindex)
    shot = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(shot))
    if not detect.is_quiz_page(shot, blocks):
        raise RuntimeError('Not on a quiz page; open a question first.')
    before = dev.read_progress(d)

    steps = []
    hit = dev.click_button(d, ('交卷', '提交试卷'))
    steps.append({'step': 'click_submit', 'hit': hit})
    if hit['via'] == 'none':
        raise RuntimeError('交卷按钮没找到（题目页底部应有「交卷」）')

    jumped = False
    for _ in range(3):
        time.sleep(args.delay)
        shot = screenshot(d)
        bl = detect.strip_watermarks(detect._ocr(shot))
        txt = ' '.join(b['text'] for b in bl)
        if any(k in txt for k in ('交卷成功', '已交卷', '考试结束', '成绩')):
            steps.append({'step': 'submitted_unexpected', 'text': txt[:110]})
            break
        if any(k in txt for k in ('未答', '未做', '漏答', '还有')):
            # 漏答提示：这一步的「确定」= 跳到第一道未答题，不会真交卷
            btn = dev.click_button(d, ('确定', '确认', '继续', '仍要交卷'))
            steps.append({'step': 'confirm_missing_dialog', 'text': txt[:90], 'btn': btn})
            jumped = btn['via'] != 'none'
            break
        if any(k in txt for k in ('确定交卷', '是否交卷', '确认交卷', '交卷吗', '提交试卷', '确认提交')):
            btn = dev.click_button(d, ('确定', '确认', '是'))
            steps.append({'step': 'confirm_submit_dialog', 'text': txt[:90], 'btn': btn})
            continue
        steps.append({'step': 'unknown_screen', 'text': txt[:90]})
        break

    time.sleep(args.delay)
    shot = screenshot(d)
    bl = detect.strip_watermarks(detect._ocr(shot))
    after = dev.read_progress(d)
    res = {'before': before, 'after': after, 'jumped': jumped,
           'is_quiz_page': detect.is_quiz_page(shot, bl), 'steps': steps}
    if after and after != before:
        res['index'] = after[0]
        res['hint'] = f'已定位到未答题 Q{after[0]}，inspect 看题目后作答'
    elif jumped:
        res['hint'] = '点了确定但题号没变：可能已跳到未答题但进度未刷新，或查看器/弹窗还在'
    else:
        res['hint'] = '未检测到漏答提示弹窗；若确实有漏答，手动看屏幕截图（--shot）'
    if args.shot:
        shot.save(args.shot)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_submit(args):
    """Click 交卷 and confirm the dialog. Only call when the user opted in."""
    _, _, d = get_device(args.vmindex)
    hit = dev.click_button(d, ('交卷', '提交试卷'))
    result = {'clicked': hit}
    if hit['via'] == 'none':
        raise RuntimeError('Submit button not found on screen.')
    time.sleep(args.delay + 1.0)
    # A confirmation dialog usually appears; confirm it via tree, then OCR.
    # Avoid single-character keys like '是' — they can match unrelated widgets.
    conf = dev.click_button(d, ('确认提交', '确定', '确认', '好的'))
    if conf['via'] != 'none':
        result['dialog'] = conf
        time.sleep(args.delay)
    if args.after:
        screenshot(d).save(args.after)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--vmindex', type=int, default=0)
    p.add_argument('--exam', action='store_true',
                   help='考试模式：完全不用 adb 截图，只用电脑系统截图 + 控件树')
    sub = p.add_subparsers(dest='cmd', required=True)

    ins = sub.add_parser('inspect')
    ins.add_argument('--count', type=int, default=6)
    ins.set_defaults(func=cmd_inspect)

    now = sub.add_parser('now')
    now.add_argument('--answer', required=True)
    now.add_argument('--type', choices=['single', 'multi', 'judge'])
    now.add_argument('--count', type=int, default=6)
    now.add_argument('--flip', action='store_true', help='swap correct/wrong for judge')
    now.add_argument('--next', action='store_true',
                     help='advance to the next question in the same run')
    now.add_argument('--delay', type=float, default=1.2,
                     help='wait after advancing when --next is used')
    now.set_defaults(func=cmd_now)

    bat = sub.add_parser('batch')
    bat.add_argument('--file', required=True)
    bat.add_argument('--type', choices=['single', 'multi', 'judge'])
    bat.add_argument('--count', type=int, default=6)
    bat.add_argument('--flip', action='store_true')
    bat.add_argument('--next-x', type=int)
    bat.add_argument('--next-y', type=int)
    bat.add_argument('--delay', type=float, default=1.0)
    bat.add_argument('--submit', action='store_true',
                     help='submit after the last question (only when user opted in)')
    bat.set_defaults(func=cmd_batch)

    cal = sub.add_parser('calibrate',
                         help='verify that clicks land where the control tree '
                              'says (report only, non-16:9 / portrait setups)')
    cal.add_argument('--tol', type=float, default=8,
                     help='max median offset in px to count as accurate')
    cal.set_defaults(func=cmd_calibrate)

    pr = sub.add_parser('probe',
                        help='tap the first question once and verify the tap stuck')
    pr.add_argument('--letter', default='A', help='option to probe (default A)')
    pr.add_argument('--count', type=int, default=6)
    pr.add_argument('--type', default=None)
    pr.add_argument('--flip', action='store_true', help='judge: headers swapped')
    pr.add_argument('--delay', type=float, default=0.5)
    pr.add_argument('--keep', default=None, help='save post-tap screenshot here')
    pr.set_defaults(func=cmd_probe)

    rec = sub.add_parser('record',
                         help='append current question to a bank (txt/pdf)')
    rec.add_argument('--out', required=True, help='bank.txt / bank.pdf')
    rec.add_argument('--mode', choices=('txt', 'pdf'), default='txt')
    rec.add_argument('--answer', default='', help='letters just answered, e.g. A or AB')
    rec.add_argument('--count', type=int, default=6)
    rec.add_argument('--type', default=None)
    rec.add_argument('--figure', default=None,
                     help='这道题的大图路径（figure --save 存下来的），PDF 会附一页')
    rec.add_argument('--build', action='store_true', help='merge collected pages into PDF')
    rec.set_defaults(func=cmd_record)

    ui = sub.add_parser('ui',
                        help='dump clickable widgets + text so the model can route')
    ui.set_defaults(func=cmd_ui)

    tp = sub.add_parser('tap', help='tap raw coordinates, then report the screen')
    tp.add_argument('--x', type=int, required=True)
    tp.add_argument('--y', type=int, required=True)
    tp.add_argument('--delay', type=float, default=1.0)
    tp.set_defaults(func=cmd_tap)

    lt = sub.add_parser('lint', help='audit a recorded bank for defects')
    lt.add_argument('--out', required=True, help='bank.jsonl / bank.txt / bank.pdf')
    lt.add_argument('--limit', type=int, default=40)
    lt.set_defaults(func=cmd_lint)

    gs = sub.add_parser('guess',
                        help='蒙题：按题型随机选，避开与上一题相同的组合')
    gs.add_argument('--type', default=None, help='single|multi|judge 强制题型')
    gs.add_argument('--count', type=int, default=6)
    gs.add_argument('--flip', action='store_true')
    gs.add_argument('--next', action='store_true', help='答完立刻翻页')
    gs.add_argument('--delay', type=float, default=1.2)
    gs.set_defaults(func=cmd_guess)

    bk = sub.add_parser('bank',
                        help='按内容从题库匹配当前题，输出当前页的答案字母')
    bk.add_argument('--file', required=True,
                    help='题库 .txt 或 .jsonl（record 保存的格式）')
    bk.add_argument('--min-score', type=float, default=0.55)
    bk.add_argument('--count', type=int, default=6)
    bk.set_defaults(func=cmd_bank)

    fig = sub.add_parser('figure',
                         help='题干内嵌图片：检测 / 点开大图 / 返回题干')
    fig.add_argument('--detect', action='store_true',
                     help='只判断有没有图（纯文本模型用），不做任何点击')
    fig.add_argument('--save', default=None, help='大图保存路径（多模态模型用）')
    fig.add_argument('--log', default=None,
                     help='跳过记录 jsonl（配 --detect，用于最后汇报）')
    fig.add_argument('--unskip', action='store_true',
                     help='从跳过记录里移除本题（后来答了这题时用）')
    fig.add_argument('--raw', action='store_true',
                     help='保存整屏原图（默认裁剪白边并放大）')
    fig.add_argument('--delay', type=float, default=1.5)
    fig.set_defaults(func=cmd_figure)

    cd = sub.add_parser('card',
                        help='read the answer card: right/wrong/blank per question')
    cd.add_argument('--jump', default='no',
                    help='first-wrong | first-blank | 题号 | no')
    cd.add_argument('--icon-x', type=int, default=None,
                    help='答题卡入口的 x 坐标（来自 ui；不填则要求已在答题卡或给 profile）')
    cd.add_argument('--icon-y', type=int, default=None)
    cd.add_argument('--delay', type=float, default=1.2)
    cd.add_argument('--scroll', action='store_true',
                    help='swipe through the whole card (more than one screen)')
    cd.add_argument('--max-sweeps', type=int, default=12)
    cd.add_argument('--keep', default=None, help='save the card screenshot')
    cd.add_argument('--profile', default=None,
                    help='platform profile JSON (entry icon / colours / markers)')
    cd.add_argument('--dump-colors', action='store_true',
                    help='print each cell RGB so you can build a profile')
    cd.set_defaults(func=cmd_card)

    sc = sub.add_parser('scan',
                        help='walk the paper, stop at the first BLANK question '
                             '(report only, never answers)')
    sc.add_argument('--rewind', action='store_true',
                    help='go back to Q1 first so earlier blanks are not skipped')
    sc.add_argument('--limit', type=int, default=200,
                    help='max questions to walk before giving up')
    sc.set_defaults(func=cmd_scan)

    sr = sub.add_parser('series',
                        help='多套卷子连刷：--set 队列、--next 进入下一套、--finish 交卷并进下一套')
    sr.add_argument('--set', default=None, help='待刷卷名列表，逗号分隔（重置队列）')
    sr.add_argument('--finish', action='store_true',
                    help='交卷当前卷 → 标记完成 → 自动进入下一套')
    sr.add_argument('--status', action='store_true', help='只看队列状态')
    sr.set_defaults(func=cmd_series)

    gm = sub.add_parser('goto-missing',
                        help='非考试界面：交卷→确认→漏答提示→确定，App 自动跳到第一道未答题')
    gm.add_argument('--delay', type=float, default=1.5)
    gm.add_argument('--shot', default=None, help='保存最后屏幕截图')
    gm.set_defaults(func=cmd_goto_missing)

    su = sub.add_parser('submit', help='click 交卷 and confirm (opt-in only)')
    su.add_argument('--delay', type=float, default=1.0)
    su.add_argument('--after', help='optional path to save post-submit screenshot')
    su.set_defaults(func=cmd_submit)

    nv = sub.add_parser('nav', help='move one question: button -> swipe -> arrow key')
    nv.add_argument('--dir', choices=('next', 'prev'), default='next')
    nv.add_argument('--allow', default='',
                    help='restrict methods, e.g. "swipe" or "button,swipe"')
    nv.add_argument('--delay', type=float, default=0.8)
    nv.set_defaults(func=cmd_nav)

    sco = sub.add_parser('score', help='read the score after submitting')
    sco.add_argument('--keep', default=None, help='save screenshot here')
    sco.set_defaults(func=cmd_score)

    gt = sub.add_parser('goto', help='walk to a given question index')
    gt.add_argument('index', type=int)
    gt.add_argument('--delay', type=float, default=0.8)
    gt.add_argument('--max-steps', type=int, default=150)
    gt.set_defaults(func=cmd_goto)

    rv = sub.add_parser('review',
                        help='read correct answers from the review screen -> pdf/txt')
    rv.add_argument('--out', default=None, help='base path for jsonl (optional)')
    rv.add_argument('--pdf', default=None, help='write a PDF answer bank here')
    rv.add_argument('--txt', default=None, help='write a txt answer bank here')
    rv.add_argument('--count', type=int, default=6)
    rv.add_argument('--limit', type=int, default=120)
    rv.add_argument('--delay', type=float, default=0.8)
    rv.set_defaults(func=cmd_review)

    args = p.parse_args()
    if args.exam:
        # Exam mode: adb screencap is never called, not even once, because some
        # proctored apps detect it and eject the candidate. Must be set before
        # the subcommand builds its device handle.
        dev.set_capture_mode('windows')
    args.func(args)


if __name__ == '__main__':
    main()
