# 티스토리 글 올리기 (브라우저 자동화)
#
# [왜 브라우저 자동화인가]
#   티스토리 Open API(글쓰기 API)는 2024년 2월에 종료됐다. 남은 방법은 사람이 쓰듯
#   관리 화면(글쓰기 에디터)을 직접 조작하는 것뿐이다. Playwright(크로미움)로 한다.
#
# [로그인]
#   크롬에서 복사한 TSSESSION 쿠키 값을 TISTORY_COOKIE 시크릿에 넣는다(또는 PC 에서
#   scripts/tistory_login.py 로 만든 값을 TISTORY_STATE 에). 서버에서 아이디/비밀번호로
#   로그인하는 건 카카오 보안문자에 막혀서(실측) 쓰지 않는다.
#   로그인 상태는 TISTORY_STATE_KEY 로 암호화해서 .state/tistory_state.enc 에 이어 저장한다.
#   쿠키가 만료되면 카카오 로그인 유지 상태로 다시 들어가 보고, 안 되면 LoginExpired.
#   그때는 TISTORY_COOKIE 를 새 값으로 바꾸면 된다.
#
# [에디터 조작 순서]
#   1) 새 글 화면 열기 (예전에 쓰다 만 글을 이어 쓸지 물으면 '아니오')
#   2) 사진 파일을 에디터의 첨부 입력칸에 넣어 티스토리 서버에 올린다
#      -> 에디터 안에 [##_Image|kage@...|...##] 형태의 사진 코드가 생긴다
#   3) HTML 모드로 바꾸고, 생긴 사진 코드를 뽑아서 본문의 {{IMG_CARD}} 같은
#      자리표시에 끼워 넣은 최종 HTML 로 통째로 바꾼다
#   4) 제목·카테고리·태그 입력 → 완료 → 공개/비공개 선택 → 발행
#
import base64
import hashlib
import json
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

IMG_TOKEN_RE = re.compile(r"\[##_Image\|.*?_##\]", re.S)
IMG_TAG_RE = re.compile(r"<figure[^>]*>.*?</figure>|<img[^>]+>", re.S)

# 공개 설정 라디오 버튼 id (티스토리 발행 레이어)
VIS_IDS = {"public": "open20", "protected": "open15", "private": "open0"}
VIS_TEXT = {"public": "공개", "protected": "보호", "private": "비공개"}


class LoginExpired(Exception):
    pass


class SiteUnreachable(Exception):
    """글쓰기 화면이 아예 안 열림. 글을 올리기 전이라 다시 시도해도 중복되지 않는다."""


class EmptyPost(Exception):
    """글은 발행됐는데 본문이 비어 있음. 자동 발행을 멈춰야 한다."""


STATE_ENC = os.path.join(".state", "tistory_state.enc")


def _cipher():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    k = os.environ.get("TISTORY_STATE_KEY", "").strip()
    if len(k) < 16:
        return None
    return AESGCM(hashlib.sha256(k.encode("utf-8")).digest())


def secret_state():
    """시크릿으로 받은 로그인 상태.
    TISTORY_COOKIE : 크롬 개발자도구에서 복사한 TSSESSION 쿠키 값 (설치 없이 하는 방법)
    TISTORY_STATE  : tistory_login.py 가 만든 storage_state (JSON 또는 base64)"""
    ck = os.environ.get("TISTORY_COOKIE", "").strip()
    if ck:
        # 'TSSESSION=값' 으로 붙여넣었거나 따옴표가 딸려 와도 값만 남긴다
        ck = re.sub(r"^TSSESSION\s*[=:]\s*", "", ck).strip().strip('"\'; ')
        return {"cookies": [{"name": "TSSESSION", "value": ck, "domain": ".tistory.com",
                             "path": "/", "expires": time.time() + 365 * 86400,
                             "httpOnly": True, "secure": True, "sameSite": "Lax"}],
                "origins": []}
    raw = os.environ.get("TISTORY_STATE", "").strip()
    if raw:
        if not raw.startswith("{"):
            raw = base64.b64decode(raw).decode("utf-8")
        return json.loads(raw)
    return None


def load_state_dict():
    """로그인 상태(storage_state dict). 암호화 파일 → TISTORY_STATE 시크릿 → 로컬 파일 순."""
    if os.path.exists(STATE_ENC):
        try:
            c = _cipher()
            if c:
                blob = base64.b64decode(open(STATE_ENC).read().strip())
                return json.loads(c.decrypt(blob[:12], blob[12:], None).decode("utf-8"))
        except Exception as e:
            print("저장된 로그인 상태를 풀지 못함(키가 바뀌었을 수 있음): %s" % type(e).__name__)
    st = secret_state()
    if st:
        return st
    path = os.environ.get("TISTORY_STATE_FILE", "tistory_state.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return None


def _clean_state(state):
    """티스토리·카카오 쿠키만 남긴다(TSSESSION 은 여러 개여도 모두 남겨 다음에 하나씩 시도)."""
    keep = [c for c in state.get("cookies", [])
            if c.get("domain", "").lstrip(".").endswith(("tistory.com", "kakao.com"))]
    return {"cookies": keep, "origins": []}


def save_state_dict(state):
    """키가 있을 때만 암호화해서 저장. 다음 실행이 이어 쓴다(커밋은 워크플로가)."""
    c = _cipher()
    if not c or not state:
        return False
    nonce = os.urandom(12)
    blob = nonce + c.encrypt(nonce, json.dumps(state).encode("utf-8"), None)
    os.makedirs(".state", exist_ok=True)
    tmp = STATE_ENC + ".tmp"
    with open(tmp, "w") as f:
        f.write(base64.b64encode(blob).decode())
    os.replace(tmp, STATE_ENC)
    return True


def _click_text(page, pattern):
    """'동의하고 계속하기' 같은 버튼을 글자로 찾아 누른다. 눌렀으면 True."""
    btn = page.locator("button, a[role=button], input[type=submit]").filter(
        has_text=re.compile(pattern))
    try:
        if btn.count() and btn.first.is_visible():
            btn.first.click()
            return True
    except Exception:
        pass
    return False


def _logged_in(url):
    return "tistory.com" in url and "/auth/login" not in url and "kakao.com" not in url


def kakao_login(page):
    """카카오 로그인 유지 상태가 살아 있으면 그걸로 티스토리에 다시 들어간다.
    안 되면 LoginExpired (TISTORY_COOKIE 를 새로 넣어야 함)."""
    page.goto("https://www.tistory.com/auth/login", wait_until="domcontentloaded",
              timeout=60000)
    time.sleep(2)
    page.locator("a.link_kakao_id").first.click()
    time.sleep(4)
    if not _logged_in(page.url):
        _kakao_password_login(page)
    for _ in range(3):   # 계정 선택·동의 화면이면 넘어감
        if _logged_in(page.url):
            print("카카오 로그인 유지 상태로 다시 로그인됨")
            return True
        if not _click_text(page, r"^(동의하고 계속하기|계속하기)$"):
            break
        time.sleep(3)
    raise LoginExpired("로그인 쿠키 만료. 크롬에서 TSSESSION 값을 다시 복사해 "
                       "TISTORY_COOKIE 시크릿을 바꿔 주세요")


def _kakao_password_login(page):
    """KAKAO_ID / KAKAO_PW 시크릿이 있으면 카카오 로그인 화면에 직접 입력한다.
    값은 절대 출력하지 않는다. 보안문자·2단계 인증·새 기기 확인이 뜨면 자동으로는 못 넘긴다."""
    kid = os.environ.get("KAKAO_ID", "").strip()
    kpw = os.environ.get("KAKAO_PW", "")
    if not kid or not kpw or "accounts.kakao.com" not in page.url:
        return
    idbox = _first_visible(page, ['input[name="loginId"]', 'input#loginId--1',
                                  'input[name="email"]', 'input[type="email"]'], timeout=8000)
    pwbox = _first_visible(page, ['input[name="password"]', 'input[type="password"]'], timeout=3000)
    if not idbox or not pwbox:
        print("카카오 로그인 입력칸을 못 찾음")
        return
    print("카카오 아이디·비밀번호로 로그인 시도")
    idbox.fill(kid)
    pwbox.fill(kpw)
    # '로그인 상태 유지' 체크(있으면)
    for sel in ['input[name="saveSignedIn"]', 'input#saveSignedIn--4', 'input[type="checkbox"]']:
        try:
            cb = page.locator(sel).first
            if cb.count() and not cb.is_checked():
                cb.check(force=True)
            break
        except Exception:
            continue
    btn = _first_visible(page, ['button[type="submit"]', 'button.submit', 'button.btn_g.highlight'])
    if btn:
        btn.click()
    else:
        pwbox.press("Enter")
    for _ in range(10):
        time.sleep(2)
        if _logged_in(page.url) or "accounts.kakao.com" not in page.url:
            break
    if "accounts.kakao.com" in page.url:
        # 어떤 화면에서 막혔는지만(주소 경로·안내 문구 일부) 남긴다
        try:
            msg = page.evaluate("() => (document.querySelector('.desc_error, .txt_error, .tit_g, h2, h1') || {}).innerText || ''")
        except Exception:
            msg = ""
        print("카카오 로그인 막힘: %s %s" % (urllib.parse.urlparse(page.url).path, (msg or "")[:60].replace(kid, "***")))


def _is_login_page(url):
    return ("/auth/login" in url or "accounts.kakao.com" in url
            or "kauth.kakao.com" in url)


def _first_visible(page, selectors, timeout=0):
    for sel in selectors:
        loc = page.locator(sel)
        try:
            if timeout:
                loc.first.wait_for(state="attached", timeout=timeout)
            if loc.count():
                return loc.first
        except Exception:
            continue
    return None


def _editor_image_count(page):
    """에디터에 들어간 사진 수. HTML 모드(CodeMirror) → TinyMCE 내용 → 편집 iframe 순으로 센다."""
    return page.evaluate(r"""() => {
        const cnt = v => (v.match(/\[##_Image\|/g) || []).length + (v.match(/<img/g) || []).length;
        const cm = document.querySelector('.CodeMirror');
        if (cm && cm.CodeMirror && cm.offsetParent !== null) return cnt(cm.CodeMirror.getValue());
        try {
            if (window.tinymce && tinymce.activeEditor) return cnt(tinymce.activeEditor.getContent() || '');
        } catch (e) {}
        let n = 0;
        document.querySelectorAll('iframe').forEach(fr => {
            try { n += fr.contentDocument.querySelectorAll('img, figure.imageblock').length; } catch (e) {}
        });
        return n;
    }""")


def _smart_click(page, selector, timeout=5000):
    """보통 클릭을 해 보고, 화면에 안 보여서(툴바 접힘 등) 안 되면 페이지 스크립트로 누른다."""
    loc = page.locator(selector).first
    try:
        loc.click(timeout=timeout)
        return True
    except Exception:
        pass
    try:
        return bool(page.evaluate(
            "s => { const e = document.querySelector(s); if (!e) return false; e.click(); return true; }",
            selector))
    except Exception:
        return False


def dump_ui(page, why):
    """구조 확인용: 버튼·입력칸의 id/class/aria-label 만 로그에 남긴다(글 내용·계정 정보는 안 찍음)."""
    try:
        info = page.evaluate(r"""() => {
            const out = [];
            const pick = e => [e.tagName.toLowerCase(), e.id || '', (e.className && e.className.baseVal === undefined ? e.className : '').toString().slice(0, 50),
                               e.getAttribute('aria-label') || e.getAttribute('title') || '', e.getAttribute('type') || '',
                               e.offsetParent !== null ? 'V' : 'h'].join('|');
            document.querySelectorAll('button, input[type=file], [id*=attach], [id*=editor-mode], [id*=publish], [role=menuitem]')
                .forEach(e => { if (out.length < 80 && (e.offsetParent !== null || e.id)) out.push(pick(e)); });
            document.querySelectorAll('iframe').forEach(f => out.push('iframe|' + (f.id || '') + '|' + (f.className || '')));
            out.push('tinymce|' + (window.tinymce && tinymce.activeEditor ? tinymce.activeEditor.id : 'none'));
            return out;
        }""")
        print("[UI 구조 %s] 창 크기 %s" % (why, page.viewport_size))
        for line in info:
            print("   " + line)
    except Exception as e:
        print("UI 구조 확인 실패: %s" % type(e).__name__)


def _dump_inputs(page):
    try:
        info = page.evaluate(r"""() => [...document.querySelectorAll('input[type=file]')].map((e, i) => {
            let p = e.parentElement, chain = [];
            for (let k = 0; p && k < 3; k++, p = p.parentElement)
                chain.push((p.id ? '#' + p.id : '') + (typeof p.className === 'string' ? '.' + p.className.split(' ')[0] : ''));
            return i + '|id=' + (e.id || '') + '|name=' + (e.name || '') + '|accept=' + (e.accept || '') +
                   '|multiple=' + e.multiple + '|' + chain.join(' < ');
        })""")
        print("[파일 입력칸 %d개]" % len(info))
        for line in info:
            print("   " + line)
    except Exception as e:
        print("입력칸 확인 실패: %s" % type(e).__name__)


def _wait_image(page, before, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _editor_image_count(page) > before:
            return True
        time.sleep(1)
    return False


def _upload_image(page, path):
    before = _editor_image_count(page)
    _dump_inputs(page)
    # 1) 페이지의 파일 입력칸을 하나씩 시도 (사진용 accept 가 있는 것 먼저)
    inputs = page.locator('input[type="file"]')
    order = sorted(range(inputs.count()),
                   key=lambda i: "image" not in (inputs.nth(i).get_attribute("accept") or ""))
    for i in order:
        try:
            inputs.nth(i).set_input_files(path)
        except Exception:
            continue
        print("사진 넣음(입력칸 %d) → 업로드 대기" % i)
        if _wait_image(page, before, 20):
            return True
    # 2) 보이는 툴바 메뉴를 열어 '사진' 항목 → 파일 선택 창
    # 실측: 보이는 툴바 첫 버튼(mceu_0) 메뉴에 사진/파일/슬라이드쇼가 있다
    for opener in ["#mceu_0-open", "#mceu_1-open", "#mceu_2-open", "#attach-layer-btn"]:
        if not page.locator(opener).count():
            continue
        _smart_click(page, opener)
        time.sleep(1)
        try:
            labels = page.evaluate(r"""() => [...document.querySelectorAll(
                '.mce-menu-item, [role=menuitem], .mce-floatpanel button, .mce-floatpanel li')]
                .filter(e => e.offsetParent !== null)
                .map(e => (e.id || '') + ':' + (e.innerText || '').trim().slice(0, 12))""")
            print("[%s 메뉴] %s" % (opener, " / ".join(labels[:20])))
        except Exception:
            pass
        item = page.locator(".mce-menu-item, [role=menuitem], .mce-floatpanel li, .mce-floatpanel button"
                            ).filter(has_text=re.compile(r"^\s*사진\s*$"))
        if not item.count():
            page.keyboard.press("Escape")
            continue
        try:
            with page.expect_file_chooser(timeout=6000) as fc:
                item.first.click(timeout=4000)
            fc.value.set_files(path)
            print("사진 넣음(%s 메뉴의 사진) → 업로드 대기" % opener)
            if _wait_image(page, before, 60):
                return True
        except Exception as e:
            print("%s 메뉴로 사진 넣기 실패: %s" % (opener, type(e).__name__))
    dump_ui(page, "사진 업로드 실패")
    raise RuntimeError("사진을 에디터에 넣지 못함: %s" % os.path.basename(path))


def _editor_content(page):
    """지금 편집기에 들어 있는 내용(HTML 모드면 CodeMirror, 아니면 TinyMCE)."""
    return page.evaluate(r"""() => {
        const cm = document.querySelector('.CodeMirror');
        if (cm && cm.CodeMirror && cm.offsetParent !== null) return cm.CodeMirror.getValue();
        if (window.tinymce && tinymce.activeEditor) return tinymce.activeEditor.getContent() || '';
        return '';
    }""") or ""


def _plain(t):
    import html as _h
    return re.sub(r"\s+", "", _h.unescape(re.sub(r"<[^>]+>", " ", t or "")))


def _probe_text(html_body):
    """본문이 들어갔는지 확인할 문장 조각: 첫 본문 문단의 앞부분."""
    for m in re.finditer(r'<p data-ke-size="size16"[^>]*>(.*?)</p>', html_body, re.S):
        t = _plain(m.group(1))
        if len(t) >= 12:
            return t[:12]
    return _plain(html_body)[:12]


def _content_ok(page, probe, n_images):
    src = _editor_content(page)
    has_text = probe in _plain(src)
    imgs = len(IMG_TOKEN_RE.findall(src)) + len(re.findall(r"<img", src))
    return has_text and imgs >= n_images


def _ensure_html_mode(page):
    cm = page.locator(".CodeMirror")
    if cm.count() and cm.first.is_visible():
        return
    _smart_click(page, "#editor-mode-layer-btn-open")
    time.sleep(0.5)
    for sel in ("#editor-mode-html-tistory", "#editor-mode-html"):   # 확인 창은 dialog 핸들러가 '확인'
        if page.locator(sel).count():
            _smart_click(page, sel)
            break
    page.wait_for_selector(".CodeMirror", state="visible", timeout=20000)
    time.sleep(0.5)


def _set_category(page, category):
    if not category:
        return
    try:
        _smart_click(page, "#category-btn")
        time.sleep(0.5)
        items = page.locator("#category-list [role=option], #category-list .mce-menu-item, "
                             "#category-list li, #category-list div")
        target = items.filter(has_text=category)
        if target.count():
            target.last.click()   # 바깥 컨테이너가 아니라 가장 안쪽 항목
            return
        print("카테고리 '%s' 를 찾지 못해 기본 카테고리로 발행" % category)
        page.keyboard.press("Escape")
    except Exception as e:
        print("카테고리 설정 실패(계속 진행): %s" % e)


def _has_category(page, category):
    """글쓰기 화면의 카테고리 목록에 이 이름이 있는지."""
    _smart_click(page, "#category-btn")
    time.sleep(0.8)
    flat = lambda t: re.sub(r"\s+", "", t or "")
    names = page.locator("#category-list [role=option], #category-list .mce-menu-item, "
                         "#category-list li, #category-list div").all_inner_texts()
    page.keyboard.press("Escape")
    time.sleep(0.3)
    return any(flat(category) == flat(n).lstrip("-") for n in names)


CATEGORY_DUMP_JS = r"""() => {
    // 공개 로그라 정해 둔 낱말 말고는 글자를 모두 가린다
    const ok = /카테고리|추가|저장|확인|취소|수정|이동|삭제|변경|사항|입력|이름|주제|선택|설정/g;
    const root = document.querySelector('#kakaoContent, #mArticle, main') || document.body;
    const out = [];
    const walk = (e, d) => {
        if (out.length > 110 || ['SCRIPT', 'STYLE', 'SVG', 'IFRAME'].includes(e.tagName.toUpperCase())) return;
        const r = e.getBoundingClientRect(), t = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join('').trim();
        if (r.width && r.height && (t || e.children.length === 0 || /INPUT|BUTTON|A|LABEL|FORM|LI/.test(e.tagName)))
            out.push(' '.repeat(Math.min(d, 12)) + e.tagName.toLowerCase() + '.' + String(e.className).slice(0, 34).replace(/\s+/g, '.')
                + (e.disabled ? '[꺼짐]' : '') + (e.type ? '(' + e.type + ')' : '') + (t ? ' "' + ((t.match(ok) || ['…']).join('')) + '"' : ''));
        [...e.children].forEach(c => walk(c, d + 1));
    };
    walk(root, 0);
    return out;
}"""


def make_category(page, blog, name):
    """관리 화면에서 카테고리를 하나 더한다. 이미 있는 카테고리는 건드리지 않는다."""
    _goto(page, "https://%s.tistory.com/manage/category" % blog)
    time.sleep(3)
    step = "처음"

    def press(pattern, what):
        """보이고 켜져 있는 것 가운데 하나를 누른다."""
        found = page.get_by_text(re.compile(pattern))
        for i in reversed(range(found.count())):
            one = found.nth(i)
            if one.is_visible() and one.is_enabled() and not re.search(
                    r"btn_off|disabled", one.evaluate("e => (e.closest('button,a') || e).className + ''")):
                one.click(timeout=8000, force=True)     # 글자 위에 투명한 단추가 덮여 있다
                time.sleep(1.5)
                return
        raise RuntimeError("%s 단추를 못 찾음" % what)

    try:
        step = "추가"
        page.evaluate("() => document.querySelectorAll('input').forEach(e => e.dataset.old = '1')")
        # 화면 아래 설정에도 글자 칸이 있어서, 새로 생긴 칸만 고른다
        box = page.locator("input:not([data-old]):not([type=button]):not([type=checkbox])"
                           ":not([type=radio]):not([type=hidden]):visible")
        add = page.locator(".lab_add input[type=button]").last
        ways = [("단추", lambda: add.click(timeout=5000)),
                ("단추 강제", lambda: add.click(timeout=5000, force=True)),
                ("코드로", lambda: add.evaluate("e => e.click()")),
                ("엔터", lambda: add.press("Enter", timeout=5000)),
                ("글자", lambda: press(r"^\s*카테고리\s*추가\s*$", "카테고리 추가"))]
        for how, go in ways:
            try:
                go()
            except Exception as e:
                print("  추가(%s): %s" % (how, str(e).split("\n")[0][:80]))
            time.sleep(2)
            print("  추가(%s) → 새 칸 %d개" % (how, box.count()))
            if box.count():
                break
        else:
            print("  " + page.locator(".lab_add").last.evaluate(
                "e => e.parentElement.outerHTML.replace(/>[^<]+</g, '>…<').slice(0, 900)"))
            raise RuntimeError("이름 칸이 안 나옴")
        step = "이름"
        box.first.click(timeout=8000)
        page.keyboard.type(name, delay=40)      # 직접 쳐야 화면이 바뀐 것을 알아챈다
        time.sleep(0.7)
        step = "확인"
        near = box.first.evaluate(r"""e => {
            for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
                const t = [...p.querySelectorAll('button, a, label, input[type=button], input[type=submit]')]
                    .find(x => /^\s*확인\s*$/.test(x.innerText || x.value || ''));
                if (t) { t.dataset.okay = '1'; return true; }
            }
            return false;
        }""")
        if near:
            page.locator("[data-okay]").first.click(timeout=8000, force=True)
        else:
            page.keyboard.press("Enter")
        time.sleep(1.5)
        step = "저장"
        press(r"^\s*변경\s*사항\s*저장\s*$", "변경사항 저장")
        time.sleep(3)
        print("카테고리 저장 누름")
    except Exception as e:
        print("[카테고리 화면, '%s' 단계에서 막힘: %s]" % (step, type(e).__name__))
        for line in page.evaluate(CATEGORY_DUMP_JS):
            print("  " + line)
        raise


def _set_tags(page, tags):
    box = _first_visible(page, ["#tagText", 'input[placeholder*="태그"]'])
    if box is None:
        print("태그 입력칸을 찾지 못함(계속 진행)")
        return
    for t in tags[:10]:
        t = re.sub(r"[#,]", "", t).strip()
        if not t:
            continue
        box.click()
        box.fill(t)
        box.press("Enter")
        time.sleep(0.2)


def _find_post_url(page, blog):
    try:
        page.goto("https://%s.tistory.com/manage/posts/" % blog, wait_until="domcontentloaded")
        time.sleep(2)
        src = page.content()
        ids = []
        for a, b in re.findall(r"%s\.tistory\.com/(?:m/)?(\d+)|/manage/newpost/(\d+)"
                               % re.escape(blog), src):
            ids.append(int(a or b))
        if ids:
            return "https://%s.tistory.com/%d" % (blog, max(ids))
    except Exception as e:
        print("글 주소 확인 실패: %s" % e)
    return ""


def _goto(page, url, tries=3):
    """티스토리가 가끔 1분 넘게 응답이 없다. 아직 글을 올리기 전이라 다시 열어도 안전하다."""
    for i in range(tries):
        try:
            return page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            if i + 1 == tries:
                raise SiteUnreachable("티스토리 관리 화면이 안 열림: %s" % type(e).__name__)
            print("관리 화면이 안 열림(%s) → 다시 시도" % type(e).__name__)
            time.sleep(10)


def _ensure_login(ctx, page, url, state):
    """url(관리 화면)을 열고, 로그인 화면으로 가면 저장된 쿠키 후보·시크릿 쿠키로 다시 시도."""
    _goto(page, url)
    time.sleep(2)
    if _is_login_page(page.url):
        # 티스토리는 로그인 쿠키(TSSESSION)를 새 값으로 바꿔 주기도 해서, 저장된 상태에
        # 옛 값과 새 값이 같이 들어 있을 수 있다(그러면 옛 값 때문에 로그인 화면으로 감).
        # 후보 값을 하나씩만 넣어 보며 되는 것을 찾는다. 마지막 후보는 시크릿 쿠키.
        base = [c for c in (state or {}).get("cookies", []) if c.get("name") != "TSSESSION"]
        cands = [c for c in (state or {}).get("cookies", []) if c.get("name") == "TSSESSION"]
        cands.sort(key=lambda c: -(c.get("expires") or 0))
        sec = secret_state()
        if sec and sec.get("cookies"):
            cands += [c for c in sec["cookies"] if c.get("name") == "TSSESSION"]
        print("저장된 로그인 안 됨 → 쿠키 후보 %d개 시도" % len(cands))
        seen_v = set()
        for i, ck in enumerate(cands):
            if ck["value"] in seen_v:
                continue
            seen_v.add(ck["value"])
            ctx.clear_cookies()
            ctx.add_cookies(base + [dict(ck, domain=".tistory.com", path="/")])
            _goto(page, url)
            time.sleep(2)
            if not _is_login_page(page.url):
                print("로그인 됨(후보 %d/%d)" % (i + 1, len(cands)))
                save_state_dict(_clean_state(ctx.storage_state()))
                break
    if _is_login_page(page.url):
        # 그래도 안 되면 카카오 로그인 유지 상태로 시도
        print("로그인 필요 → 카카오 로그인 시도")
        kakao_login(page)
        save_state_dict(ctx.storage_state())
        _goto(page, url)
        time.sleep(2)
        if _is_login_page(page.url):
            raise LoginExpired("다시 로그인했지만 관리 화면이 안 열림")


def with_alt(tok, alt):
    """사진 코드에 대체 텍스트(사진 설명)를 넣는다. 이미지 검색과 화면 낭독기가 읽는다."""
    alt = re.sub(r"\s+", " ", re.sub(r"[^가-힣A-Za-z0-9 ,.%·-]", " ", alt)).strip()[:80]
    if not alt or re.search(r'"alt"\s*:\s*"[^"]|\balt="[^"]', tok):
        return tok
    if tok.startswith("[##_Image|"):
        new = re.sub(r'"alt"\s*:\s*""\s*,?\s*', "", tok)
        return re.sub(r'\|\{(?=")', lambda m: '|{"alt":"%s",' % alt, new, count=1)
    return re.sub(r"<img\b(?:\s+alt=\"\")?", lambda m: '<img alt="%s"' % alt, tok, count=1)


def publish(blog, title, html_body, images, tags, category="", visibility="private", alts=None,
            new_category=False, headless=True):
    """발행하고 글 주소를 돌려준다(못 찾으면 빈 문자열). 실패하면 예외."""
    from playwright.sync_api import sync_playwright

    state = load_state_dict()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=ko-KR"])
        ctx = browser.new_context(storage_state=state, locale="ko-KR",
                                  timezone_id="Asia/Seoul", user_agent=UA,
                                  viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        seen = []

        def on_dialog(d):
            msg = d.message or ""
            seen.append(msg)
            # 'HTML 모드로 전환' / '페이지를 떠나시겠습니까' 는 확인,
            # '작성 중인 글이 있습니다. 이어서 작성할까요?' 는 취소(새로 쓰기)
            if re.search(r"HTML|모드|전환|떠나|나가", msg) and "이어서" not in msg:
                d.accept()
            else:
                d.dismiss()
        page.on("dialog", on_dialog)

        try:
            _ensure_login(ctx, page, "https://%s.tistory.com/manage/newpost/?type=post&returnURL=ENTRY"
                          % blog, state)
            page.wait_for_selector("#post-title-inp", timeout=30000)
            time.sleep(1.5)

            if new_category and not _has_category(page, category):
                print("카테고리가 아직 없음 → 새로 만듦")
                make_category(page, blog, category)
                _goto(page, "https://%s.tistory.com/manage/newpost/?type=post&returnURL=ENTRY" % blog)
                page.wait_for_selector("#post-title-inp", timeout=30000)
                time.sleep(1.5)
                if not _has_category(page, category):
                    dump_ui(page, "새 카테고리가 목록에 없음")
                    raise RuntimeError("새 카테고리를 만들지 못함 → 글을 올리지 않음")

            # 1) 사진 올리기 (순서대로 업로드 → 에디터에 생긴 사진 코드 순서와 같음)
            order = [k for k in dict.fromkeys(re.findall(r"\{\{(IMG_[A-Z0-9]+)\}\}", html_body)) if images.get(k)]
            for k in order:
                _upload_image(page, os.path.abspath(images[k]))
                time.sleep(1)

            # 2) 본문 넣기. 편집기(TinyMCE)에 직접 넣는다.
            #    [실측 2026-12] HTML 모드의 CodeMirror 에 setValue 한 본문은 저장에 반영되지 않아
            #    사진만 있는 빈 글이 발행됐다. 그래서 편집기 API 로 넣고, 안 되면 HTML 모드로.
            probe = _probe_text(html_body)

            def build_final():
                try:
                    src = _editor_content(page)
                except Exception as e:
                    if "업로드" in str(e):
                        return None      # 아직 업로드 중 → 기다림
                    raise
                tokens = IMG_TOKEN_RE.findall(src) or IMG_TAG_RE.findall(src)
                if len(tokens) < len(order):
                    return None
                f = html_body
                for k, tok in zip(order, tokens[-len(order):] if order else []):
                    tok = with_alt(tok, (alts or {}).get(k) or "")
                    f = f.replace("{{%s}}" % k, tok if tok.startswith("<") else "<p>%s</p>" % tok)
                return re.sub(r"\{\{IMG_[A-Z0-9]+\}\}", "", f)

            # 사진 업로드가 아직 끝나지 않았으면 편집기가 "이미지 업로드가 완료된 후 시도해 주세요"
            # 라며 거부한다. 끝날 때까지 기다렸다가(최대 2분) 다시 넣는다.
            ok = False
            final = None
            has_mce = page.evaluate("() => !!(window.tinymce && tinymce.activeEditor)")
            deadline = time.time() + 240
            waited = 0
            while True:
                final = build_final()
                if final is None:
                    if time.time() > deadline:
                        raise RuntimeError("사진 업로드가 4분 넘게 안 끝남(필요 %d장)" % len(order))
                    if waited % 15 == 0:
                        print("사진 업로드 마무리 대기")
                    time.sleep(3)
                    waited += 3
                    continue
                if not has_mce:
                    break
                try:
                    page.evaluate("""v => { const ed = tinymce.activeEditor;
                        ed.setContent(v); ed.undoManager && ed.undoManager.add();
                        ed.setDirty && ed.setDirty(true); ed.fire('change'); ed.fire('input');
                        ed.save && ed.save(); }""", final)
                except Exception as e:
                    if "업로드" in str(e) and time.time() < deadline:
                        print("사진 업로드 마무리 대기")
                        time.sleep(3)
                        continue
                    raise
                time.sleep(1)
                ok = _content_ok(page, probe, len(order))
                print("본문 넣기(편집기): %s" % ("확인됨" if ok else "반영 안 됨"))
                break
            if not ok:
                _ensure_html_mode(page)
                page.evaluate("""v => { const cm = document.querySelector('.CodeMirror').CodeMirror;
                    cm.setValue(v); cm.save && cm.save(); }""", final)
                time.sleep(1)
                ok = _content_ok(page, probe, len(order))
                print("본문 넣기(HTML 모드): %s" % ("확인됨" if ok else "반영 안 됨"))
            if not ok:
                raise RuntimeError("본문이 편집기에 들어가지 않음 → 빈 글 발행을 막기 위해 중단")

            # 3) 제목·카테고리·태그
            page.fill("#post-title-inp", title)
            _set_category(page, category)
            _set_tags(page, tags)

            # 4) 발행 직전에 한 번 더 확인(빈 글 방지) → 완료 → 공개 설정 → 발행
            if not _content_ok(page, probe, len(order)):
                raise RuntimeError("발행 직전 확인에서 본문이 비어 있음 → 중단")
            _smart_click(page, "#publish-layer-btn")
            time.sleep(1.5)
            vid = VIS_IDS.get(visibility, "open0")
            radio = page.locator("#" + vid)
            if radio.count():
                radio.check(force=True)
            else:
                page.get_by_text(VIS_TEXT.get(visibility, "비공개"), exact=True).first.click()
            time.sleep(0.5)
            _smart_click(page, "#publish-btn")
            page.wait_for_url(lambda u: "/manage/newpost" not in u, timeout=60000)
            time.sleep(2)
            url = _find_post_url(page, blog)
            st_now = _clean_state(ctx.storage_state())
            before_v = {c["value"] for c in (state or {}).get("cookies", []) if c.get("name") == "TSSESSION"}
            now_v = [c for c in st_now["cookies"] if c.get("name") == "TSSESSION"]
            print("로그인 쿠키 %d개, 새로 받은 것 %d개"
                  % (len(now_v), sum(1 for c in now_v if c["value"] not in before_v)))
            save_state_dict(st_now)   # 갱신된 쿠키를 이어 쓰도록 저장
            # 발행된 글을 열어 본문이 실제로 들어갔는지 확인
            if url and visibility == "public":
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(2)
                    if probe not in _plain(page.content()):
                        raise EmptyPost("발행된 글에 본문이 없음")
                    print("발행된 글 본문 확인됨")
                except EmptyPost:
                    raise
                except Exception as e:
                    print("발행된 글 확인 못함: %s" % type(e).__name__)
            return url
        except (LoginExpired, EmptyPost):
            raise
        except Exception as e:
            dump_ui(page, "실패 시점")
            # 주소 전체는 블로그가 드러나므로 경로만 (공개 저장소 로그)
            print("현재 화면: %s / 확인창: %s"
                  % (urllib.parse.urlsplit(page.url).path, seen))
            raise
        finally:
            browser.close()


def keepalive(blog, headless=True):
    """로그인이 오래 놀면 풀리므로, 글을 안 올리는 시간에도 가끔 관리 화면을 열어
    로그인을 이어 가고 새로 받은 쿠키를 저장한다."""
    from playwright.sync_api import sync_playwright
    state = load_state_dict()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=ko-KR"])
        ctx = browser.new_context(storage_state=state, locale="ko-KR",
                                  timezone_id="Asia/Seoul", user_agent=UA,
                                  viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        try:
            _ensure_login(ctx, page, "https://%s.tistory.com/manage" % blog, state)
            st_now = _clean_state(ctx.storage_state())
            before_v = {c["value"] for c in (state or {}).get("cookies", []) if c.get("name") == "TSSESSION"}
            now_v = [c for c in st_now["cookies"] if c.get("name") == "TSSESSION"]
            print("로그인 유지 확인: 쿠키 %d개, 새로 받은 것 %d개"
                  % (len(now_v), sum(1 for c in now_v if c["value"] not in before_v)))
            save_state_dict(st_now)
        finally:
            browser.close()


def edit_posts(blog, jobs, apply_edits, apply_swaps=None, photo_fns=None, headless=True):
    """이미 올라간 글을 열어 고치고 다시 저장한다(작업표 설명은 tistory_fix.py). 실패한 개수를 돌려준다.
    로그에는 글 번호 대신 순번만 찍는다."""
    from playwright.sync_api import sync_playwright
    state = load_state_dict()
    bad = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=ko-KR"])
        ctx = browser.new_context(storage_state=state, locale="ko-KR",
                                  timezone_id="Asia/Seoul", user_agent=UA,
                                  viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()

        def on_dialog(d):
            msg = d.message or ""
            if re.search(r"HTML|모드|전환|떠나|나가", msg) and "이어서" not in msg:
                d.accept()
            else:
                d.dismiss()
        page.on("dialog", on_dialog)
        try:
            _ensure_login(ctx, page, "https://%s.tistory.com/manage" % blog, state)
            for i, job in enumerate(jobs, 1):
                try:
                    _edit_one(page, blog, job, apply_edits, apply_swaps, photo_fns)
                    print("%d/%d 완료%s" % (i, len(jobs), " (비공개)" if job.get("private") else ""))
                except Exception as e:
                    bad += 1
                    print("%d/%d 실패: %s %s" % (i, len(jobs), type(e).__name__, str(e).split("\n")[0][:80]
                                               .replace(blog, "***")))
                    if bad >= 2:
                        dump_ui(page, "고치기 실패")
                        print("두 번 실패해서 멈춤")
                        break
                time.sleep(4)
            save_state_dict(_clean_state(ctx.storage_state()))
        finally:
            browser.close()
    return bad


def _remove_tags(page, hashes):
    """해시(공백·# 제외한 태그 글자)가 맞는 태그의 지우기 버튼을 누른다. 못 지워도 글 고치기는 계속한다."""
    digest = lambda t: hashlib.sha256(re.sub(r"[\s#]+", "", t).encode("utf-8")).hexdigest()[:16]
    try:                        # 태그 칸은 편집기보다 늦게 생긴다
        page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_selector('#tagText, input[placeholder*="태그"]', state="attached", timeout=6000)
        time.sleep(1)
    except Exception:
        pass
    pick = """document.querySelector('#tagText') || document.querySelector('input[placeholder*="태그"]')"""
    # 입력칸에서 위로 올라가며 지우기 버튼(또는 delete/del/remove/close 류 이름)이 있는 묶음을 찾는다
    btn = "button, [class*=del], [class*=Del], [class*=remove], [class*=close]"
    # 태그가 10개로 꽉 차면 입력칸이 사라진다. 그때는 화면 전체의 지우기 버튼에서 찾는다(해시가 맞는 것만 누름).
    find = """() => { const box = %s;
        let a = box || document.body; if (box) for (let k = 0; k < 5 && a.parentElement; k++) { a = a.parentElement;
            if (a.querySelectorAll('%s').length) break; }
        window.__tagBtns = [...a.querySelectorAll('%s')];
        return window.__tagBtns.map(b => { const p = b.parentElement.cloneNode(true);
            p.querySelectorAll('%s, input').forEach(x => x.remove());
            return p.textContent; }); }""" % (pick, btn, btn, btn)
    done = 0
    for _ in range(len(hashes)):
        texts = page.evaluate(find)
        idx = next((i for i, t in enumerate(texts) if digest(t) in hashes), None)
        if idx is None:
            break
        page.evaluate("i => window.__tagBtns[i].click()", idx)
        time.sleep(0.5)
        if len(page.evaluate(find)) < len(texts):
            done += 1
    print("   태그 %d개 중 %d개 지움" % (len(hashes), done))
    if done < len(hashes):       # 구조만 찍는다(태그 글자는 찍지 않음)
        print("   태그 영역: " + page.evaluate("""() => { let a = %s, o = [];
            for (let k = 0; a && k < 5; k++, a = a.parentElement)
                o.push(a.tagName + '#' + a.id + '.' + (a.getAttribute('class') || '') + ' [' +
                    [...a.children].map(c => c.tagName + '.' + (c.getAttribute('class') || '')
                        + '(' + [...c.children].map(d => d.tagName + '.' + (d.getAttribute('class') || '')).slice(0, 4).join(',') + ')')
                    .slice(0, 5).join(' ') + ']');
            return o.join(' | ') || '입력칸 없음: ' + [...document.querySelectorAll('[class*=tag], [id*=tag]')]
                .map(e => e.tagName + '#' + e.id + '.' + (e.getAttribute('class') || '')).slice(0, 25).join(', '); }""" % pick))


def _upload_new(page, src, paths):
    """편집기에 사진을 올리고, 새로 생긴 사진 코드만 올린 순서대로 돌려준다."""
    toks = lambda s: IMG_TOKEN_RE.findall(s) or IMG_TAG_RE.findall(s)
    old, out = set(toks(src)), []
    for path in paths:
        _upload_image(page, path)
        for _ in range(60):             # 업로드가 끝나기 전에는 편집기가 내용을 주지 않는다
            time.sleep(2)
            try:
                new = [x for x in toks(_editor_content(page)) if x not in old]
            except Exception as e:
                if "업로드" in str(e):
                    continue
                raise
            if len(new) == 1:
                break
        else:
            raise RuntimeError("새 사진 코드를 찾지 못함")
        old.add(new[0])
        out += new
    return out


def _edit_one(page, blog, job, apply_edits, apply_swaps=None, photo_fns=None):
    _goto(page, "https://%s.tistory.com/manage/newpost/%d?type=post&returnURL=ENTRY" % (blog, int(job["id"])))
    page.wait_for_selector("#post-title-inp", timeout=30000)
    # 기존 글이 편집기에 다 불러와질 때까지
    src = ""
    for _ in range(30):
        time.sleep(1)
        cur = _editor_content(page)
        if len(_plain(cur)) > 200 and cur == src and page.input_value("#post-title-inp").strip():
            break
        src = cur
    else:
        raise RuntimeError("기존 글을 불러오지 못함")
    count = lambda s: len(IMG_TOKEN_RE.findall(s)) + len(re.findall(r"<img", s))
    tokens = _upload_new(page, src, photo_fns[0](job["photo"])) if job.get("photo") else []
    if job.get("del") or job.get("cut") or job.get("swap") or tokens:
        new, missing = apply_edits(src, job.get("del") or [], job.get("cut") or [])
        if job.get("swap"):
            new, left = apply_swaps(new, job["swap"])
            missing += left
        if tokens:
            new, left = photo_fns[1](new, job["photo"], tokens)
            missing += left
        if missing:
            raise RuntimeError("고칠 곳 %d개를 못 찾아 건드리지 않음" % missing)
        if count(new) != count(src) or len(_plain(new)) < 400:
            raise RuntimeError("고친 결과가 이상해서 건드리지 않음")
        page.evaluate("""v => { const ed = tinymce.activeEditor;
            ed.setContent(v); ed.undoManager && ed.undoManager.add();
            ed.setDirty && ed.setDirty(true); ed.fire('change'); ed.fire('input');
            ed.save && ed.save(); }""", new)
        time.sleep(1)
        got = _editor_content(page)
        text = lambda s: _plain(IMG_TOKEN_RE.sub("", s))
        if text(got) != text(new) or count(got) != count(src) or any(
                re.search(r"kage@[^|]+", x) and re.search(r"kage@[^|]+", x).group(0) not in got for x in tokens):
            raise RuntimeError("고친 본문이 편집기에 그대로 들어가지 않음")
        print("   글자 %d → %d, 사진 %d장 유지" % (len(_plain(src)), len(_plain(got)), count(got)))
    if job.get("untag"):
        _remove_tags(page, job["untag"])
    _smart_click(page, "#publish-layer-btn")
    time.sleep(1.5)
    want = "private" if job.get("private") else "public"
    radio = page.locator("#" + VIS_IDS[want])
    if not radio.count():
        raise RuntimeError("공개 설정을 찾지 못함")
    radio.check(force=True)
    time.sleep(0.5)
    if not radio.is_checked():
        raise RuntimeError("공개 설정이 바뀌지 않음")
    _smart_click(page, "#publish-btn")
    page.wait_for_url(lambda u: "/manage/newpost" not in u, timeout=60000)
    time.sleep(1)
