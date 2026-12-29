#!/usr/bin/env python3
"""이미 올라간 글 고치기: 문단 지우기, 일부 글자 지우기, 글자 바꾸기, 사진 바꾸기, 비공개로 돌리기.

무엇을 지울지는 글자가 아니라 해시로 받는다(공개 저장소·로그에 글 내용이 남지 않게).
작업표(JSON): [{"id": 글번호, "private": true}
             , {"id": 글번호, "del": [해시…], "cut": [[해시, 시작, 끝]…]}
             , {"id": 글번호, "swap": [["지금 글자", "바꿀 글자"]…]}
             , {"id": 글번호, "photo": [{"file": "img_a.jpg", "key": "IMG_B", "after": 해시, url, crop, alt, title, story, credit}…]}]
  해시 = 블록의 글자(태그·공백 제외)를 sha256 한 앞 16자리
  cut  = 그 블록에서 공백을 뺀 글자 기준 시작~끝(끝 제외)을 지움
  swap = 글 전체에 딱 한 번 나오는 글자를 바꾼다(태그를 걸치면 안 됨). 내용은 로그에 찍지 않는다.
  photo = 직접 쓴 글의 사진 file 과 바로 아래 설명 상자를 빼고 새 사진과 설명을 넣는다.
          after 가 있으면 그 해시의 문단 바로 뒤에, 없으면 원래 자리에. 나머지 칸은 tistory_own.py 의 images 와 같다.
하나라도 못 찾으면 그 글은 건드리지 않는다.
"""
import hashlib
import html
import json
import os
import re
import sys
from html.entities import codepoint2name

BLOCK_RE = re.compile(r"(?s)<(p|h3|h4|li|tr|blockquote)\b[^>]*>(.*?)</\1>")
BLANK_RE = re.compile(r"(?:<p\b[^>]*>(?:&nbsp;|\s|\u00a0)*</p>\s*){2,}")


def plain(inner):
    return re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", inner)))


def digest(text):
    return hashlib.sha256(re.sub(r"\s+", "", text).encode("utf-8")).hexdigest()[:16]


def cut_range(inner, a, b):
    """태그는 그대로 두고, 공백을 뺀 글자 기준 a~b 만 지운다."""
    out, n, last_cut = [], 0, False
    for tok in re.findall(r"<[^>]+>|&#?\w+;|.", inner, re.S):
        if tok.startswith("<") and len(tok) > 1:
            out.append(tok)
            continue
        if not html.unescape(tok).strip():
            if not (a < n < b):            # 지우는 구간 안의 공백도 함께 지움
                out.append(tok)
            continue
        if not (a <= n < b):
            out.append(tok)
        n += 1
    s = "".join(out)
    s = re.sub(r"<(b|strong|i|em|span)\b[^>]*>\s*</\1>", "", s)
    return re.sub(r"  +", " ", s).strip()


def apply_edits(src, dels, cuts):
    """(고친 HTML, 못 찾은 해시 수)"""
    want_del, want_cut = set(dels), {}
    for h, a, b in cuts:
        want_cut.setdefault(h, []).append((a, b))
    used = set()

    def sub(m):
        d = digest(plain(m.group(2)))
        if d in want_del:
            used.add(d)
            return ""
        if d in want_cut:
            used.add(d)
            inner = m.group(2)
            for a, b in sorted(want_cut[d], reverse=True):
                inner = cut_range(inner, a, b)
            k = m.start(2) - m.start(0)
            return m.group(0)[:k] + inner + "</%s>" % m.group(1)
        return m.group(0)
    out = BLOCK_RE.sub(sub, src)
    out = BLANK_RE.sub('<p data-ke-size="size16">&nbsp;</p>\n', out)
    return out, len((want_del | set(want_cut)) - used)


def apply_swaps(src, swaps):
    """(고친 HTML, 못 바꾼 개수)"""
    bad = 0
    for old, new in swaps:
        # 편집기가 가운뎃점·말줄임표 등을 &middot; 처럼 바꿔 두므로 글자 하나하나를 두 가지로 찾는다
        pat = "".join(r"(?:\s|&nbsp;|\u00a0)+" if c == " " else
                      "(?:%s)" % "|".join({re.escape(c), re.escape(html.escape(c))}
                                         | ({"&%s;" % codepoint2name[ord(c)]} if ord(c) in codepoint2name else set()))
                      for c in old)
        hits = list(re.finditer(pat, src))
        if len(hits) != 1:
            bad += 1
            continue
        m = hits[0]
        src = src[:m.start()] + html.escape(new, quote=False) + src[m.end():]
    return src, bad


def _div_end(src, at):
    """at 에서 시작하는 <div> 가 닫히는 자리."""
    depth = 0
    for m in re.finditer(r"<(/?)div\b[^>]*>", src[at:]):
        depth += -1 if m.group(1) else 1
        if depth == 0:
            return at + m.end()
    return -1


def replace_photo(src, name, new_html, after=None):
    """사진(파일 이름)과 그 아래 설명 상자를 빼고 new_html 을 넣는다. 못 하면 None."""
    pat = (r"(?s)<p\b[^>]*>\s*(?:\[##_Image\|(?:(?!_##\]).)*?%s(?:(?!_##\]).)*?_##\]"
           r"|<figure\b[^>]*%s(?:(?!</figure>).)*?</figure>)\s*</p>" % ((re.escape('"%s"' % name),) * 2))
    hits = list(re.finditer(pat, src))
    if len(hits) != 1:
        return None
    a, b = hits[0].span()
    box = re.match(r"\s*(?=<div\b)", src[b:])
    end = _div_end(src, b + box.end()) if box else -1
    if end < 0 or not plain(src[b:end]).startswith("그림속이야기"):
        return None
    if not after:
        return src[:a] + new_html + src[end:]
    src = src[:a] + src[end:]
    spots = [m for m in BLOCK_RE.finditer(src) if digest(plain(m.group(2))) == after]
    if len(spots) != 1:
        return None
    return src[:spots[0].end()] + "\n" + new_html + "\n" + src[spots[0].end():]


def apply_photos(src, photos, tokens):
    """(고친 HTML, 못 바꾼 개수). tokens = 새로 올린 사진 코드(photos 와 같은 순서)."""
    import tistory_own
    from tistory_upload import with_alt
    bad = 0
    for ph, tok in zip(photos, tokens):
        tok = with_alt(tok, ph["alt"])
        fig = "\n".join(tistory_own.figure(ph["key"], ph)).replace(
            "{{%s}}" % ph["key"], tok if tok.startswith("<") else "<p>%s</p>" % tok)
        out = replace_photo(src, ph["file"], fig, ph.get("after"))
        if out is None:
            bad += 1
        else:
            src = out
    return src, bad


def fetch_photos(photos):
    """새 사진을 받아 파일 경로로 돌려준다."""
    import tempfile
    import tistory_own
    d = tempfile.mkdtemp()
    return [tistory_own.fetch_image(ph["url"], os.path.join(d, "%s.jpg" % ph["key"].lower()),
                                    bright=bool(ph.get("lift")), crop=ph.get("crop"), line=bool(ph.get("line")))
            for ph in photos]


def main():
    import tistory_upload
    if len(sys.argv) > 1:
        jobs = json.load(open(sys.argv[1], encoding="utf-8"))
    else:                               # 환경변수로 받으면 로그에 찍히므로 이벤트 파일에서 읽는다
        ev = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
        jobs = json.loads(ev["inputs"]["jobs"])
    bad = tistory_upload.edit_posts(os.environ["TISTORY_BLOG"].strip(), jobs, apply_edits, apply_swaps,
                                    (fetch_photos, apply_photos))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
