"""gentools.py — Open WebUI 도구 서버(/tools/web)용: Vast GPU 의 Anima(ComfyUI) 로 이미지 생성.
표준 라이브러리만 사용. 키는 절대 응답/로그에 넣지 않습니다."""
import json, os, random, re, time, urllib.request, urllib.error
from pathlib import Path

import vastcore as vc

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"
ANIMA_DEFAULT_NEG = ("lowres, bad anatomy, bad hands, text, error, missing fingers, extra digit, fewer digits, cropped, "
                     "worst quality, low quality, jpeg artifacts, signature, watermark, blurry")
MAX_READ = 60_000_000
PUBLIC_BASE = ["http://127.0.0.1:8790"]   # app.py 가 실제 주소로 바꿔 넣음


def anima_endpoint():
    """지금 켜진 합체 모드 서버의 Anima shim 주소 (http://ip:port). 없으면 None."""
    try:
        for i in vc.our_instances():
            if i.get("actual_status") == "running":
                ep = vc.anima_endpoint_of(i)
                if ep:
                    return ep
    except Exception:
        pass
    st = vc.load_state()
    return st.get("anima_endpoint")


def anima_status():
    """Anima 설치/준비 상태. 반환: {ready, state, stage, message}"""
    if not vc.has_vast_key():
        return {"ready": False, "state": "nokey", "message": "Vast API 키가 없어요. 대시보드에서 먼저 저장해 주세요."}
    try:
        insts = vc.our_instances()
    except Exception as e:
        return {"ready": False, "state": "error", "message": "Vast 상태 확인 실패: %s" % str(e)[:120]}
    if not insts:
        return {"ready": False, "state": "off", "message": "GPU 서버가 꺼져 있어요. 대시보드(http://127.0.0.1:8790)에서 [서버 켜기]를 눌러 주세요."}
    ep = None
    for i in insts:
        ep = ep or vc.anima_endpoint_of(i)
    if not ep:
        return {"ready": False, "state": "booting", "message": "서버 컨테이너가 켜지는 중이에요 (실행 프로그램 받는 중)."}
    try:
        with urllib.request.urlopen(ep + "/health", timeout=6) as r:
            j = json.loads(r.read().decode("utf-8", "replace") or "{}")
            return {"ready": True, "state": "ready", "stage": "ready", "message": j.get("message") or "Anima 준비 완료"}
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read().decode("utf-8", "replace") or "{}")
        except Exception:
            j = {}
        st = j.get("stage") or "loading"
        return {"ready": False, "state": "error" if st == "error" else "installing", "stage": st,
                "message": j.get("message") or "Anima(ComfyUI) 설치/부팅 중"}
    except Exception:
        # shim 이 아직 응답 안 함: Qwen 다운로드 단계일 가능성이 큼
        return {"ready": False, "state": "installing", "stage": "qwen_dl",
                "message": "Qwen 모델 다운로드/서버 준비 중 (끝난 뒤 Anima / ComfyUI 설치 시작)"}


def _int(a, k, d):
    try:
        v = a.get(k)
        return int(float(v)) if v not in (None, "") else d
    except (TypeError, ValueError):
        return d


def _save_png(png, prefix):
    day = time.strftime("%Y-%m-%d")
    hms = time.strftime("%H%M%S")
    d = OUTPUTS / day
    d.mkdir(parents=True, exist_ok=True)
    name = "%s_%s.png" % (hms, prefix)
    n = 1
    while (d / name).exists():
        n += 1
        name = "%s_%s_%d.png" % (hms, prefix, n)
    (d / name).write_bytes(png)
    return "%s/%s" % (day, name)


def generate(prompt, negative_prompt=None, width=832, height=1216, steps=None, cfg=None, seed=None, prefix="anima", characters=None):
    """Anima shim /generate 호출 → PNG bytes. 실패 시 (None, 오류dict)."""
    ep = anima_endpoint()
    if not ep:
        return None, {"error": "Anima 서버 주소를 찾지 못했어요."}
    body = {"prompt": prompt, "negative_prompt": negative_prompt or ANIMA_DEFAULT_NEG,
            "width": int(width), "height": int(height),
            "seed": int(seed) if seed is not None else random.randint(1, 2**32 - 1),
            "sampler_name": "er_sde", "scheduler": "simple"}
    if steps:
        body["steps"] = int(steps)
    if cfg is not None:
        body["cfg"] = float(cfg)
    if characters:
        body["characters"] = characters
    req = urllib.request.Request(ep + "/generate", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + vc.get_llm_key()}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            data = r.read(MAX_READ)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error", "")
        except Exception:
            msg = ""
        return None, {"error": "Anima 생성 실패 (HTTP %d) %s" % (e.code, str(msg)[:200])}
    except Exception as e:
        return None, {"error": "Anima 서버 연결 실패 (%s)" % type(e).__name__}
    if data[:4] != b"\x89PNG":
        return None, {"error": "Anima 응답이 PNG 이미지가 아니에요."}
    return (data, body), None


def generate_anima_image(a, base_url=None):
    """도구: 이미지 1장 생성 → ./outputs/YYYY-MM-DD/HHMMSS_prefix.png 저장 → markdown 반환."""
    a = a or {}
    prompt = str(a.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "prompt 가 비어 있어요. 그리고 싶은 태그(Danbooru 태그)를 prompt 에 넣어 다시 호출하세요."}
    st = anima_status()
    if not st.get("ready"):
        return {"ok": False, "anima_ready": False, "state": st.get("state"), "message": st.get("message"),
                "error": "Anima 가 아직 준비되지 않았어요 (%s). 여기서 멈추고 사용자에게 이 상태를 알려주세요." % (st.get("message") or st.get("state"))}
    _chars_in = [c for c in (a.get("characters") if isinstance(a.get("characters"), list) else [])
                 if (isinstance(c, str) and c.strip()) or (isinstance(c, dict) and str(c.get("prompt") or "").strip())]
    _pl = prompt.lower()
    _multi = (bool(re.search(r"\b1boy\b", _pl)) and bool(re.search(r"\b1girl\b", _pl))) or bool(re.search(
        r"\b(?:2girls?|2boys?|[2-9]\+?(?:people|others)|multiple (?:girls|boys)|couple)\b", _pl))
    if _multi and len(_chars_in) < 2:
        return {"ok": False, "error": "2명 이상이 나오는 장면은 characters 배열에 캐릭터별 position(left/right/center/top/bottom)과 외모(피부색·머리색·눈색·의상)를 분리해서 다시 호출해야 합니다. 평면 prompt 한 줄로 2명을 넣으면 속성이 섞입니다."}
    neg = a.get("negative_prompt")
    neg = str(neg).strip() if neg not in (None, "") else ANIMA_DEFAULT_NEG
    _pos_all = _pl + " " + " ".join((c if isinstance(c, str) else str(c.get("prompt") or "")).lower() for c in _chars_in)
    if not re.search(r"\b(?:4koma|2koma|comic page|manga page)\b", _pos_all):
        _have = {t.strip().lower() for t in neg.split(",")}
        _add = [t for t in ("split screen", "comic", "panel", "2koma", "4koma", "multiple views", "border") if t not in _have]
        if _add:
            neg = (neg.rstrip(", ") + ", " if neg.strip() else "") + ", ".join(_add)
    steps = _int(a, "steps", 30)
    cfg = None
    if a.get("cfg") not in (None, ""):
        try:
            cfg = float(a.get("cfg"))
        except (TypeError, ValueError):
            cfg = None
    seed = _int(a, "seed", None) if a.get("seed") not in (None, "") else None
    chars = []
    for c in (a.get("characters") if isinstance(a.get("characters"), list) else []):
        if isinstance(c, str) and c.strip():
            chars.append({"prompt": c.strip()})
        elif isinstance(c, dict) and str(c.get("prompt") or "").strip():
            item = {"prompt": str(c.get("prompt")).strip()}
            if c.get("position"):
                item["position"] = str(c.get("position")).strip().lower()
            for k in ("x", "y", "width", "height", "strength"):
                if c.get(k) not in (None, ""):
                    item[k] = c.get(k)
            chars.append(item)
    t0 = time.time()
    res, err = generate(prompt, neg, _int(a, "width", 832), _int(a, "height", 1216), steps, cfg, seed, characters=chars or None)
    if err:
        err.update({"ok": False, "안내": "여기서 멈추고 사용자에게 error 내용을 알리세요."})
        return err
    png, body = res
    prefix = re.sub(r"[^\w\-]", "_", str(a.get("filename_prefix") or "anima")).strip("_")[:40] or "anima"
    rel = _save_png(png, prefix)
    url = (base_url or PUBLIC_BASE[0]).rstrip("/") + "/outputs/" + rel
    md = "![%s](%s)" % (prefix, url)
    return {"ok": True, "path": "outputs/" + rel, "saved": str(OUTPUTS / rel), "bytes": len(png),
            "width": body["width"], "height": body["height"], "seed": body["seed"],
            "seconds": round(time.time() - t0, 1), "image_url": url, "markdown": md,
            **({"characters": len(chars)} if chars else {}),
            "안내": "답변에 markdown 값을 그대로 붙이면 채팅에 그림이 보여요. 다음 캐릭터가 있으면 generate_anima_image 를 바로 다시 호출하세요."}


def _op(opid, summary, props, required):
    return {"post": {"operationId": opid, "summary": summary,
                     "requestBody": {"required": bool(required), "content": {"application/json": {"schema": {
                         "type": "object", "properties": props, "required": required}}}},
                     "responses": {"200": {"description": "결과", "content": {"application/json": {"schema": {"type": "object"}}}}}}}


_S = lambda d: {"type": "string", "description": d}
_I = lambda d: {"type": "integer", "description": d}

WEB_OPENAPI = {
    "openapi": "3.1.0",
    "info": {"title": "Anima 이미지 생성 도구", "version": "1.0",
             "description": "Vast GPU 의 Anima(ComfyUI) 로 이미지를 생성하고 채팅에 보여줄 링크를 돌려줘요."},
    "paths": {
        "/generate_anima_image": _op("generate_anima_image",
            "Vast GPU의 Anima(ComfyUI, Anima-Aesthetic v1.1)로 이미지 1장을 바로 생성합니다. "
            "(Generates one image directly with Anima / ComfyUI on the Vast GPU.) "
            "prompt 에는 그리고 싶은 내용만 영어 Danbooru 태그로 넣으세요. 결과의 markdown(![이름](링크)) 을 답변에 그대로 붙이면 채팅에 그림이 보여요. "
            "C/UC 구분 필수: 빼고 싶은(네거티브/UC) 태그는 절대 prompt 에 넣지 말고 반드시 negative_prompt 에만 넣으세요. "
            "작가 화풍은 @작가이름 형식, 가중치는 (@작가이름:1.8~2.2) 처럼 쓰세요. "
            "여러 장을 그릴 때는 한 장씩 순서대로 호출하세요. "
            "인원수 태그는 정확히: 2명이면 '1boy, 1girl' 처럼 실제 인원만 쓰고 '2girl, 1boy, 1girl' 처럼 중복·모순되게 쓰지 마세요. 한 장에는 포즈/체위/행동을 딱 하나만 (서로 충돌하는 포즈 2개 금지). 각 characters 항목에는 그 캐릭터의 피부색·머리색·눈색을 명시하세요 (예: green skin 오크와 함께 나오는 인간은 pale skin). NovelAI 화풍 가중치는 원본 그대로 복사하면 됩니다. 2명 이상인데 characters 가 없으면 오류가 돌아옵니다. "
            "[2명 이상 한 장면 규칙 / Multi-character rule] 한 그림에 2명 이상이 나오면 서로의 머리색·눈색·옷이 섞이지 않도록 반드시 characters 를 쓰세요. "
            "1) prompt 에는 인원수(1boy, 1girl, 2people), 화풍/작가 태그, 배경, 조명, 구도, 그리고 짧은 자연어 위치 설명('On the left, a man with black hair. On the right, a girl with silver hair.' 또는 '왼쪽에는 …, 오른쪽에는 …')만 넣으세요. 두 캐릭터의 외형 태그를 prompt 에 한꺼번에 나열하지 마세요. "
            "2) characters 에는 캐릭터마다 그 캐릭터 한 명의 외형·의상·표정·포즈만 (Danbooru 태그 + 짧은 자연어 문장) position(left/right/center/top/bottom)과 함께 넣으세요. 서버(ComfyUI)가 각 캐릭터를 화면의 해당 영역에만 적용합니다. "
            "1명이면 characters 없이 prompt 만 쓰면 됩니다. (For 2+ characters in one image ALWAYS use characters: keep only count/style/background/lighting and a short 'On the left ... On the right ...' sentence in prompt, and put each character's own appearance in characters with a position.) "
            "ok:false 가 오면 멈추고 사용자에게 error 내용을 알리세요.", {
                "prompt": _S("필수. 그리고 싶은(긍정/C) 태그만. 예: '1girl, solo, long hair, smile, upper body, (@artist name:2.0)'. 빼고 싶은 태그는 넣지 말 것"),
                "negative_prompt": _S("선택. 네거티브(UC) 태그. 생략하면 기본 품질 네거티브 사용"),
                "width": _I("선택. 가로 픽셀 (기본 832, 512~1536)"),
                "height": _I("선택. 세로 픽셀 (기본 1216, 512~1536)"),
                "steps": _I("선택. 샘플링 스텝 (기본 30)"),
                "cfg": {"type": "number", "description": "선택. CFG (기본 4.0, 권장 4~5)"},
                "seed": _I("선택. 시드 (생략하면 랜덤)"),
                "filename_prefix": _S("선택. 저장 파일 이름 앞부분 (예: 캐릭터 이름)"),
                "characters": {"type": "array", "description": "선택. 한 그림에 2명 이상일 때 필수. 캐릭터별 설명과 위치. 각 항목에는 그 캐릭터 한 명의 특징만 넣으세요 (다른 캐릭터 특징 섞지 말 것). 예: [{\"position\": \"left\", \"prompt\": \"1boy, black hair, red eyes, black coat, a young man with black hair and red eyes wearing a black coat\"}, {\"position\": \"right\", \"prompt\": \"1girl, silver hair, blue eyes, white dress, a girl with silver hair and blue eyes in a white dress\"}]",
                               "items": {"type": "object", "properties": {
                                   "position": {"type": "string", "enum": ["left", "right", "center", "top", "bottom"], "description": "이 캐릭터의 화면 위치 (2명이면 보통 left / right)"},
                                   "prompt": _S("이 캐릭터 한 명만의 외형·의상·표정·포즈 (Danbooru 태그 + 짧은 자연어 문장)")},
                                   "required": ["prompt"]}}}, ["prompt"]),
        "/anima_status": {"get": {"operationId": "anima_status",
                                  "summary": "Anima(이미지 생성) 설치/준비 상태를 확인합니다.",
                                  "responses": {"200": {"description": "상태", "content": {"application/json": {"schema": {"type": "object"}}}}}}},
    },
}
