# 티스토리 로그인 상태 만들기 — 내 PC 에서 직접 실행하는 도우미
#
# 자동 발행은 깃허브 서버에서 도는데, 거기서 카카오 로그인을 하면 2단계 인증·보안문자에
# 막힌다. 그래서 내 PC 에서 브라우저를 띄워 사람이 직접 로그인하고,
# 로그인 쿠키(tistory.com 것만)를 파일로 저장해 깃허브 시크릿에 넣는다.
#
# 준비 (처음 한 번):
#   pip install playwright
#   python -m playwright install chromium
#
# 실행:
#   python scripts/tistory_login.py 블로그주소   (xxx.tistory.com 의 xxx)
#
#   1) 크로미움 창이 뜨면 카카오 계정으로 평소처럼 로그인
#   2) 로그인이 끝나 티스토리 화면으로 돌아오면 자동으로 저장하고 창이 닫힘
#   3) 생긴 tistory_state.b64.txt 내용을 통째로 복사해서
#      깃허브 저장소 → Settings → Secrets and variables → Actions →
#      TISTORY_STATE 시크릿에 붙여넣기
#   4) 두 파일(tistory_state.json, tistory_state.b64.txt)은 비밀번호와 같다.
#      시크릿에 넣은 뒤 지우고, 절대 커밋하거나 남에게 보내지 말 것.
#
# 쿠키가 만료되면(보통 몇 주) 자동 발행이 "로그인 만료"로 멈춘다. 그때 이걸 다시 실행.
import base64
import json
import sys
import time

from playwright.sync_api import sync_playwright

if len(sys.argv) < 2:
    sys.exit("사용법: python tistory_login.py 블로그주소  (xxx.tistory.com 의 xxx)")
BLOG = sys.argv[1]


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(locale="ko-KR")
        page = ctx.new_page()
        page.goto("https://www.tistory.com/auth/login")
        print("브라우저 창에서 카카오 로그인을 해 주세요. (최대 10분 기다립니다)")

        deadline = time.time() + 600
        ok = False
        while time.time() < deadline:
            names = {c["name"] for c in ctx.cookies()
                     if c["domain"].endswith("tistory.com")}
            if "TSSESSION" in names:
                ok = True
                break
            time.sleep(2)
        if not ok:
            print("로그인을 확인하지 못했습니다. 다시 실행해 주세요.")
            browser.close()
            sys.exit(1)

        # 관리 화면이 열리는지로 진짜 로그인 확인
        page.goto("https://%s.tistory.com/manage/newpost/?type=post" % BLOG)
        time.sleep(4)
        if "/auth/login" in page.url or "kakao.com" in page.url:
            print("관리 화면이 열리지 않습니다. 블로그 주소(%s)와 계정을 확인해 주세요." % BLOG)
            browser.close()
            sys.exit(1)

        state = ctx.storage_state()
        # 카카오 계정 쿠키는 빼고 티스토리 것만 남긴다(유출돼도 피해 범위를 줄이기 위해)
        state["cookies"] = [c for c in state["cookies"] if c["domain"].endswith("tistory.com")]
        state["origins"] = [o for o in state.get("origins", [])
                            if "tistory.com" in o.get("origin", "")]
        browser.close()

    raw = json.dumps(state, ensure_ascii=False)
    with open("tistory_state.json", "w", encoding="utf-8") as f:
        f.write(raw)
    with open("tistory_state.b64.txt", "w") as f:
        f.write(base64.b64encode(raw.encode("utf-8")).decode())
    print("저장 완료: tistory_state.b64.txt 내용을 TISTORY_STATE 시크릿에 넣으세요.")
    print("넣은 뒤에는 두 파일을 지우세요.")


if __name__ == "__main__":
    main()
