# Vast Anima Starter — 무검열 Qwen4-35B + Anima 삽화, 원클릭 GPU 스타터 킷

Open WebUI(채팅창) + Vast.ai(클라우드 GPU 렌탈) + **Qwen4-35B 무검열** + **Anima-Aesthetic v1.1** 조합을
맥북/윈도우에서 **설치 스크립트 더블클릭(또는 한 줄 실행)** 만으로 똑같이 쓸 수 있게 묶은 공개용 스타터 킷입니다.

- 대시보드에서 **[서버 켜기]** 한 번 → Vast.ai RTX 5090 임대, Qwen 다운로드, Anima/ComfyUI 설치까지 **자동**
- Open WebUI는 **처음 한 번만** 고정 주소 `http://127.0.0.1:8790` 에 연결 → 서버를 껐다 켜도 IP/포트 재입력 없음
- 채팅에서 **"그림 그려줘"** 하면 Qwen이 `generate_anima_image` 도구로 Anima 그림을 뽑아 **채팅창에 바로 보여줌**
- 대시보드에서 Qwen / Anima 설치 진행 상황을 한국어로 실시간 표시, 테스트 생성 버튼 제공
- 끝나면 대시보드의 큰 빨간 **[삭제 (Destroy)]** 버튼으로 과금 종료
- SSH 키 등록 불필요 (Vast REST API + 직접 포트 사용), Docker 불필요, 추가 pip 패키지 없음 (Python 표준 라이브러리만)

## 비용 비교 (대략)

| 항목 | NovelAI Opus 구독 | 이 스타터 킷 (Open WebUI + Vast.ai) |
| :--- | :--- | :--- |
| 과금 방식 | 매달 고정 | 쓴 시간만큼 종량제 |
| 예상 비용 | **월 약 33,000원** | RTX 5090 시간당 약 400~900원 |
| 1회 작업 | - | 20~30분 켜고 삽화 수십 장 + 퇴고 = **약 200~350원** |
| 무검열 LLM | 별도 | Qwen4-35B 무검열 포함 |

※ 가격은 Vast.ai 시세에 따라 달라집니다.

## 3단계 빠른 시작

1. **Python 3.11 설치** → `start_openwebui_mac.sh` (맥) 또는 `start_openwebui_windows.bat` (윈도우) 실행 → Open WebUI 준비
2. **스타터 킷 실행**: `start_mac.sh` / `start_windows.bat` → 대시보드(http://127.0.0.1:8790)에서 **Vast.ai API 키** 입력
3. **Open WebUI에 한 번만 연결**: 연결 `http://127.0.0.1:8790/v1`, 외부 도구 `http://127.0.0.1:8790/tools/web`, 키는 둘 다 `sk-local` → 대시보드에서 [서버 켜기]

자세한 단계: **[맥북 가이드 GUIDE_MAC.md](GUIDE_MAC.md)** · **[윈도우 가이드 GUIDE_WINDOWS.md](GUIDE_WINDOWS.md)**

## ⚠️ 과금 주의: Stop 말고 Destroy

Vast.ai 웹사이트의 **Stop(중지)** 은 GPU 요금만 멈추고 **디스크 보관 요금이 계속** 나갑니다.
작업이 끝나면 반드시 대시보드의 **[삭제 (Destroy)]** 를 누르세요. 서버에는 20분 미사용 / 최대 4시간 뒤 자동 삭제 안전장치가 있지만, 끝난 즉시 직접 삭제하는 것이 가장 안전합니다.

## 파일 구성

| 파일 | 역할 |
| :--- | :--- |
| `app.py` | 대시보드 웹서버 + 켜기/끄기 작업 관리 (포트 8790) |
| `vastcore.py` | Vast.ai API: 서버 검색/임대, 설치 진행 감시, 문제 서버 자동 교체, 삭제 |
| `proxy.py` | OpenAI 호환 고정 프록시(`/v1`) + 도구 서버(`/tools`) + 생성 이미지 서빙(`/outputs`) |
| `gentools.py` | `generate_anima_image` 도구, Anima 설치 상태 확인 |
| `gpu.html` | 한국어 대시보드 화면 |
| `onstart_anima.sh` | GPU 서버 설치 스크립트 (Qwen4-35B IQ3_S → Anima-Aesthetic v1.1 + ComfyUI `--lowvram` + Anima API) |
| `SYSTEM_PROMPT_KO.txt` | Qwen에게 그림 도구 사용법과 Anima 6계명을 알려주는 시스템 프롬프트 |
| `start_*.sh` / `start_*.bat` | 맥 / 윈도우 실행 파일 |

## 개인정보 / 보안

- Vast API 키는 이 폴더의 `.env` 에만 저장됩니다 (`.gitignore` 에 포함).
- 서버는 기본적으로 `127.0.0.1` (내 컴퓨터 안)에서만 열립니다.
- 생성된 그림은 `outputs/날짜/` 폴더에 저장됩니다.

## 라이선스

MIT (LICENSE 참고). 모델 파일은 각 Hugging Face 저장소의 라이선스를 따릅니다.

## 업데이트 내역

- **2026-12-21** — Anima 2명 이상 영역 분리 500 오류(`comfy execution error`) 수정
  - `onstart_anima.sh`: 영역 분리 방식을 `ConditioningSetAreaPercentage` 에서 마스크 방식(`SolidMask` + `FeatherMask` + `MaskComposite` + `ConditioningSetMask`, strength 0.85)으로 바꿨습니다. Anima 는 잠재 텐서가 5차원이라 기존 영역 방식이 KSampler 에서 `IndexError` 로 실패했습니다. 마스크 경계는 안쪽으로 부드럽게 흐려져 좌우가 칼로 자른 듯 갈라지지 않습니다. `characters` 가 없으면 기존과 똑같이 동작합니다.
  - `onstart_anima.sh`: 영역 분리가 실패하면 실제 ComfyUI 오류(노드 이름·메시지)를 로그에 남기고, 기본 프롬프트 + 캐릭터별 위치 문장(`On the left: ...`)으로 한 번 더 일반 생성해서 이미지를 돌려줍니다. 응답 헤더 `X-Anima-Regional-Applied: 1`(영역 분리 성공) 또는 `X-Anima-Regional-Fallback: <오류>`(일반 생성으로 대체)로 결과를 확인할 수 있습니다.
  - 기존 사용자 업데이트 방법: `git pull` 또는 새 ZIP 을 받아 기존 폴더에 덮어쓰고 로컬 앱을 재시작하면 되며, GPU 서버 쪽 변경은 다음에 GPU 를 켤 때 자동 반영됩니다.

- **2026-12-20 (2)** — 2명 장면 가드 + 두 컷(분할 화면) 방지
  - `gentools.py`: `prompt` 에 2명 이상 인원 태그(1boy+1girl, 2girls, 2boys, 2people, multiple girls/boys, couple 등)가 있는데 `characters` 가 2개 미만이면 이미지를 만들지 않고 오류를 돌려줘서 `characters` 로 나눠 다시 호출하게 합니다.
  - `gentools.py`: 네거티브에 split screen, comic, panel, 2koma, 4koma, multiple views, border 를 자동으로 추가합니다 (긍정 프롬프트가 4koma, 2koma, comic page, manga page 를 직접 요청한 경우는 제외).
  - `gentools.py`: 도구 설명에 인원수 태그는 정확히(1boy, 1girl / 2girl, 1boy, 1girl 금지), 한 장에 포즈/행동 하나만, 캐릭터마다 피부색·머리색·눈색 명시를 추가했습니다.

- **2026-12-20** — Anima 로 2명 이상 그릴 때 캐릭터끼리 머리색·눈색·옷이 섞이는 문제 방지
  - `onstart_anima.sh`: Anima API 에 `characters`(캐릭터별 `prompt` + `position`: left/right/center/top/bottom)가 오면 ComfyUI 에서 캐릭터마다 `ConditioningSetAreaPercentage` + `ConditioningCombine` 으로 화면 영역을 나눠 적용합니다. `characters` 가 없으면 기존과 똑같이 동작합니다.
  - `gentools.py`: `generate_anima_image` 에 `characters`(`[{position, prompt}]`) 파라미터를 추가하고, 2명 이상이면 `prompt` 에는 짧은 자연어 위치 설명(`On the left, ... On the right, ...`)만, 캐릭터별 외형·의상은 `characters` 에 나눠 넣도록 규칙을 넣었습니다.
  - 기존 사용자 업데이트 방법: `git pull` 또는 새 ZIP 을 받아 기존 폴더에 덮어쓰고 로컬 앱을 재시작하면 되며, GPU 서버 쪽 변경은 다음에 GPU 를 켤 때 자동 반영됩니다.
