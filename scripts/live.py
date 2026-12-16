"""live.py — long-running answering loop (OCR stays resident).

Why: a one-shot `answer.py now` pays Python start-up (~5-8s) + OCR model load
(~3-5s) + adb connect (~2s) on *every* question. Driving a 100-question set
that way wastes ~10s per item. This process pays it once and then only the
capture + OCR cost per question.

Protocol — the caller appends to ctl.txt and reads state.json:
  _run/ctl.txt     one answer per line: "A" | "ABC" | "正确" | "错误" | "quit"
  _run/state.json  latest question snapshot, rewritten after each answer
  _run/.cursor     how many ctl.txt lines were already consumed
  _run/live.log    human-readable trace

Nothing here is app-specific: it reuses device.* and detect.* unchanged.
"""
import json
import re
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from device import (find_mumu_root, discover_serial, connect, screenshot,  # noqa: E402
                    click_button, read_progress)
import device as dev  # noqa: E402
import detect  # noqa: E402

RUN = Path(tempfile.gettempdir()) / 'shuikekuaida_live'
CTL = RUN / 'ctl.txt'
STATE = RUN / 'state.json'
CURSOR = RUN / '.cursor'
LOG = RUN / 'live.log'


def _log(msg: str) -> None:
    line = f'{time.strftime("%H:%M:%S")} {msg}'
    print(line, flush=True)
    try:
        with LOG.open('a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def snapshot(d) -> dict:
    """One capture + one OCR -> everything the caller needs to decide."""
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    ocr_cells = detect.locate_options(img, expected_count=6, blocks=blocks)
    return {
        'progress': read_progress(d),
        'capture': dev.LAST_CAPTURE_MODE,
        'type': detect.detect_type(img, blocks),
        'screen_text': [b['text'] for b in blocks],
        # 树补全 OCR 漏掉的选项行（短选项读不出时 E 会整行消失）
        'options': detect.merge_options(ocr_cells, dev.locate_choice_buttons(d)),
        'is_quiz_page': detect.is_quiz_page(img, blocks),
        'ts': time.time(),
    }


def _click(d, x, y):
    d.click(x, y)
    # 常驻进程一直复用同一个连接：不失效的话，翻页后读到的还是上一题的树
    dev.invalidate_tree()


def resolve(answer: str, qtype: str) -> dict:
    """Turn a raw answer string into letters (choice) or a judge verdict."""
    a = answer.strip()
    if qtype == 'judge':
        up = a.upper()
        if a in ('正确', '对', '√') or up in ('T', 'TRUE', 'A'):
            return {'kind': 'judge', 'correct': True}
        if a in ('错误', '错', '×') or up in ('F', 'FALSE', 'B'):
            return {'kind': 'judge', 'correct': False}
        return {'error': f'unrecognized judge answer: {answer}'}
    letters = [c for c in a.upper() if c.isalpha() and c.isascii()]
    if not letters:
        return {'error': f'no option letter in: {answer}'}
    return {'kind': qtype, 'letters': letters}


def parse_ctl(line: str):
    """Parse one ctl line.

    '11:A' -> (11, 'A')   question-numbered, will be validated
    'A'    -> (None, 'A') unnumbered, applied to whatever page is showing
    """
    m = re.match(r'^\s*(\d+)\s*[:：]\s*(.+)$', line)
    if m:
        return int(m.group(1)), m.group(2).strip()
    return None, line.strip()


def apply(d, answer: str) -> dict:
    """Tap the answer, advance one question."""
    img = screenshot(d)
    blocks = detect.strip_watermarks(detect._ocr(img))
    if not detect.is_quiz_page(img, blocks):
        return {'error': 'not on a quiz page (paused, waiting for a question screen)'}
    qtype = detect.detect_type(img, blocks)['type']
    act = resolve(answer, qtype)
    if 'error' in act:
        return act

    tapped = []
    if act['kind'] == 'judge':
        loc = detect.locate_judge(img, flip=False, blocks=blocks)
        x, y = loc['correct'] if act['correct'] else loc['wrong']
        _click(d, x, y)
        tapped.append({'judge': '正确' if act['correct'] else '错误', 'x': x, 'y': y})
        time.sleep(0.3)
    else:
        # Prefer real widgets — in B1-type questions the option *text* sits in a
        # list up top while the tappable radios form a row near the bottom, so
        # OCR-derived coordinates would click empty space.
        buttons = dev.locate_choice_buttons(d)
        if not buttons:
            # Same trap as at startup: the tree can lag one frame behind the
            # screen. Waiting a few hundred ms beats falling back to a guessed
            # OCR circle that clicks outside the row.
            for _ in range(5):
                time.sleep(0.4)
                buttons = dev.locate_choice_buttons(d)
                if buttons:
                    break
        if buttons:
            by_letter = {b['letter']: b for b in buttons}
            for L in act['letters']:
                b = by_letter.get(L)
                if not b:
                    return {'error': f'option {L} not found in tree',
                            'had': list(by_letter)}
                _click(d, b['x'], b['y'])
                time.sleep(0.25)
                tapped.append({'letter': L, 'x': b['x'], 'y': b['y'],
                               'source': 'tree'})
            # Verify the taps. `checked` wins when the widget maintains it;
            # full-width FrameLayout rows have none, so fall back to pixels.
            after = {c['letter']: c['checked'] for c in dev.locate_choice_buttons(d)}
            if any(after.values()):
                missed = [L for L in act['letters'] if not after.get(L)]
            else:
                shot = screenshot(d)
                missed = [L for L in act['letters']
                          if not dev.row_is_selected(shot, by_letter[L]['y'], by_letter[L]['x'])]
            for L in missed:
                b = by_letter[L]
                _click(d, b['x'], b['y'])
                time.sleep(0.3)
            if missed:
                shot = screenshot(d)
                still = [L for L in act['letters']
                         if not dev.row_is_selected(shot, by_letter[L]['y'], by_letter[L]['x'])]
                tapped.append({'retried': missed, 'still_unselected': still})
        else:
            cells = detect.locate_options(img, expected_count=6, blocks=blocks)
            by_letter = {c['letter']: c for c in cells}
            for L in act['letters']:
                c = by_letter.get(L)
                if not c:
                    return {'error': f'option {L} not found', 'had': list(by_letter)}
                _click(d, c['circle_x'] or c['x'], c['y'])
                time.sleep(0.25)
                tapped.append({'letter': L, 'x': c['circle_x'] or c['x'], 'y': c['y'],
                               'text': c['text'], 'source': 'ocr'})
            # Custom-drawn options (A1/A3/A4) have no `checked`; verify by pixel
            # and retry once, else a swallowed tap silently leaves it unselected.
            check = screenshot(d)
            missed = [L for L in act['letters']
                      if not dev.row_is_selected(check, by_letter[L]['y'], by_letter[L]['x'])]
            if missed:
                for L in missed:
                    _click(d, by_letter[L]['x'], by_letter[L]['y'])
                    time.sleep(0.3)
                check = screenshot(d)
                still = [L for L in act['letters']
                         if not dev.row_is_selected(check, by_letter[L]['y'], by_letter[L]['x'])]
                tapped.append({'retried': missed, 'still_unselected': still})

    time.sleep(0.3)
    nxt = click_button(d, ('下一题',))
    time.sleep(0.5)
    return {'tapped': tapped, 'next': nxt}


def main():
    # Exam mode: never touch adb screencap (proctored apps detect it and eject).
    if '--exam' in sys.argv:
        dev.set_capture_mode('windows')
        _log('EXAM MODE: adb screencap disabled, host-side capture only')

    RUN.mkdir(parents=True, exist_ok=True)
    for f in (CTL, STATE, CURSOR):
        f.unlink(missing_ok=True)
    CTL.write_text('', encoding='utf-8')
    # CURSOR must exist before the loop reads it, otherwise every iteration
    # raises FileNotFoundError and the process spins uselessly (observed).
    CURSOR.write_text('0', encoding='utf-8')

    _log('connecting...')
    root = find_mumu_root()
    serial = discover_serial(root)
    d = connect(serial)
    _log(f'warming OCR on {serial}')
    detect._ocr(screenshot(d))  # load the model once

    first = snapshot(d)
    # "ready" must mean "answerable". On entering the first question the control
    # tree often has not painted the option rows yet; answering then falls back to
    # OCR, whose guessed circle x can sit outside the row hot zone — the tap lands
    # on nothing, the retry repeats the same dead coordinate, and the app moves on
    # with question 1 blank. So wait for real options before announcing ready.
    first['options_source'] = None
    for _ in range(15):
        tree_opts = dev.locate_choice_buttons(d)
        if tree_opts and len(tree_opts) >= 2:
            first['options_source'] = 'tree'
            break
        if first.get('options') and len(first['options']) >= 2:
            first['options_source'] = 'ocr'
            break
        time.sleep(0.6)
        first = snapshot(d)
    first['can_answer'] = first['options_source'] is not None
    first['done'] = {'seq': 0, 'index': (first.get('progress') or [None])[0]}
    STATE.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding='utf-8')
    CURSOR.write_text('0', encoding='utf-8')
    last_progress = first.get('progress')
    if not first['can_answer']:
        _log('WARN 页面还没渲染出选项行（can_answer=false）—— 不要发答案，等页面变化')
    _log(f"ready. ctl={CTL} state={STATE} options={first['options_source']}")

    while True:
        try:
            lines = [ln.strip() for ln in CTL.read_text(encoding='utf-8').splitlines()]
            done = int((CURSOR.read_text(encoding='utf-8') or '0').strip() or 0)
            fresh = lines[done:]
            if not fresh:
                time.sleep(0.25)
                continue
            for ans in fresh:
                if not ans or ans.startswith('#'):
                    done += 1
                    CURSOR.write_text(str(done), encoding='utf-8')
                    continue
                if ans.lower() == 'quit':
                    STATE.write_text(json.dumps({'stopped': True}, ensure_ascii=False),
                                     encoding='utf-8')
                    _log('quit')
                    return
                expect_q, payload = parse_ctl(ans)
                t0 = time.time()
                before = last_progress
                # Guard against stale answers: after a crash/restart the page may
                # have moved on, and applying an old answer would silently mark
                # the wrong option on a different question.
                if expect_q is not None and before and expect_q != before[0]:
                    snap = snapshot(d)
                    snap['last'] = {'answer': ans, 'skipped': True,
                                    'reason': f'stale answer for Q{expect_q}, '
                                              f'page is Q{before[0]}'}
                    STATE.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                                     encoding='utf-8')
                    done += 1
                    CURSOR.write_text(str(done), encoding='utf-8')
                    _log(f'SKIP stale Q{expect_q} (page Q{before[0]})')
                    continue
                res = apply(d, payload)
                snap = snapshot(d)
                elapsed = round(time.time() - t0, 1)
                snap['last'] = {'answer': payload, 'elapsed_s': elapsed, **res}
                # Explicit completion signal. Without it the caller can only
                # sleep and guess progress, and a fixed 8-9s wait regularly read
                # the *previous* question's state (answering takes 6-11s).
                snap['done'] = {'seq': done + 1,
                                'index': (snap.get('progress') or [None])[0],
                                'at': time.time()}
                # If the counter did not move, the tap probably missed — surface
                # it instead of silently walking through the rest of the set.
                after = snap.get('progress')
                if before and after and after[0] <= before[0]:
                    snap['warn'] = f'progress did not advance: {before} -> {after}'
                last_progress = after
                STATE.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                                 encoding='utf-8')
                done += 1
                CURSOR.write_text(str(done), encoding='utf-8')
                warn = f" WARN {snap['warn']}" if 'warn' in snap else ''
                _log(f'{payload} -> {after} ({elapsed}s){warn}')
        except KeyboardInterrupt:
            _log('interrupted')
            return
        except Exception as exc:  # keep the loop alive; report into state
            STATE.write_text(json.dumps({'error': str(exc)}, ensure_ascii=False),
                             encoding='utf-8')
            _log(f'error: {exc}')
            time.sleep(0.5)


if __name__ == '__main__':
    main()
