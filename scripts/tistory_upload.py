# 티스토리 글 올리기 (브라우저 자동화)
#
# [왜 브라우저 자동화인가]
#   티스토리 Open API(글쓰기 API)는 2024년 2월에 종료됐다. 남은 방법은 사람이 쓰듯
#   관리 화면(글쓰기 에디터)을 직접 조작하는 것뿐이다. Playwright(크로미움)로 한다.
#
# [로그인] 두 가지 방법 중 하나
#   (가) 핸드폰으로: 워크플로를 mode=login 으로 실행하면 깃허브 서버가 카카오
#       'QR코드 로그인' 화면을 열고, 그 QR 을 텔레그램(TISTORY_ALERT_CHAT)으로 보낸다.
#       카카오톡 > 더보기 > 오른쪽 위 QR 스캔으로 찍으면 로그인된다(5분 안에).
#       * 아이디/비밀번호 자동 입력은 쓰지 않는다. 실측 결과 서버 IP 에서는 카카오가
#         곧바로 보안문자(자동입력 방지)를 띄워서 막힌다. QR 로그인은 막히지 않았다.
#       로그인 상태(쿠키)는 TISTORY_STATE_KEY 로 암호화해서 .state/tistory_state.enc 에
#       저장한다. 공개 저장소라 파일은 누구나 볼 수 있지만, 키 없이는 풀 수 없다.
#       '로그인 상태 유지'를 켜 두므로 티스토리 쿠키가 만료돼도 카카오 쪽 로그인이
#       살아 있으면 QR 없이 다시 들어가고, 그것도 끝났으면 QR 을 다시 보낸다.
#   (나) 설치 없이: 크롬에서 티스토리에 로그인하고 개발자도구(F12) > Application > Cookies
#       에서 TSSESSION 값을 복사해 TISTORY_COOKIE 시크릿에 넣는다.
#   (다) PC 에서: scripts/tistory_login.py 로 만든 쿠키를 TISTORY_STATE 시크릿에 넣는다.
#   둘 다 안 되면 LoginExpired 를 던지고 호출자가 알림을 보낸다.
#
# [에디터 조작 순서]
#   1) 새 글 화면 열기 (예전에 쓰다 만 글을 이어 쓸지 물으면 '아니오')
#   2) 사진 파일을 에디터의 첨부 입력칸에 넣어 티스토리 서버에 올린다
#      -> 에디터 안에 [##_Image|kage@...|...##] 형태의 사진 코드가 생긴다
#   3) HTML 모드로 바꾸고, 생긴 사진 코드를 뽑아서 본문의 {{IMG_CARD}} 같은
#      자리표시에 끼워 넣은 최종 HTML 로 통째로 바꾼다
#   4) 제목·카테고리·태그 입력 → 완료 → 공개/비공개 선택 → 발행
#
# [실패 시]
#   이 저장소는 공개 저장소라 화면 캡처를 Actions 아티팩트로 남기면 누구나 받을 수 있다.
#   그래서 캡처는 TISTORY_ALERT_CHAT(텔레그램)이 설정돼 있을 때 그쪽으로만 보낸다.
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


STATE_ENC = os.path.join(".state", "tistory_state.enc")
LOGIN_WAIT_SECONDS = 285   # QR 스캔을 기다리는 시간 (카카오 QR 유효시간 5분)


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


def tg_text(msg):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TISTORY_ALERT_CHAT", "").strip()
    print("[알림] " + msg)
    if not token or not chat:
        return
    try:
        data = json.dumps({"chat_id": chat, "text": msg}).encode()
        urllib.request.urlopen(urllib.request.Request(
            "https://api.telegram.org/bot%s/sendMessage" % token, data=data,
            headers={"Content-Type": "application/json"}), timeout=10)
    except Exception as e:
        print("텔레그램 알림 실패: %s" % type(e).__name__)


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


def _alert_chat_ready():
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
                and os.environ.get("TISTORY_ALERT_CHAT", "").strip())


def kakao_login(page):
    """카카오 계정으로 티스토리 로그인. 카카오 로그인이 살아 있으면 그대로 들어가고,
    아니면 QR 을 텔레그램으로 보내 스캔을 기다린다. 실패하면 LoginExpired."""
    page.goto("https://www.tistory.com/auth/login", wait_until="domcontentloaded",
              timeout=60000)
    time.sleep(2)
    page.locator("a.link_kakao_id").first.click()
    time.sleep(4)
    for _ in range(3):   # 계정 선택·동의 화면이면 넘어감
        if _logged_in(page.url):
            print("카카오 로그인 유지 상태로 바로 로그인됨")
            return True
        if not _click_text(page, r"^(동의하고 계속하기|계속하기)$"):
            break
        time.sleep(3)

    if not _alert_chat_ready():
        raise LoginExpired("로그인이 필요한데 QR 을 보낼 텔레그램(TISTORY_ALERT_CHAT)이 없음")
    qr_btn = page.locator("button").filter(has_text=re.compile(r"QR\s*코드 로그인"))
    if not qr_btn.count():
        raise LoginExpired("카카오 QR코드 로그인 버튼을 찾지 못함")
    qr_btn.first.click()
    time.sleep(4)
    # '로그인 상태 유지' 켜기 → 다음부터 QR 없이 재로그인 가능
    try:
        box = page.locator("input[type=checkbox]")
        if box.count():
            box.first.check(force=True)
    except Exception:
        pass
    shot = os.path.join(tempfile.gettempdir(), "kakao_qr.png")
    page.screenshot(path=shot)
    send_screenshot(shot, "📱 티스토리 자동글 로그인\n카카오톡 > 더보기 > 오른쪽 위 QR 스캔으로 "
                          "이 QR 을 찍어 주세요. %d분 안에 해야 합니다." % (LOGIN_WAIT_SECONDS // 60 + 1))

    deadline = time.time() + LOGIN_WAIT_SECONDS
    while time.time() < deadline:
        time.sleep(2)
        if _logged_in(page.url):
            print("카카오 QR 로그인 성공")
            return True
        try:
            body = page.inner_text("body")[:3000]
        except Exception:
            continue
        if re.search(r"문제에 답해|자동입력 방지|보안문자|captcha", body, re.I):
            raise LoginExpired("카카오가 보안문자를 요구함. PC 에서 tistory_login.py 방식으로 해야 함")
        if re.search(r"보호조치|이용이 제한|비정상적인", body):
            raise LoginExpired("카카오가 이 로그인을 막음. 카카오 계정 상태를 확인하세요")
        _click_text(page, r"^(동의하고 계속하기|계속하기)$")
    raise LoginExpired("QR 스캔이 %d분 안에 되지 않음" % (LOGIN_WAIT_SECONDS // 60 + 1))


def login_only(blog, headless=True):
    """로그인만 해서 상태를 저장(워크플로 mode=login). 성공하면 True."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=ko-KR"])
        ctx = browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul", user_agent=UA,
                                  viewport={"width": 1400, "height": 1000})
        page = ctx.new_page()
        page.on("dialog", lambda d: d.dismiss())
        try:
            kakao_login(page)
            page.goto("https://%s.tistory.com/manage/newpost/?type=post" % blog,
                      wait_until="domcontentloaded", timeout=60000)
            time.sleep(3)
            if _is_login_page(page.url):
                raise LoginExpired("로그인은 됐지만 %s 블로그 관리 화면이 안 열림 "
                                   "(블로그 주소·계정 확인)" % blog)
            if not save_state_dict(ctx.storage_state()):
                raise LoginExpired("TISTORY_STATE_KEY 시크릿이 없거나 16자보다 짧음")
            return True
        except Exception as e:
            shot = os.path.join(tempfile.gettempdir(), "tistory_login_fail.png")
            try:
                page.screenshot(path=shot)
                send_screenshot(shot, "티스토리 로그인 실패: %s" % str(e)[:300])
            except Exception:
                pass
            raise
        finally:
            browser.close()


def _tg_upload(method, field, path, caption, mime):
    """텔레그램으로 파일 전송. 성공하면 True. (TISTORY_ALERT_CHAT 이 있을 때만)"""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TISTORY_ALERT_CHAT", "").strip()
    if not token or not chat or not os.path.exists(path):
        return False
    boundary = "----tgupload%d" % int(time.time() * 1000)
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path).encode("utf-8")
    body = b"".join([
        b"--%s\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n%s\r\n"
        % (boundary.encode(), chat.encode()),
        b"--%s\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n%s\r\n"
        % (boundary.encode(), caption[:900].encode("utf-8")),
        b"--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
        b"Content-Type: %s\r\n\r\n" % (boundary.encode(), field.encode(), name, mime.encode()),
        data, b"\r\n", b"--%s--\r\n" % boundary.encode()])
    try:
        urllib.request.urlopen(urllib.request.Request(
            "https://api.telegram.org/bot%s/%s" % (token, method), data=body,
            headers={"Content-Type": "multipart/form-data; boundary=" + boundary}),
            timeout=30)
        return True
    except Exception as e:
        print("텔레그램 파일 전송 실패: %s" % type(e).__name__)
        return False


def send_screenshot(png_path, caption):
    return _tg_upload("sendPhoto", "photo", png_path, caption, "image/png")


def send_document(path, caption):
    return _tg_upload("sendDocument", "document", path, caption, "text/html")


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
    """기본 모드(TinyMCE iframe) 또는 HTML 모드(CodeMirror)에 들어간 사진 수."""
    return page.evaluate(r"""() => {
        const cm = document.querySelector('.CodeMirror');
        if (cm && cm.CodeMirror && cm.offsetParent !== null) {
            const v = cm.CodeMirror.getValue();
            return (v.match(/\[##_Image\|/g) || []).length + (v.match(/<img/g) || []).length;
        }
        const fr = document.querySelector('#editor-tistory_ifr');
        if (fr && fr.contentDocument) {
            return fr.contentDocument.querySelectorAll('img, figure.imageblock').length;
        }
        return 0;
    }""")


def _upload_image(page, path):
    before = _editor_image_count(page)
    inp = _first_visible(page, ['input#attach-image', 'input[type="file"][accept*="image"]',
                                'input[type="file"]'])
    if inp is None:
        # 첨부 메뉴를 열어야 입력칸이 생기는 경우
        btn = _first_visible(page, ["#attach-layer-btn", 'button[aria-label="첨부"]'])
        if btn is not None:
            btn.click()
            time.sleep(0.8)
        inp = _first_visible(page, ['input#attach-image', 'input[type="file"][accept*="image"]',
                                    'input[type="file"]'], timeout=5000)
    if inp is None:
        raise RuntimeError("사진 첨부 입력칸을 찾지 못함")
    inp.set_input_files(path)
    deadline = time.time() + 90
    while time.time() < deadline:
        if _editor_image_count(page) > before:
            return True
        time.sleep(1)
    raise RuntimeError("사진 업로드가 끝나지 않음: %s" % os.path.basename(path))


def _ensure_html_mode(page):
    cm = page.locator(".CodeMirror")
    if cm.count() and cm.first.is_visible():
        return
    page.locator("#editor-mode-layer-btn-open").click()
    time.sleep(0.5)
    page.locator("#editor-mode-html").click()   # 확인 창은 dialog 핸들러가 '확인'
    page.wait_for_selector(".CodeMirror", state="visible", timeout=20000)
    time.sleep(0.5)


def _set_category(page, category):
    if not category:
        return
    try:
        page.locator("#category-btn").click(timeout=5000)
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


def publish(blog, title, html_body, images, tags, category="", visibility="private",
            headless=True):
    """발행하고 글 주소를 돌려준다(못 찾으면 빈 문자열). 실패하면 예외."""
    from playwright.sync_api import sync_playwright

    state = load_state_dict()
    shot = os.path.join(tempfile.gettempdir(), "tistory_fail.png")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--lang=ko-KR"])
        ctx = browser.new_context(storage_state=state, locale="ko-KR",
                                  timezone_id="Asia/Seoul", user_agent=UA,
                                  viewport={"width": 1400, "height": 1000})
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
            page.goto("https://%s.tistory.com/manage/newpost/?type=post&returnURL=ENTRY"
                      % blog, wait_until="domcontentloaded", timeout=60000)
            time.sleep(2)
            if _is_login_page(page.url):
                # 저장된(암호화) 쿠키가 만료됐는데 시크릿 쿠키를 새로 넣어 둔 경우 그걸로 다시 시도
                sec = secret_state()
                if sec and sec.get("cookies"):
                    print("저장된 로그인 만료 → 시크릿의 쿠키로 다시 시도")
                    ctx.add_cookies(sec["cookies"])
                    page.goto("https://%s.tistory.com/manage/newpost/?type=post&returnURL=ENTRY"
                              % blog, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(2)
            if _is_login_page(page.url):
                # 그래도 안 되면 카카오 로그인(로그인 유지 상태 또는 텔레그램 QR)
                print("로그인 필요 → 카카오 로그인 시도")
                kakao_login(page)
                save_state_dict(ctx.storage_state())
                page.goto("https://%s.tistory.com/manage/newpost/?type=post&returnURL=ENTRY"
                          % blog, wait_until="domcontentloaded", timeout=60000)
                time.sleep(2)
                if _is_login_page(page.url):
                    raise LoginExpired("다시 로그인했지만 관리 화면이 안 열림")
            page.wait_for_selector("#post-title-inp", timeout=30000)
            time.sleep(1.5)

            # 1) 사진 올리기 (순서대로 업로드 → 에디터에 생긴 사진 코드 순서와 같음)
            order = [k for k in ("IMG_CARD", "IMG_PHOTO") if images.get(k)]
            for k in order:
                _upload_image(page, os.path.abspath(images[k]))
                time.sleep(1)

            # 2) HTML 모드에서 본문 통째로 교체
            _ensure_html_mode(page)
            src = page.evaluate("document.querySelector('.CodeMirror').CodeMirror.getValue()")
            tokens = IMG_TOKEN_RE.findall(src) or IMG_TAG_RE.findall(src)
            if len(tokens) < len(order):
                raise RuntimeError("에디터에서 사진 코드를 %d개만 찾음(필요 %d)"
                                   % (len(tokens), len(order)))
            final = html_body
            for k, tok in zip(order, tokens[-len(order):] if order else []):
                final = final.replace("{{%s}}" % k, tok if tok.startswith("<")
                                      else "<p>%s</p>" % tok)
            final = re.sub(r"\{\{IMG_[A-Z]+\}\}", "", final)
            page.evaluate("v => document.querySelector('.CodeMirror').CodeMirror.setValue(v)",
                          final)
            time.sleep(1)

            # 3) 제목·카테고리·태그
            page.fill("#post-title-inp", title)
            _set_category(page, category)
            _set_tags(page, tags)

            # 4) 완료 → 공개 설정 → 발행
            page.locator("#publish-layer-btn").click()
            time.sleep(1.5)
            vid = VIS_IDS.get(visibility, "open0")
            radio = page.locator("#" + vid)
            if radio.count():
                radio.check(force=True)
            else:
                page.get_by_text(VIS_TEXT.get(visibility, "비공개"), exact=True).first.click()
            time.sleep(0.5)
            page.locator("#publish-btn").click()
            page.wait_for_url(lambda u: "/manage/newpost" not in u, timeout=60000)
            time.sleep(2)
            url = _find_post_url(page, blog)
            save_state_dict(ctx.storage_state())   # 갱신된 쿠키를 이어 쓰도록 저장
            return url
        except LoginExpired:
            raise
        except Exception as e:
            try:
                page.screenshot(path=shot, full_page=False)
                send_screenshot(shot, "티스토리 발행 실패: %s\n주소: %s\n창: %s"
                                % (str(e)[:300], page.url, " / ".join(seen)[:200]))
            except Exception:
                pass
            # 주소 전체는 블로그가 드러나므로 경로만 (공개 저장소 로그)
            print("현재 화면: %s / 확인창: %s"
                  % (urllib.parse.urlsplit(page.url).path, seen))
            raise
        finally:
            browser.close()
