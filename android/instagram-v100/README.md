# MANDOO STUDIO / Instagram Android v1.0.0

Build: `ig-android-100-alpha.002` / Preview only

## 적용 기준
- 첨부 iOS `인스타 미디어 다운로드.shortcut` 재디코딩: WFWorkflowActions 396개, 원본 빌드 `ig-120-rc.001`.
- 기존 `min5ol/mandooxanx`의 `android/youtube-v110/mdx_app.py`, `docs/android/youtube/index.html`, `docs/android/youtube/updates.json` 설치·메뉴·SAF 계약에 맞춤.
- Android `main.py`는 iOS A/B/U/F/C/D/E 실행 흐름을 직접 연결하고 `engine.py`는 원본 엔진 기반의 이식본입니다. PhotoKit, WKWebView 및 URL 콜백은 Android 플랫폼 어댑터로 대체했습니다.

## 배치
ZIP의 상대 경로를 GitHub 저장소 루트에 그대로 추가합니다. 기존 파일을 수정하거나 교체하지 않습니다.

```
android/instagram-v100/           # 개발 소스, 테스트, 설치 런처
  engine.py
  main.py
  android.py
  mdx_ui.py
  setup-auth.sh
  launch.sh
  router.sh
  payload.sha256
  test_preview.py
docs/android/instagram/preview/  # 자가 포함 설치 페이지
  index.html
  updates.json
```

배포 이후 테스트 주소: `https://min5ol.github.io/mandooxanx/android/instagram/preview/`.
아직 GitHub에 커밋하지 않았습니다. 위 경로는 예정 주소이며 현재 접속 가능하다고 보장하지 않습니다. 설치 페이지는 HTTPS Chrome에서 폴더 선택 API를 사용하는 구조로, 단순 파일 미리보기 환경에서는 설치 기능을 보장하지 않습니다.
정식 제품 목록(`docs/index.html`, `docs/updates.json`)은 건드리지 않습니다. Preview update manifest는 별도입니다.

## 설치 및 실행
1. Google Play Termux를 이미 설치했으면 페이지 02부터 진행합니다.
2. 제품 추가하기 → Termux 최상위 폴더 → 이 폴더 사용 → 허용.
3. 설치 실행하기 → 공유 목록의 Termux → 설치 완료 확인.
4. Instagram 게시물 공유 → Termux, 또는 홈 화면 Termux 기본 바로가기 위젯에서 인스타 미디어 다운로드 실행.

제품 등록 폴더는 `~/mdx_studio/mdx_installers/instagram-v100-alpha002`입니다. Python 환경은 제품별 venv. 사용자 설정과 작업·인증 정보는 `~/mdx_studio_alpha/mdx_instagram`에 유지합니다. 기존 YouTube 공유 실행기는 `~/bin/termux-url-opener.mdx-instagram-alpha002-prev.bak`으로 원본 바이트를 보존합니다. Instagram 설치 마커 및 Instagram 링크만 새 런처가 처리하고 나머지는 이전 실행기에 그대로 전달합니다. 기존 YouTube 위젯의 `--mdx-direct`도 이전 실행기로 전달합니다. 다른 제품의 설치기가 나중에 공유 실행기를 변경할 수 있으므로 설치 순서 회귀 검증은 기기에서 필요합니다.

## 첫 기기 검증 순서
1. 기존 유튜브가 설치된 상태에서 Instagram preview 등록 및 설치.
2. Instagram 직접 실행 메뉴 표시와 취소.
3. Instagram 로그인 → 브라우저 패키지 설치 및 공식 웹 로그인 → 연결 상태 확인.
4. 공유 실행: 사진, 영상, 릴스 커버, 캐러셀 전체/개별, 스토리 현재/전체/개별, 음악 선택 3종, 하이라이트, 프로필.
5. Pictures/Movies 권한, 게시일/다운로드 날짜, 항상 설정, 설명·링크 복사, 복귀.
6. 로그아웃, 재로그인, 유튜브 공유 및 위젯 실행 회귀 검사.

## 검증 범위 및 제한
- 오프라인 자동화 테스트 11개 통과. URL 정규화, 날짜 메뉴, 스토리 음악 메뉴, 단일 항목, Android dialog 응답 검증, 체크박스, 업데이트 검증, SAF URI/권한 선택, 실제 FFmpeg fixture 기반 SAF 저장/미확인 분기(가짜 Android backend), 로컬 미리보기 HTTP GET/POST, 공유 라우터 위임 테스트.
- Python/Bash/JavaScript 문법 검사, HTML 내장 8개 파일의 소스 및 SHA-256 일치 확인.
- 실제 Galaxy 기기, 실제 SAF API, Android Chrome 파일 등록, Instagram 네트워크 요청은 미검증.
- 로그인은 별도 APK를 요구하지 않는 Termux 내부 Firefox + TigerVNC + noVNC 후보. 최초 패키지 설치 동의가 필요하며, Google Play판의 x11 패키지 사용 가능성과 로그인 성공을 검증해야 합니다. 사용자 로그인은 공식 Instagram 웹 페이지에서 진행합니다. 매 저장마다 인증 UI를 열지 않습니다. 설치 또는 인증이 실패하면 오류 제보 정보로 확인합니다.
- JPEG/MP4/MOV 외 형식의 원본 게시 날짜 기록은 제한될 수 있으며 SAF 저장 후 갤러리 정렬은 앱별 차이가 있습니다. 지원되지 않는 형식은 원본을 내부 작업 폴더에 보존합니다. 저장 요청이 불명확한 경우 자동 재저장하지 않습니다.
- Python 라이브러리 버전은 아직 Android 실기기 검증 후 고정할 예정이며, 이번 빌드의 의존성 설치 성공은 검증하지 않았습니다.
- 실제 정식 배포용 업데이트 매니페스트와 제품 목록은 기기 검증 후 별도로 반영해야 합니다.
