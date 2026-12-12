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
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from device import find_mumu_root, discover_serial, connect, screenshot  # noqa: E402
import device as dev  # noqa: E402
import detect  # noqa: E402


def get_device(vmindex: int = 0):
    root = find_mumu_root()
    serial = discover_serial(root, vmindex)
    d = connect(serial)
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
    if buttons:
        by_letter = {b['letter']: b for b in buttons}
        tapped = []
        for L in letters:
            b = by_letter.get(L)
            if not b:
                raise RuntimeError(f'Option {L} not found in tree (got {list(by_letter)})')
            d.click(b['x'], b['y'])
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
                      if not dev.row_is_selected(shot, by_letter[L]['y'])]
        if missed:
            for L in missed:
                b = by_letter[L]
                d.click(b['x'], b['y'])
                time.sleep(0.3)
            shot = screenshot(d)
            still = [L for L in letters
                     if not dev.row_is_selected(shot, by_letter[L]['y'])]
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
        x, y = c['circle_x'], c['y']
        d.click(x, y)
        time.sleep(0.25)
        tapped.append({'letter': L, 'x': x, 'y': y, 'text': c['text']})
    # Custom-drawn options expose no `checked`, so verify by pixels and retry:
    # otherwise a swallowed tap is indistinguishable from success (this is how
    # an A3-type question ended up with nothing selected).
    check = screenshot(d)
    missed = [L for L in letters if not dev.row_is_selected(check, by_letter[L]['y'])]
    if missed:
        for L in missed:
            d.click(by_letter[L]['circle_x'], by_letter[L]['y'])
            time.sleep(0.3)
        check = screenshot(d)
        still = [L for L in letters if not dev.row_is_selected(check, by_letter[L]['y'])]
        tapped.append({'retried': missed, 'still_unselected': still})
    return {'cells': ocr_cells, 'tapped': tapped, 'source': 'ocr'}


def tap_judge(d, img, correct: bool, flip: bool, blocks=None):
    loc = detect.locate_judge(img, flip=flip, blocks=blocks)
    target = loc['correct'] if correct else loc['wrong']
    d.click(target[0], target[1])
    return {'method': loc['method'], 'target': target, 'correct': correct}


def cmd_inspect(args):
    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect._ocr(img)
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
            for b in buttons:
                i = ord(b['letter']) - 65
                b['text'] = ocr_cells[i]['text'] if i < len(ocr_cells) else ''
                b['raw_text'] = ocr_cells[i].get('raw_text', '') if i < len(ocr_cells) else ''
            cells, source = buttons, 'tree'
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
        sel = [b['letter'] for b in buttons if dev.row_is_selected(img, b['y'])]
        return bool(sel), sel, 'pixel'
    # No usable widgets: fall back to OCR cells and test their rows.
    if img is None:
        img = screenshot(d)
    cells = detect.locate_options(img, expected_count=6, blocks=blocks)
    sel = [c['letter'] for c in cells if dev.row_is_selected(img, c['y'])]
    return bool(sel), sel, 'pixel-ocr'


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
    print(json.dumps({
        'found_unanswered': False,
        'scanned': scanned,
        'progress': dev.read_progress(d),
        'note': 'no blank question found in the scanned range',
    }, ensure_ascii=False, indent=2))


def cmd_now(args):
    root, serial, d = get_device(args.vmindex)
    img = screenshot(d)
    blocks = detect._ocr(img)
    if not detect.is_quiz_page(img, blocks):
        raise RuntimeError('Not on a quiz page (no 交卷/下一题/进度). '
                           'Open a question first, then retry.')
    qtype = args.type or detect.detect_type(img, blocks)['type']
    action = parse_answer(args.answer, qtype)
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
        nxt = dev.click_button(d, ('下一题',))
        result['next'] = nxt
        time.sleep(getattr(args, 'delay', 1.2))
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
                    d.click(int(btn['center_x']), int(btn['center_y']))
                elif args.next_x is not None:
                    d.click(args.next_x, args.next_y)
                else:
                    raise RuntimeError('Next button not found; pass --next-x/--next-y')
            time.sleep(args.delay)
    if args.submit:
        print('batch done, submitting (user opted in)...', file=sys.stderr)
        cmd_submit(argparse.Namespace(
            vmindex=args.vmindex, delay=args.delay, after=None))
    else:
        print('batch done (not submitted; submit=false)', file=sys.stderr)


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

    sc = sub.add_parser('scan',
                        help='walk the paper, stop at the first BLANK question '
                             '(report only, never answers)')
    sc.add_argument('--rewind', action='store_true',
                    help='go back to Q1 first so earlier blanks are not skipped')
    sc.add_argument('--limit', type=int, default=200,
                    help='max questions to walk before giving up')
    sc.set_defaults(func=cmd_scan)

    sub_p = sub.add_parser('submit', help='click 交卷 and confirm (opt-in only)')
    sub_p.add_argument('--delay', type=float, default=1.0)
    sub_p.add_argument('--after', help='optional path to save post-submit screenshot')
    sub_p.set_defaults(func=cmd_submit)

    args = p.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
