# TransTube

유튜브 영상에 **싱크가 맞는 DeepL 번역 자막**을 오버레이로 띄우는 크롬 확장프로그램.

- 자막 있는 영상 → 유튜브 캡션 트랙을 가져와 DeepL 텍스트 API로 번역 (경로 A, 구현됨)
- 자막 없는 영상 → 숨김 두 번째 플레이어로 앞질러 재생하며 오디오를 캡처, 로컬 faster-whisper로
  STT 후 DeepL 번역 (경로 B, M3에서 구현)

자세한 설계는 승인된 계획 문서 참고.

## 구조

```
extension/   크롬 확장프로그램 (Manifest V3)
server/      프록시 백엔드 (FastAPI) — DeepL 키 보관, 캡션/STT 처리
```

## 백엔드 실행

선처리(오디오 추출) 경로는 **deno**가 필요합니다 (yt-dlp가 유튜브 JS 챌린지를 풀 때 사용). 없으면
일부 영상 추출이 실패하고 실시간 STT로 폴백합니다.

**Windows (한 줄 실행)** — 최초 실행 시 venv 생성·의존성 설치·**deno.exe 자동 다운로드**(관리자/
winget/PowerShell 불필요)까지 모두 처리:
```bat
cd server
run.bat
```
`.env`가 자동 생성되니 열어서 `DEEPL_API_KEY`를 채우세요. 모델/포트 변경:
`set WHISPER_MODEL=medium && set PORT=8001 && run.bat`

> deno 자동 다운로드가 막히면(오프라인 등) `deno.exe`를 직접 받아 `server\bin\deno.exe`에 두면 됩니다.
> 없어도 추출만 실패하고 실시간 STT로 폴백합니다.

**macOS/Linux (수동):**
```bash
brew install deno
cd server
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
cp .env.example .env        # DEEPL_API_KEY 입력 (비우면 fake 번역 모드)
WHISPER_MODEL=small ./.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

확인:
```bash
curl -s -X POST http://127.0.0.1:8000/captions \
  -H 'Content-Type: application/json' \
  -d '{"videoId":"jNQXAC9IVRw","sourceLang":"auto","targetLang":"KO"}'
```

## 확장프로그램 로드

1. Chrome → `chrome://extensions` → 우상단 **개발자 모드** 켜기
2. **압축해제된 확장 프로그램을 로드** → `extension/` 폴더 선택
3. 유튜브 영상 페이지(`youtube.com/watch?v=...`)로 이동하면 번역 자막이 표시됨
4. 툴바 아이콘(팝업) 또는 옵션 페이지에서 언어·스타일·백엔드 주소 설정

기본 백엔드 주소는 `http://localhost:8000`. 다른 곳에 띄웠다면 옵션에서 변경.

## STT 경로 (자막 없는 영상)

자막이 없는 영상에서는 확장프로그램이 **현재 플레이어의 오디오를 `captureStream()`으로 실시간
캡처** → 백엔드 `/stt` WebSocket → 로컬 faster-whisper 전사 → DeepL 번역 → 자막 표시합니다.

- STT 모델은 환경변수로 조절: `WHISPER_MODEL`(tiny/base/small/medium, 기본 base),
  `WHISPER_DEVICE`(cpu), `WHISPER_COMPUTE`(int8). 예: `WHISPER_MODEL=small ./.venv/bin/python -m uvicorn main:app --port 8000`
- 실시간 캡처라 **자막이 말보다 몇 초 지연**됩니다(앞질러 보는 리드 버퍼는 향후 개선 항목).
- 옵션의 "자막 소스 경로"에서 `STT만`으로 강제하거나, `자동`이면 자막 없는 영상에서 자동 전환됩니다.
- ⚠️ 일부 영상은 `captureStream()`이 오디오를 못 줄 수 있음 — 콘솔의 `[TransTube/STT]` 로그로 확인.

## 현재 상태

- [x] M1 — 오버레이 + 싱크 렌더링
- [x] M2 — 캡션 경로 (timedtext + DeepL 번역) end-to-end
- [x] M3 — STT 경로 (captureStream → faster-whisper → DeepL). 백엔드 검증 완료, 브라우저 캡처는 실사용 검증 필요
- [ ] M4 — 다듬기 (리드 버퍼/2배속, seek 재구성, 광고 스킵)
