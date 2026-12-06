# daily

시그널 실시간 검색어로 키워드를 고르고, Gemini로 글을 써서 블로그에 하루 15개를 올립니다.

- 발행 시각: 한국시간 07:10부터 1시간 간격으로 15개 (마지막 21:10)
- 같은 이슈를 다룬 키워드는 48시간 안에 다시 쓰지 않음
- 사진: 직접 그린 제목 카드 + Pixabay 무료 사진(선택). 저작권 문제 없는 것만 사용
- 처음에는 비공개로 올라감. 공개로 바꾸려면 `.github/workflows/daily.yml`에서
  `TISTORY_VISIBILITY: private`를 `public`으로 수정
- 블로그 주소·이름은 시크릿으로만 받고, 발행 기록과 로그인 상태는 암호화해서 저장

## 처음 설정

Settings → Secrets and variables → Actions → New repository secret

| 이름 | 내용 | 필수 |
|---|---|---|
| `TISTORY_BLOG` | 블로그 주소 앞부분 (`xxx.tistory.com`의 `xxx`) | 예 |
| `TISTORY_BLOG_TITLE` | 블로그 이름. 마무리 문구와 대표 이미지에 들어감 | 아니요 |
| `GEMINI_API_KEY` | Gemini API 키 | 예 |
| `TISTORY_COOKIE` | 크롬에서 티스토리 로그인 → F12 → Application → Cookies → `https://www.tistory.com` → `TSSESSION`의 Value | 예 |
| `TISTORY_STATE_KEY` | 아무 긴 문자열(16자 이상). 발행 기록과 로그인 정보를 암호화하는 열쇠 | 예 |
| `PIXABAY_API_KEY` | pixabay.com 무료 API 키. 없으면 제목 카드만 들어감 | 아니요 |
| `TELEGRAM_BOT_TOKEN` + `TISTORY_ALERT_CHAT` | 미리보기·실패 알림을 받을 텔레그램 봇 토큰과 본인 채팅 ID | 미리보기를 보려면 예 |

## 실행

Actions → Daily → Run workflow

- `dry`: 글과 사진만 만들어 텔레그램으로 보내고 올리지는 않음
- `now`: 지금 1개 발행
- `normal`: 예약 실행과 같음(올릴 차례일 때만 발행)
- `login`: 텔레그램으로 카카오 QR을 받아 다시 로그인

설정만 해 두면 이후에는 20분마다 알아서 돌아갑니다.

## 로그인이 만료되면

`TISTORY_COOKIE`를 위와 같은 방법으로 새 값으로 바꾸면 됩니다.
