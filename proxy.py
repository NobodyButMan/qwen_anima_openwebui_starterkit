"""proxy.py — Open WebUI 연동용 OpenAI 호환 /v1 프록시 + Anima 도구 서버(/tools/web) + 생성 이미지(/outputs) 서빙.
기본은 127.0.0.1 에만 열리므로 Open WebUI 는 API 키에 'sk-local' 을 넣으면 됩니다. 키는 절대 로그/응답에 넣지 않습니다."""
import hmac, json, mimetypes, os, re, secrets, threading, time, urllib.request, urllib.error
from pathlib import Path
from urllib.parse import unquote

import vastcore as vc

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"
PROXY_KEY_FILE = HERE / "data" / "proxy_key"
MODEL_ID = "qwen4-35b-anima"
HOOKS = {"start": None, "stop": None}  # app.py 가 채움
OFF_MSG = "클라우드 GPU 서버가 꺼져 있어요. 대시보드(http://127.0.0.1:8790)에서 [서버 켜기]를 눌러 주세요."
LOCAL_ONLY = [True]   # app.py 가 HOST 에 따라 설정
_EP = {"ep": None, "t": 0.0}
_EP_LOCK = threading.Lock()


def proxy_key():
    """선택용 개인 프록시 키 (127.0.0.1 밖(HOST=0.0.0.0 등)으로 열 때 필요). 없으면 자동 생성."""
    k = os.environ.get("PROXY_API_KEY", "").strip()
    if k:
        return k
    if not PROXY_KEY_FILE.exists():
        PROXY_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROXY_KEY_FILE.write_text("sk-local-" + secrets.token_urlsafe(32) + "\n", encoding="utf-8")
        try:
            os.chmod(PROXY_KEY_FILE, 0o600)
        except OSError:
            pass
    return PROXY_KEY_FILE.read_text(encoding="utf-8").strip()


def authorized(h):
    a = h.headers.get("Authorization") or ""
    tok = a[7:].strip() if a.lower().startswith("bearer ") else (h.headers.get("x-api-key") or "")
    if LOCAL_ONLY[0] and tok in ("", "sk-local", "sk-no-key", "none"):
        return True   # 내 컴퓨터 안에서만 열림 -> 아무 키나(또는 sk-local) 허용
    if LOCAL_ONLY[0] and tok == "sk-local":
        return True
    return bool(tok) and hmac.compare_digest(tok.encode(), proxy_key().encode())


def endpoint(force=False):
    with _EP_LOCK:
        ttl = 20 if _EP["ep"] else 5
        if force or time.time() - _EP["t"] > ttl:
            try:
                _EP["ep"] = vc.current_endpoint()
            except Exception:
                _EP["ep"] = None
            _EP["t"] = time.time()
        return _EP["ep"]


def invalidate():
    with _EP_LOCK:
        _EP["t"] = 0.0
    gpu_info_invalidate()


def _send(h, obj, code=200):
    b = json.dumps(obj, ensure_ascii=False).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)


def _err(h, msg, code=503, typ="server_off"):
    _send(h, {"error": {"message": msg, "type": typ, "code": typ, "param": None}}, code)


def _read(h):
    n = int(h.headers.get("Content-Length") or 0)
    if n > 80_000_000:
        raise ValueError("요청이 너무 커요")
    return h.rfile.read(n) if n else b""


def _base_url(h):
    host = h.headers.get("Host")
    if host and LOCAL_ONLY[0]:
        return "http://" + host
    return "http://127.0.0.1:%s" % (os.environ.get("PORT") or "8790")


# ------------------------------------------------------------------ /v1 proxy
def models_list():
    return {"object": "list", "data": [
        {"id": MODEL_ID, "object": "model", "created": 0, "owned_by": "vast-anima", "name": "Qwen4 35B 무검열 + Anima"}]}


SAMPLING_DEFAULTS = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.0}


def fill_sampling(body):
    """요청에 값이 없을 때만 기본값을 채움 -> Open WebUI 채팅별 설정이 있으면 그게 우선."""
    for k, v in SAMPLING_DEFAULTS.items():
        if body.get(k) is None:
            body[k] = v


def handle_v1(h, method):
    if not authorized(h):
        return _err(h, "API 키가 틀렸어요 (로컬에서는 sk-local 을 쓰세요)", 401, "invalid_api_key")
    path = h.path.split("?", 1)[0]
    if method == "GET" and path.rstrip("/") == "/v1/models":
        return _send(h, models_list())
    raw = _read(h) if method == "POST" else b""
    ep = endpoint()
    if not ep:
        return _err(h, OFF_MSG)
    stream = False
    if method == "POST" and raw:
        try:
            body = json.loads(raw)
        except ValueError:
            return _err(h, "JSON 형식이 아니에요", 400, "invalid_request_error")
        if isinstance(body, dict):
            body["model"] = MODEL_ID   # llama-server 는 모델 이름을 신경 쓰지 않음
            if path.endswith("/chat/completions"):
                ctk = body.get("chat_template_kwargs")
                if not isinstance(ctk, dict):
                    ctk = {}
                ctk.setdefault("enable_thinking", False)
                body["chat_template_kwargs"] = ctk
                had_pp = body.get("presence_penalty") is not None
                fill_sampling(body)
                if body.get("max_tokens") is None:
                    body.pop("max_tokens", None)
                if body.get("tools") and not had_pp:
                    body["presence_penalty"] = 0.0  # 도구 호출 JSON 이 깨지지 않게
            stream = bool(body.get("stream"))
            raw = json.dumps(body).encode()
    target = ep[:-3] + h.path  # ep = http://ip:port/v1
    req = urllib.request.Request(target, data=raw if method == "POST" else None, method=method, headers=vc.llm_headers())
    try:
        up = urllib.request.urlopen(req, timeout=900)
    except urllib.error.HTTPError as e:
        data = e.read()
        h.send_response(e.code)
        h.send_header("Content-Type", e.headers.get("Content-Type") or "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)
        return
    except Exception as e:
        invalidate()
        if not endpoint(force=True):
            return _err(h, OFF_MSG)
        return _err(h, "클라우드 서버에 연결 못했어요 (아직 켜지는 중일 수 있어요): %s" % type(e).__name__, 502, "upstream_error")
    try:
        h.send_response(up.status)
        ct = up.headers.get("Content-Type") or "application/json"
        h.send_header("Content-Type", ct)
        h.send_header("Cache-Control", "no-store")
        if stream or "event-stream" in ct:
            h.send_header("X-Accel-Buffering", "no")
            h.end_headers()
            while True:
                line = up.readline()
                if not line:
                    break
                h.wfile.write(line)
                h.wfile.flush()
        else:
            data = up.read()
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        up.close()


# ------------------------------------------------------------------ /outputs (생성 이미지)
def serve_output(h, path):
    rel = unquote(path[len("/outputs/"):])
    base = OUTPUTS.resolve()
    f = (base / rel).resolve()
    if base not in f.parents or not f.is_file():
        return _send(h, {"error": "not found"}, 404)
    data = f.read_bytes()
    h.send_response(200)
    h.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "no-cache")
    h.end_headers()
    h.wfile.write(data)


def list_outputs(limit=24):
    if not OUTPUTS.exists():
        return []
    files = sorted((p for p in OUTPUTS.glob("*/*.png")), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return ["/outputs/%s/%s" % (p.parent.name, p.name) for p in files]


# ------------------------------------------------------------------ GPU 상태 (대시보드)
_GI = {"t": 0.0, "v": None, "busy": None, "refreshing": False}
_GI_LOCK = threading.Lock()
_JOB_FN = [None]  # app.py 가 JOB 상태를 읽는 함수를 넣음
KRW = 1450


def _gi_compute():
    out = {"has_key": vc.has_vast_key(), "on": False, "ready": False,
           "dph": 0, "uptime_s": 0, "accrued": 0, "credit": None, "idle_h": None, "max_life_h": None, "status_error": None}
    if out["has_key"]:
        try:
            s = vc.status()
            ins = s.get("instances") or []
            out.update(credit=s.get("credit"), on=bool(ins), ready=bool(s.get("server_ready")),
                       idle_h=s.get("idle_h"), max_life_h=s.get("max_life_h"),
                       account_instances=s.get("all_instances_in_account"))
            if ins:
                i = ins[0]
                out.update(bid=bool(i.get("is_bid")), outbid=bool(i.get("outbid")),
                           dph=i.get("dph") or 0, uptime_s=i.get("uptime_s") or 0, accrued=i.get("accrued") or 0,
                           gpu=i.get("gpu"), geo=i.get("geo"))
            if s.get("spent_since_start") is not None:
                out["spent_since_start"] = s["spent_since_start"]
        except Exception as e:
            out["status_error"] = "상태 확인 실패: %s" % str(e)[:120]
    if out["ready"]:
        try:
            n = vc.server_ctx()
            if n:
                out["ctx"] = n
        except Exception:
            pass
    return out


def _gi_refresh_bg():
    try:
        v = _gi_compute()
        with _GI_LOCK:
            _GI.update(t=time.time(), v=v)
    finally:
        with _GI_LOCK:
            _GI["refreshing"] = False


def gpu_info_invalidate():
    with _GI_LOCK:
        _GI["t"] = 0.0


_ANIMA_CACHE = {"t": 0.0, "v": None}


def _anima_stage():
    import gentools as gt
    now = time.time()
    if _ANIMA_CACHE["v"] is not None and now - _ANIMA_CACHE["t"] < 3.0:
        return _ANIMA_CACHE["v"]
    v = gt.anima_status()
    _ANIMA_CACHE.update(t=now, v=v)
    return v


def gpu_info():
    job = _JOB_FN[0]() if _JOB_FN[0] else {}
    running = bool(job.get("running"))
    with _GI_LOCK:
        v = _GI["v"]
        age = time.time() - _GI["t"]
        busy_changed = _GI["busy"] is not None and _GI["busy"] != running
        _GI["busy"] = running
    ttl = 2.0 if (running or (v and v.get("on") and not v.get("ready"))) else 6.0
    if v is None or busy_changed or age > 30:
        v = _gi_compute()
        with _GI_LOCK:
            _GI.update(t=time.time(), v=v)
    elif age >= ttl:
        with _GI_LOCK:
            start = not _GI["refreshing"]
            if start:
                _GI["refreshing"] = True
        if start:
            threading.Thread(target=_gi_refresh_bg, daemon=True).start()
    out = dict(v)
    out["progress"] = None
    out["job_running"] = running
    out["error"] = job.get("error") or out.pop("status_error", None)
    out.pop("status_error", None)
    snap = vc.progress_snapshot()
    if running or (out["on"] and not out["ready"]) or snap.get("stage") == "failed":
        out["progress"] = dict(snap)
        out["progress"]["log"] = list(job.get("log") or [])[-6:]
    if out.get("on"):
        out["anima"] = _anima_stage()
    out["outputs"] = list_outputs(12)
    out["krw"] = KRW
    return out


_OFS = {}
_OF_LOCK = threading.Lock()


def _of(mode):
    return _OFS.setdefault(mode, {"t": 0.0, "v": None})


def _refresh_offers(mode):
    c = _of(mode)
    try:
        lst = vc.list_offers(bid=(mode == "bid"))
        auto = vc.auto_pick(lst)
        with _OF_LOCK:
            c.update(t=time.time(), v=(lst, auto[0]["id"] if auto else None))
    except Exception as e:
        with _OF_LOCK:
            c["error"] = str(e)[:200]
    finally:
        c["busy"] = False


def offers_info(force=False, mode="ondemand"):
    mode = "bid" if mode == "bid" else "ondemand"
    c = _of(mode)
    with _OF_LOCK:
        have = c["v"] is not None
        stale = (time.time() - c["t"]) > 25
        start = (force or stale or not have) and not c.get("busy")
        if start:
            c["busy"] = True
    if start:
        th = threading.Thread(target=_refresh_offers, args=(mode,), daemon=True)
        th.start()
        if not have or force:
            th.join(40)
    with _OF_LOCK:
        if c["v"] is None:
            return {"rec": None, "count": 0, "auto": [], "price": [], "speed": [], "krw": KRW, "loading": True,
                    "mode": mode, "error": c.get("error")}
        lst, rec = c["v"]

    def row(o):
        return {"id": o["id"], "geo": o.get("geolocation"), "dph": round(o["dph_total"], 3),
                "krw": int(round(o["dph_total"] * KRW, -1)), "down": int(o.get("inet_down") or 0),
                "rel": round((o.get("reliability2") or 0) * 100, 1),
                "est_min": round(o["_est_s"] / 60.0, 1), "dl_cost": round(o["_dl_cost"], 2),
                "verified": o.get("verification") == "verified", "rec": o["id"] == rec, "bid": bool(o.get("_is_bid"))}
    by_price = sorted(lst, key=lambda o: (o["dph_total"], o["_score"]))
    by_speed = sorted(lst, key=lambda o: (round(o["_est_s"] / 30.0), o["_score"]))
    auto = vc.auto_pick(lst)
    return {"rec": rec, "count": len(lst), "auto": [row(o) for o in auto[:1]], "price": [row(o) for o in by_price[:20]],
            "speed": [row(o) for o in by_speed[:20]], "krw": KRW, "mode": mode}


def status_report():
    if not vc.has_vast_key():
        return {"summary": "Vast API 키가 없어요. 대시보드에서 먼저 저장해 주세요.", "on": False}
    s = vc.status()
    ins = s.get("instances") or []
    lines = []
    if not ins:
        lines.append("서버: 꺼짐 (과금 없음)")
    for i in ins:
        up_m = int(i.get("uptime_s") or 0) // 60
        state = "사용 가능" if i.get("ready") else "켜지는 중 (%s)" % i.get("status")
        lines.append("서버: %s · %s %s" % (state, i.get("gpu") or "GPU", i.get("geo") or ""))
        lines.append("시간당: $%.3f (약 %d원)" % (i.get("dph") or 0, round((i.get("dph") or 0) * KRW)))
        lines.append("켜진 지: %d시간 %d분" % (up_m // 60, up_m % 60))
        lines.append("이번 서버 요금: $%.3f" % (i.get("accrued") or 0))
    lines.append("Vast 잔액: $%.2f" % (s.get("credit") or 0))
    return {"summary": "\n".join(lines), "on": bool(ins), "ready": bool(s.get("server_ready"))}


# ------------------------------------------------------------------ /tools (OpenAPI 도구 서버)
GPU_OPENAPI = {
    "openapi": "3.1.0",
    "info": {"title": "GPU 서버 컨트롤", "version": "1.0", "description": "Vast.ai 클라우드 GPU 서버 켜기/끄기/상태 확인"},
    "paths": {
        "/gpu_status": {"get": {"operationId": "gpu_status", "summary": "GPU 서버 상태와 요금, Vast 잔액을 확인",
                                "responses": {"200": {"description": "상태"}}}},
        "/gpu_start": {"post": {"operationId": "gpu_start", "summary": "GPU 서버 빌리기(켜기). 이미 켜져 있으면 아무것도 안 함. 5~10분 걸림",
                                "responses": {"200": {"description": "결과"}}}},
        "/gpu_stop": {"post": {"operationId": "gpu_stop", "summary": "GPU 서버 삭제(Destroy). 과금이 멈춤",
                               "responses": {"200": {"description": "결과"}}}},
    },
}


def handle_tools(h, method):
    import gentools as gt
    path = h.path.split("?", 1)[0].rstrip("/")
    if path == "/tools/web/openapi.json":
        return _send(h, gt.WEB_OPENAPI)
    if path == "/tools/openapi.json":
        return _send(h, GPU_OPENAPI)
    if path.startswith("/tools/web") or path in ("/tools/gpu_status", "/tools/gpu_start", "/tools/gpu_stop"):
        if not authorized(h):
            return _err(h, "API 키가 틀렸어요 (로컬에서는 sk-local 을 쓰세요)", 401, "invalid_api_key")
    raw = _read(h) if method == "POST" else b""
    if path.startswith("/tools/web/"):
        op = path.split("/")[-1]
        if op == "anima_status":
            return _send(h, gt.anima_status())
        if op == "generate_anima_image" and method == "POST":
            try:
                a = json.loads(raw) if raw else {}
            except ValueError:
                a = {}
            try:
                return _send(h, gt.generate_anima_image(a if isinstance(a, dict) else {}, _base_url(h)))
            except Exception as e:
                return _send(h, {"ok": False, "error": "도구 오류: %s: %s" % (type(e).__name__, str(e)[:200])})
        return _send(h, {"error": "not found"}, 404)
    try:
        if path == "/tools/gpu_status":
            return _send(h, status_report())
        if path == "/tools/gpu_start" and method == "POST" and HOOKS["start"]:
            msg = HOOKS["start"]()
            invalidate()
            return _send(h, {"result": msg})
        if path == "/tools/gpu_stop" and method == "POST" and HOOKS["stop"]:
            msg = HOOKS["stop"]()
            invalidate()
            return _send(h, {"result": msg})
    except vc.VastError as e:
        return _send(h, {"result": "실패: %s" % e}, 400)
    return _send(h, {"error": "not found"}, 404)
