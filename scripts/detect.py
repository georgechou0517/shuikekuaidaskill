"""detect.py — question-type detection + option/cell localization.

Three question families:
  single  — A1/A2/A3/A4, B1/B2: pick one letter
  multi   — X type: pick several letters
  judge   — true/false: circled tick/cross icons, A(√)B(×), or 正确/错误 text
"""
import sys
import re
import unicodedata
from pathlib import Path
import numpy as np
import cv2
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))

_OCR_ENGINE = None


def _ocr(img: Image.Image) -> list:
    """OCR a screenshot once. Engine is cached so repeated calls don't reload the model."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    result, _ = _OCR_ENGINE(arr)
    out = []
    if not result:
        return out
    for bbox, text, conf in result:
        xs = [float(p[0]) for p in bbox]
        ys = [float(p[1]) for p in bbox]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        out.append({
            'text': str(text).strip(),
            'confidence': float(conf),
            'center_x': (x0 + x1) / 2, 'center_y': (y0 + y1) / 2,
            'x0': x0, 'x1': x1, 'y0': y0, 'y1': y1,
            'width': x1 - x0, 'height': y1 - y0,
        })
    return out


def detect_type(img: Image.Image, blocks: list = None) -> dict:
    """Detect question type from OCR type tag + tick/cross icon check.

    Returns {'type': 'single'|'multi'|'judge', 'evidence': str}.
    """
    if blocks is None:
        blocks = _ocr(img)
    texts = ' '.join(b['text'] for b in blocks)
    if '判断题' in texts:
        return {'type': 'judge', 'evidence': '判断题标记'}
    # A judge screen shows 正确/错误 as short button labels; a choice stem may
    # merely mention these words, so require a short exact-match label.
    labels = [b['text'] for b in blocks if len(b['text']) <= 4]
    if any(t in ('正确', '错误', '对', '错') for t in labels):
        return {'type': 'judge', 'evidence': '正确/错误按钮标签'}
    if re.search(r'[XＸx×]\s*型', texts) or '多选' in texts or '不定项' in texts:
        return {'type': 'multi', 'evidence': 'X型/多选标记'}
    if re.search(r'[AB]\s*\d?\s*型题', texts):
        return {'type': 'single', 'evidence': 'A/B型题标记'}
    if detect_judge_icons(img)['detected']:
        return {'type': 'judge', 'evidence': '勾叉图标'}
    return {'type': 'single', 'evidence': '默认单选(无明确标记)'}


def detect_judge_icons(img: Image.Image) -> dict:
    """Locate green tick / red cross buttons via color clustering."""
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR).astype(np.int32)
    h = arr.shape[0]
    top = int(h * 0.25)
    roi = arr[top:int(h * 0.85), :]
    b, g, r = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    green = (g > 120) & (g > r + 60) & (g > b + 60)
    red = (r > 120) & (r > g + 60) & (r > b + 60)

    def center(mask):
        ys, xs = np.where(mask)
        if len(xs) < 200:
            return None
        return (int(xs.mean()), int(ys.mean()) + top)

    gx, rx = center(green), center(red)
    return {'detected': gx is not None and rx is not None,
            'correct': gx, 'wrong': rx,
            'green_px': int(green.sum()), 'red_px': int(red.sum())}


def is_quiz_page(img: Image.Image, blocks: list = None) -> bool:
    """True only on a question screen.

    A quiz page always shows answer controls (交卷/下一题/上一题) or a
    progress counter like 3/20. Without them, whatever looks like 'options'
    is really a table of contents / article list, and tapping would be wrong.
    """
    if blocks is None:
        blocks = _ocr(img)
    texts = [b['text'] for b in blocks]
    if any(k in t for t in texts for k in ('交卷', '下一题', '上一题', '提交')):
        return True
    return any(re.search(r'^\d+\s*/\s*\d+$', t) for t in texts)


def find_button(blocks: list, keywords) -> dict:
    """Return the OCR block whose text contains any keyword, else None."""
    for kw in keywords:
        hit = next((b for b in blocks if kw in b['text']), None)
        if hit:
            return hit
    return None


def strip_leading_letter(text: str, letter: str) -> str:
    """Remove an option letter that OCR read into the text ("A广柑" -> "广柑").

    Only call this when the cell's x0 proves the circle letter was captured
    (see locate_options); calling it blind would damage real options like
    "A型行为" whose first character is genuinely an option letter.
    Full-width forms ("Ａ腰穿") are normalised first — OCR emits them regularly.
    """
    t = (text or '').strip()
    if len(t) >= 2:
        head = unicodedata.normalize('NFKC', t[0]).upper()
        if head == letter.upper():
            t = t[1:]
    return t.lstrip(' .,;:、，。；：）)】]').strip()


def _looks_like_timer(text: str) -> bool:
    """True for countdowns like '05天23:17:22' or '00:58:33'.

    Keyed on the presence of a colon plus an all-digit core, instead of a
    strict HH:MM:SS regex. The old regex missed the Chinese-unit form
    ("05天23:17:22") because '天' broke the match, so the timer survived
    filtering and took option slot A.
    """
    t = (text or '').strip()
    if not re.search(r'[:：]', t):
        return False
    digits = re.sub(r'\D', '', t)
    if not digits or len(digits) > 10:
        return False
    rest = re.sub(r'\d', '', t)
    rest = re.sub(r'[:：\s.\-·]', '', rest)
    return all(ch in '天日时分秒小时' for ch in rest)


def _dominant_column(blocks: list, tol: int = 50) -> list:
    """Largest set of blocks sharing a left edge — the option column.

    Options are left-aligned, while a timer sits far right and the stem starts
    further left. Only used when such a column clearly exists, so 2-per-row
    grid layouts (two columns) are not truncated.
    """
    best = []
    for anchor in blocks:
        grp = [b for b in blocks if abs(b['x0'] - anchor['x0']) <= tol]
        if len(grp) > len(best):
            best = grp
    return best


def strip_watermarks(blocks: list) -> list:
    """Drop diagonal watermark text so it is not mistaken for option text.

    Review screens often print a publisher name or a student id diagonally across
    the page. Measured on 人卫: watermarks score 0.78–0.91 confidence while real
    options score 0.83–0.92 — confidence cannot separate them. What does:

      * a publisher/watermark phrase (出版社 / 音像);
      * an alphanumeric id containing 4+ digits (`202315171446`, `xy2023...`);
      * any short string repeated 3+ times on the same page.

    A real option is a long Chinese phrase and never repeats, so these rules are
    safe. Apply only where watermarks are expected (review screens), not to the
    global OCR path.
    """
    from collections import Counter
    cnt = Counter(b['text'] for b in blocks)

    def is_wm(t: str) -> bool:
        if '出版社' in t or '音像' in t:
            return True
        if re.fullmatch(r'[A-Za-z0-9/\-\. ]+', t) and len(re.sub(r'\D', '', t)) >= 4:
            return True
        return cnt[t] >= 3 and len(t.replace(' ', '')) <= 24

    # Diagonal watermarks get cut into fragments by OCR ("（民卫生" out of
    # "人民卫生电子音像出版社"); a fragment inherits the verdict of the full
    # string it is contained in. A real option never is a substring of a
    # watermark, so this stays safe.
    wm_texts = [b['text'] for b in blocks if is_wm(b['text'])]
    out = []
    for b in blocks:
        t = b['text']
        if is_wm(t):
            continue
        bare = t.strip('（）()：:，,。. ')
        if len(bare) >= 2 and any(bare in w for w in wm_texts):
            continue
        out.append(b)
    return out


def find_stem_blocks(blocks: list) -> list:
    """All header/stem blocks that must not be treated as options.

    Two independent signals, both applied (a B1 group header and its question
    can appear together):
      * ends with a score marker — "(1分)", "（2 分）", and also "(共3分)"
        where a character sits between the paren and the digit;
      * starts with a question number — "78." but NOT "1.5倍" (digit follows).
    """
    score_re = re.compile(r'[（(][^）)]{0,6}\d+\s*分\s*[)）]?\s*$')
    num_re = re.compile(r'^\s*\d+\s*[.、．](?!\d)')
    drop = []
    for b in blocks:
        t = b['text'].strip()
        if score_re.search(t) or num_re.match(t):
            drop.append(b)
    return drop


def locate_options(img: Image.Image, expected_count: int = 6, blocks: list = None) -> list:
    """2D cluster option cells; row-major numbering A,B,C..."""
    if blocks is None:
        blocks = _ocr(img)
    kept = []
    img_w = img.width
    for b in blocks:
        # Drop anything outside the question area (status bar / bottom buttons).
        if not (150 * img_w / 1920 < b['y0'] < 980):
            continue
        # Drop anything pinned to the very edge (status icons, side rail). Kept
        # tight (1.5%) because review screens print option text starting near
        # x=51 — a 3% cut (57.6px) silently dropped one option and shifted every
        # later letter by one. "正确答案：" sits at x≈25, so it is still excluded.
        if b['x0'] <= img_w * 0.015:
            continue
        if '型题' in b['text']:
            continue
        # Countdown ("05天23:17:22" / "00:58:33") and progress ("1/100").
        if _looks_like_timer(b['text']):
            continue
        if re.fullmatch(r'\d+/\d+', b['text'].replace(' ', '')):
            continue
        kept.append(b)

    # Drop every header/stem block: B1-type questions show a group header
    # ("(78-80)共用备选答案 (共3分)") *and* the question stem above the options,
    # so dropping just one leaves the other to take slot A.
    if len(kept) > 1:
        drop = find_stem_blocks(kept)
        if drop:
            drop_ids = {id(b) for b in drop}
            kept = [b for b in kept if id(b) not in drop_ids]

    # Keep only the dominant left-aligned column when it clearly dominates.
    # The 60% floor protects 2-per-row grid layouts: there each column holds
    # only half the options, so neither qualifies and both are kept.
    if len(kept) > 3:
        column = _dominant_column(kept, tol=50)
        if len(column) >= 3 and len(column) >= 0.6 * len(kept):
            kept = column
    if not kept:
        return []

    row_tol, col_gap = 22, 90
    kept.sort(key=lambda b: b['center_y'])
    rows = []
    for b in kept:
        if rows and abs(b['center_y'] - rows[-1][-1]['center_y']) <= row_tol:
            rows[-1].append(b)
        else:
            rows.append([b])
    rows.sort(key=lambda r: sum(x['center_y'] for x in r) / len(r))

    cells = []
    for ri, row in enumerate(rows):
        row.sort(key=lambda b: b['center_x'])
        groups, cur, prev_right = [], [], None
        for b in row:
            if cur and prev_right is not None and (b['x0'] - prev_right) > col_gap:
                groups.append(cur); cur = []
            cur.append(b); prev_right = b['x1']
        if cur:
            groups.append(cur)
        for g in groups:
            cells.append({
                'row': ri,
                'x0': min(x['x0'] for x in g),
                'x1': max(x['x1'] for x in g),
                'y': int(sum(x['center_y'] for x in g) / len(g)),
                'text': ''.join(x['text'] for x in g),
                'confidence': min(float(x['confidence']) for x in g),
            })
    cells.sort(key=lambda c: (c['row'], c['x0']))
    kept_cells = cells[:expected_count]
    # All option circles are left-aligned in one column, so use the median text
    # start as the column anchor. Per-cell x0 is unreliable: OCR sometimes reads
    # the letter into the text ("A广柑"), which would skew that one cell.
    if kept_cells:
        import statistics
        col_x0 = statistics.median(c['x0'] for c in kept_cells)
        # Real offset is ~77-81px (text x0 147, circle x 66-70). The old
        # `max(..., 20)` clamped a failed derivation to x=20 — left of the row
        # hot zone (x>=26), so the tap landed on nothing and the retry reused the
        # same dead coordinate. None means "unknown", callers fall back to the
        # text centre (the whole row is clickable).
        circle_x = int(col_x0 - 87)
        if not (45 <= circle_x <= 260):
            circle_x = None
    else:
        col_x0, circle_x = 0, 70
    out = []
    for i, c in enumerate(kept_cells):
        letter = chr(ord('A') + i)
        text = c['text']
        # A cell starting noticeably left of the column had the circled letter
        # captured too ("A广柑"); drop it. Cells aligned with the column keep
        # their text so a genuine "A型行为" is not damaged.
        if c['x0'] < col_x0 - 10:
            text = strip_leading_letter(text, letter)
        else:
            text = text.lstrip(' .,;:、，。；：）)】]').strip()
        out.append({
            'letter': letter,
            'x': int((c['x0'] + c['x1']) / 2), 'y': c['y'],
            'circle_x': circle_x,
            'text': text, 'raw_text': c['text'], 'confidence': c['confidence'],
        })
    return out


def merge_options(ocr_cells: list, buttons: list) -> list:
    """用控件树补全 OCR 漏掉的选项行。

    OCR 偶尔读不出短选项（单字「1」、生僻词「粪瘘」），于是只有 4 行、字母编到 D：
    第 5 个选项（E）在调用方眼里根本不存在 —— 但控件树明明 5 个可点行。
    实测 2026-12-14 第 51、72 题。

    规则：树不完整（比 OCR 少）时以 OCR 为准；否则以树的字母/坐标为准，
    文字从 OCR 同字母取，OCR 也没有的标 `tree_only`（文字为空）。
    """
    if not buttons or len(buttons) < len(ocr_cells):
        return ocr_cells
    # 按 y 匹配，不能按字母：OCR 漏掉中间一行（如 C）后，剩下 4 行的字母
    # 会被重编成 A-D（D 变 C、E 变 D），按字母配对会整体错位。
    out = []
    for b in buttons:
        near = None
        for c in ocr_cells:
            dy = abs(c['y'] - b['y'])
            if dy <= 30 and (near is None or dy < near[0]):
                near = (dy, c)
        if near:
            c = near[1]
            out.append({**c, 'letter': b['letter'], 'x': b['x'], 'y': b['y'],
                        'source': 'tree+ocr'})
        else:
            out.append({'letter': b['letter'], 'x': b['x'], 'y': b['y'],
                        'circle_x': None, 'text': '', 'raw_text': '',
                        'confidence': 0.0, 'source': 'tree_only'})
    return out


def locate_judge(img: Image.Image, flip: bool = False, blocks: list = None) -> dict:
    """Locate correct/wrong buttons: text 正确/错误 -> green/red color -> position."""
    if blocks is None:
        blocks = _ocr(img)
    # Button labels are short and live in the lower half of the screen.
    # Long blocks are stems that merely contain 正确/错误 as words.
    h = np.array(img).shape[0]
    labels = [b for b in blocks if len(b['text']) <= 4 and b['center_y'] > h * 0.45]
    c_words, w_words = ('正确', '对', '√', '是'), ('错误', '错', '×', '否')
    cands_c = [b for b in labels if any(k in b['text'] for k in c_words)]
    cands_w = [b for b in labels if any(k in b['text'] for k in w_words)]

    if cands_c and cands_w:
        c = max(cands_c, key=lambda b: b['confidence'])
        w = max(cands_w, key=lambda b: b['confidence'])
        result = {'correct': (int(c['center_x']), int(c['center_y'])),
                  'wrong': (int(w['center_x']), int(w['center_y'])), 'method': 'text'}
    else:
        icons = detect_judge_icons(img)
        if icons['detected']:
            result = {'correct': icons['correct'], 'wrong': icons['wrong'], 'method': 'color'}
        else:
            cells = locate_options(img, 2, blocks)
            if len(cells) < 2:
                raise RuntimeError('Cannot locate judge buttons (no text, no color, <2 cells)')
            # locate_options already returns row-major order (top-left first).
            first, second = cells[0], cells[1]
            result = {'correct': (first['x'], first['y']),
                      'wrong': (second['x'], second['y']), 'method': 'position'}

    if flip:
        result['correct'], result['wrong'] = result['wrong'], result['correct']
        result['method'] += '+flipped'
    return result
