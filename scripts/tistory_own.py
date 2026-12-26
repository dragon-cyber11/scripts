"""직접 쓴 글 올리기. AI 를 부르지 않는다. 글은 밖에서 다 써서 작업표(JSON)로 넘긴다.

공개 저장소라 글 내용은 저장소에도 로그에도 남기지 않는다. 워크플로 입력값은 환경변수로 받으면
로그에 찍히므로 GITHUB_EVENT_PATH 파일에서 읽는다.

작업표:
  keyword, title, category, label, tags[], lead, cover{img 또는 url+crop, text}, summary[], facts[{label,value}],
  sections[{h, items[]}]   items: "문단" | {"h3"} | {"img": 키} | {"quote","by"} | {"list": []}
                                  | {"table": [[머리],[줄]...]} | {"note": "강조 상자"}
  images{키: {url, alt, title, story, credit, lift(어두운 그림 밝게),
               crop[왼쪽,위,오른쪽,아래 0~1], line(흐린 옛 선그림을 또렷하게)}}, timeline[], terms[], faq[], refs[{title,url,by}]
사용: python3 tistory_own.py [preview 작업표.json 출력폴더]
"""
import html
import io
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request

import tistory_autopost as t

# 저작권 없이 공개한(CC0·퍼블릭 도메인) 자료를 주는 곳만 받는다
IMAGE_HOSTS = ("images.metmuseum.org", "www.artic.edu", "openaccess-cdn.clevelandart.org",
               "upload.wikimedia.org", "commons.wikimedia.org", "tile.loc.gov", "iiif.wellcomecollection.org", "iiif.micr.io")          # 마지막은 레이크스 미술관


def fetch_image(url, path, width=1280, bright=False, crop=None, line=False):
    from PIL import Image, ImageChops, ImageCms, ImageFilter, ImageOps
    host = urllib.parse.urlparse(url).netloc
    if host not in IMAGE_HOSTS:
        raise ValueError("허용하지 않은 사진 주소")
    Image.MAX_IMAGE_PIXELS = 400000000
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible)"})
    with urllib.request.urlopen(req, timeout=90) as r:
        im = Image.open(io.BytesIO(r.read()))
        icc = im.info.get("icc_profile")
        if not crop:
            im.draft("RGB", (width * 2, width * 2))
        im = im.convert("RGB")
        if icc:         # 미술관 원본은 색 공간이 달라 그냥 저장하면 어둡게 보인다
            try:
                im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                               ImageCms.createProfile("sRGB"), outputMode="RGB")
            except Exception as e:
                print("색 변환 건너뜀: %s" % type(e).__name__)
    if crop:
        im = im.crop((round(im.width * crop[0]), round(im.height * crop[1]),
                      round(im.width * crop[2]), round(im.height * crop[3])))
    if line:            # 누렇게 바랜 종이의 가는 선: 명암을 벌리고 종이색을 다시 입힌다
        g = im.convert("L")
        small = g.resize((g.width // 8, g.height // 8)).filter(ImageFilter.MaxFilter(9))
        paper = small.filter(ImageFilter.GaussianBlur(12)).resize(g.size)
        g = ImageChops.invert(ImageChops.subtract(paper, g))        # 종이의 얼룩과 그늘을 걷어 낸다
        g = ImageOps.autocontrast(g.filter(ImageFilter.MinFilter(3)), cutoff=(1.5, 30))
        im = ImageOps.colorize(g, (34, 28, 22), (250, 244, 230))
    if im.width > width or im.height > 1500:
        im.thumbnail((width, 1500), Image.LANCZOS)
    if bright:
        im = lift(im, 75)
    im.save(path, "JPEG", quality=88, optimize=True)
    return path


def lift(im, goal=95):
    """아주 어두운 그림만 밝힌다(색·내용은 그대로)."""
    from PIL import ImageStat
    mean = ImageStat.Stat(im.convert("L")).mean[0]
    if mean >= goal:
        return im
    g = max(0.5, math.log(goal / 255) / math.log(max(mean, 8) / 255))
    return im.point([round(255 * (v / 255) ** g) for v in range(256)] * 3)


def make_cover(path, hero, text, label):
    """그림 위에 제목을 얹은 대표 이미지(1200x630)."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = 1200, 630
    im = Image.open(hero).convert("RGB")
    s = max(W / im.width, H / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    x, y = (im.width - W) // 2, int((im.height - H) * 0.35)
    im = im.crop((x, y, x + W, y + H))
    im = lift(im)       # 어두우면 글자를 얹었을 때 안 보인다
    shade = Image.new("L", (1, H))
    for i in range(H):
        shade.putpixel((0, i), int(20 + 200 * max(0, (i / H - 0.25) / 0.75) ** 1.1))
    im = Image.composite(Image.new("RGB", (W, H), (8, 12, 16)), im, shade.resize((W, H)))
    d = ImageDraw.Draw(im)
    fp = t.find_font()
    font = lambda n: ImageFont.truetype(fp, n, index=1 if fp.endswith(".ttc") else 0)
    f = font(32)
    w = d.textlength(label, font=f) + 44
    d.rounded_rectangle((64, 56, 64 + w, 110), radius=27, fill=(11, 122, 117))
    d.text((86, 61), label, font=f, fill="white")
    lines = [x for x in text.split("\n") if x.strip()]
    size = 84
    while size > 44 and max(d.textlength(x, font=font(size)) for x in lines) > W - 128:
        size -= 4
    y = H - 56 - int(size * 1.28) * len(lines)
    for i, ln in enumerate(lines):
        d.text((64, y), ln, font=font(size), fill=(255, 214, 102) if i == len(lines) - 1 and len(lines) > 1 else "white")
        y += int(size * 1.28)
    im.save(path, "JPEG", quality=90, optimize=True)
    return path


def figure(key, im):
    """사진 + 제목 + 읽을거리 설명 + 출처."""
    e = html.escape
    out = ["{{%s}}" % key]
    story = "".join('<div style="margin-top:6px;">%s</div>' % t.inline(x) for x in
                    ([im["story"]] if isinstance(im.get("story"), str) else im.get("story") or []))
    out.append('<div style="margin:-6px 0 28px;padding:14px 16px;background:#f6f7f4;border-radius:10px;'
               'font-size:15px;line-height:1.75;color:%s;%s"><div style="font-size:13px;"><b><span style="color:%s;">그림 속 이야기</span></b></div>'
               '<div style="font-size:16px;"><b>%s</b></div>%s<div style="margin-top:8px;font-size:13px;color:#888;">%s</div></div>'
               % (t.TEXT, t.KEEP, t.ACCENT, e(im["title"]), story, e(im["credit"])))
    return out


def block(item, images):
    e = html.escape
    if isinstance(item, str):
        return [t.para(item)]
    if "img" in item:
        return figure(item["img"], images[item["img"]])
    if "h3" in item:
        return ['<p data-ke-size="size18" style="margin:26px 0 10px;font-size:18px;line-height:1.5;color:%s;%s">'
                '<b>%s</b></p>' % (t.INK, t.KEEP, e(item["h3"]))]
    if "quote" in item:
        by = '<div style="margin-top:8px;font-size:14px;color:#777;">%s</div>' % e(item["by"]) if item.get("by") else ""
        return ['<div style="margin:6px 0 24px;padding:16px 18px;border-left:4px solid %s;background:#fafafa;'
                'font-size:17px;line-height:1.8;color:%s;%s">%s%s</div>'
                % (t.ACCENT, t.INK, t.KEEP, t.inline(item["quote"]), by)]
    if "note" in item:
        return ['<div style="margin:6px 0 24px;padding:14px 16px;background:#fff8e1;border-radius:10px;'
                'font-size:16px;line-height:1.75;color:%s;%s">%s</div>' % (t.INK, t.KEEP, t.inline(item["note"]))]
    if "list" in item:
        return ['<ul style="margin:0 0 20px;padding:0;" data-ke-list-type="disc">%s</ul>' % "".join(
            '<li style="margin:0 0 8px 20px;font-size:16px;line-height:1.75;color:%s;%s">%s</li>'
            % (t.TEXT, t.KEEP, t.inline(x)) for x in item["list"])]
    if "table" in item:
        head, rows = item["table"][0], item["table"][1:]
        cell = "padding:10px 12px;border-bottom:1px solid #e0e3eb;font-size:15px;line-height:1.6;vertical-align:top;"
        return ['<table style="width:100%%;border-collapse:collapse;margin:0 0 24px;%s" data-ke-align="alignLeft"><tbody>'
                '<tr>%s</tr>%s</tbody></table>'
                % (t.KEEP, "".join('<td style="%sbackground:#e9f5f4;color:%s;"><b>%s</b></td>' % (cell, t.INK, e(c)) for c in head),
                   "".join("<tr>%s</tr>" % "".join('<td style="%scolor:%s;">%s</td>' % (cell, t.TEXT, t.inline(c)) for c in r)
                           for r in rows))]
    raise ValueError("모르는 항목")


def build(job, now, related=()):
    e = html.escape
    secs = []
    if job.get("facts"):
        secs.append((job.get("facts_title") or "한눈에 보기", [t.facts_block(job["facts"])]))
    for s in job["sections"]:
        secs.append((s["h"], [x for it in s["items"] for x in block(it, job["images"])]))
    if job.get("timeline"):
        secs.append((job.get("timeline_title") or "연표로 보는 생애", [t.timeline_block(job["timeline"])]))
    if job.get("terms"):
        secs.append(("알아두면 쉬운 용어", [t.terms_block(job["terms"])]))
    if job.get("faq"):
        secs.append(("%s 자주 묻는 질문" % job["keyword"], [
            '<div style="margin:0 0 10px;padding:14px 16px;background:#f8f9fd;border-radius:10px;%s">'
            '<div style="font-size:16px;line-height:1.6;color:%s;"><b><span style="color:%s;">Q.</span> %s</b></div>'
            '<div style="margin-top:6px;font-size:15px;line-height:1.75;color:%s;">%s</div></div>'
            % (t.KEEP, t.INK, t.ACCENT, e(f["q"]), t.TEXT, t.inline(f["a"])) for f in job["faq"]]))
    if job.get("refs"):
        secs.append(("참고 자료", [t.link_list([(r["url"], r["title"], r.get("by", "")) for r in job["refs"]])]))
    if related:
        secs.append(("다른 인물 이야기", [t.link_list([(h["url"], h["title"], "") for h in related])]))
    p = [t.para(job["lead"]), "{{IMG_COVER}}"]
    if job.get("summary"):
        p.append(t.summary_box(job["summary"]))
    p.append(t.toc_box([("sec-%d" % i, h) for i, (h, _) in enumerate(secs, 1)]))
    for i, (h, b) in enumerate(secs, 1):
        p.append(t.heading(h, "sec-%d" % i))
        p += b
    p.append('<p data-ke-size="size14" style="margin:40px 0 0;padding-top:14px;border-top:1px solid #e0e3eb;'
             'text-align:center;font-size:14px;line-height:1.7;color:%s;">%s</p>'
             % (t.GRAY, t.inline(job.get("closing") or "구독하시면 다음 인물 이야기를 바로 받아보실 수 있습니다.")))
    return "\n".join(p)


def prepare_images(job, out):
    os.makedirs(out, exist_ok=True)
    paths = {}
    bad = 0
    for i, (k, im) in enumerate(job["images"].items(), 1):
        urls = im["url"] if isinstance(im["url"], list) else [im["url"]]
        for u in urls:      # 앞 주소가 막히면 다음 주소
            try:
                paths[k] = fetch_image(u, os.path.join(out, "%s.jpg" % k.lower()), bright=bool(im.get("lift")),
                                       crop=im.get("crop"), line=bool(im.get("line")))
                break
            except Exception as e:
                print("사진 %d 못 받음 (%s): %s" % (i, urllib.parse.urlparse(u).netloc, str(e)[:60]))
        else:
            bad += 1
    if bad:
        raise RuntimeError("사진 %d장을 못 받아 올리지 않음" % bad)
    c = job["cover"]
    hero = (fetch_image(c["url"], os.path.join(out, "hero.jpg"), width=1400, crop=c.get("crop"))
            if c.get("url") else paths[c["img"]])
    paths["IMG_COVER"] = make_cover(os.path.join(out, "cover.jpg"), hero, c["text"],
                                    job.get("label") or job["category"])
    alts = {k: im["alt"] for k, im in job["images"].items()}
    alts["IMG_COVER"] = job["title"]
    return paths, alts


def check(job):
    """올리기 전에 빠진 것이 없는지 본다."""
    for k in ("keyword", "title", "category", "lead", "sections", "images", "cover", "tags"):
        if not job.get(k):
            raise ValueError("작업표에 %s 없음" % k)
    used = [it["img"] for s in job["sections"] for it in s["items"] if isinstance(it, dict) and "img" in it]
    if sorted(used) != sorted(job["images"]):
        raise ValueError("본문에 쓴 사진과 사진 목록이 다름")
    if any(not re.fullmatch(r"IMG_[A-Z0-9]+", k) for k in job["images"]):
        raise ValueError("사진 이름 형식")
    return len("".join(it for s in job["sections"] for it in s["items"] if isinstance(it, str)))


def main():
    now = t.now_kst()
    if sys.argv[1:2] == ["preview"]:
        job = json.load(open(sys.argv[2], encoding="utf-8"))
        print("본문 %d자" % check(job))
        paths, _ = prepare_images(job, sys.argv[3])
        h = build(job, now)
        for k, p in paths.items():
            h = h.replace("{{%s}}" % k, '<img src="%s" style="max-width:100%%;display:block;margin:0 auto 14px;">'
                          % os.path.basename(p))
        with open(os.path.join(sys.argv[3], "index.html"), "w", encoding="utf-8") as f:
            f.write('<meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                    '<body style="margin:0 auto;padding:16px;max-width:720px;font-family:sans-serif;">'
                    '<h1 style="font-size:24px;line-height:1.4;">%s</h1>%s' % (html.escape(job["title"]), h))
        return

    import tistory_upload
    ev = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    job = json.loads(ev["inputs"]["post"])
    n = check(job)
    state = t.load_state()
    if len(t.posted_today(state, now)) >= t.DAILY_MAX:
        print("오늘은 하루 한도를 다 써서 올리지 않음")
        sys.exit(7)
    if any(h.get("ok") and h.get("own") and t.norm_kw(h.get("keyword", "")) == t.norm_kw(job["keyword"])
           for h in state["history"]):
        print("이미 올린 주제라 다시 올리지 않음")
        sys.exit(8)
    related = [h for h in reversed(state["history"])
               if h.get("ok") and h.get("own") and h.get("url") and h.get("category") == job["category"]][:4]
    paths, alts = prepare_images(job, t.OUT_DIR)
    print("글 준비 완료 (본문 %d자, 사진 %d장)" % (n, len(paths)))
    entry = {"date": now.strftime("%Y-%m-%d"), "ts": now.timestamp(), "own": True, "category": job["category"],
             "keyword": job["keyword"], "title": job["title"], "tags": job["tags"], "visibility": "public"}
    try:
        entry.update(ok=True, url=tistory_upload.publish(
            blog=t.BLOG, title=job["title"], html_body=build(job, now, related), images=paths, alts=alts,
            tags=job["tags"], category=job["category"], visibility="public", new_category=True) or "")
        print("발행 완료")
    except tistory_upload.EmptyPost:
        entry.update(ok=True, error="empty", url="")
        raise
    except Exception as e:
        # 자동 글의 재시도 규칙을 건드리지 않게, 실패는 기록하지 않는다
        entry = None
        print("발행 실패: %s %s" % (type(e).__name__, str(e).split("\n")[0][:120].replace(t.BLOG or "\0", "***")))
        sys.exit(3)
    finally:
        if entry:
            state["history"].append(entry)
            t.save_state(state)


if __name__ == "__main__":
    main()
