#!/usr/bin/env python3
"""vastcore — Vast.ai on-demand uncensored LLM (+Anima) server core logic (stdlib only).

Cross-platform (macOS / Windows / Linux). All local state lives in ./data next to this file:
  data/state.json, data/llm_api_key, data/prefs.json, data/bad_machines.json
Vast API key: env VAST_API_KEY -> .env (VAST_API_KEY=...) -> data/vast_api_key (saved from the web dashboard).
"""
import re, json, os, secrets, sys, time, threading, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("VAST_ANIMA_DATA") or (HERE / "data"))
ENV_FILE = HERE / ".env"


def load_dotenv():
    """Read KEY=VALUE lines from ./.env into os.environ (without overriding existing variables)."""
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[7:].strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def save_dotenv_value(key, value):
    """Write/replace KEY=VALUE in ./.env (created if missing)."""
    lines = []
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        pass
    out, done = [], False
    for line in lines:
        if re.match(r"\s*(export\s+)?%s\s*=" % re.escape(key), line):
            if not done:
                out.append("%s=%s" % (key, value))
                done = True
            continue
        out.append(line)
    if not done:
        out.append("%s=%s" % (key, value))
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
    os.environ[key] = value


load_dotenv()
KEY_FILE = str(HOME / "vast_api_key")
HOME = str(HOME)
LLM_KEY_FILE = os.path.join(HOME, "llm_api_key")
STATE_FILE = os.path.join(HOME, "state.json")
API = "https://console.vast.ai/api/v0"
LABEL_PREFIX = "vastanima"
IMAGE = "ghcr.io/ggml-org/llama.cpp:server-cuda"
HF_REPO = "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF"
QUANT = "IQ3_S"   # 합체 모드(Qwen 경량 + Anima)용 Qwen4-35B 무검열 IQ3_S 분할 파일
QUANT_FILES = ("Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf", "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf")
MMPROJ = "mmproj-Qwen4-35B-A3B-F16.gguf"   # 이미지 입력(비전)용 파일 (~0.9GB)
BID_MARKUP = 1.15   # 중단 가능 대여: 최소 입찰가보다 15% 더 얹어서 입찰 (덜 밀리게)
BID_MIN_REL = 0.98
LLM_PORT = 8080
DEFAULT_MAX_LIFE_H = 4.0
DEFAULT_IDLE_H = round(20 / 60, 4)  # 20분
MIN_CREDIT = 1.0
GPU_NAME = "RTX 5090"   # Qwen4-35B + Anima 합체 모드는 RTX 5090 (32GB) 고정
ANIMA_PORT = 8189
ANIMA_QUANT = "IQ3_S"
ANIMA_DISK_GB = 110
ANIMA_CTX = 131072
ANIMA_DL_GB = 37.6
ANIMA_HF_REPO = "circlestone-labs/Anima"
ANIMA_UNET = "split_files/diffusion_models/anima-aesthetic-v1.1.safetensors"
ANIMA_CLIP = "split_files/text_encoders/qwen_3_06b_base.safetensors"
ANIMA_VAE = "split_files/vae/qwen_image_vae.safetensors"
PREFS_FILE = os.path.join(HOME, "prefs.json")


class VastError(Exception):
    pass


import threading
CANCEL = threading.Event()


class Cancelled(Exception):
    pass


def _check_cancel():
    if CANCEL.is_set():
        raise VastError("끄기를 눌러서 켜기를 멈췄어요.")


def _ensure_home():
    os.makedirs(HOME, exist_ok=True)
    try:
        os.chmod(HOME, 0o700)
    except OSError:
        pass


def _write_secret(path, text):
    _ensure_home()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text.strip() + "\n")
    os.chmod(path, 0o600)


def get_vast_key(silent=False):
    k = os.environ.get("VAST_API_KEY", "").strip()
    if k and not k.startswith("여기에"):
        return k
    try:
        with open(KEY_FILE) as f:
            k = f.read().strip()
            if k:
                return k
    except OSError:
        pass
    if silent:
        return ""
    raise VastError("Vast API 키가 없어요. 설정에서 키를 한 번 붙여넣어 주세요.")


def has_vast_key():
    return bool(get_vast_key(silent=True))


def set_vast_key(key):
    key = key.strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,}", key):
        raise VastError("키 형식이 이상해요. 다시 복사해서 붙여넣어 주세요.")
    save_dotenv_value("VAST_API_KEY", key)
    try:
        os.remove(KEY_FILE)
    except OSError:
        pass


def get_llm_key():
    try:
        with open(LLM_KEY_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def new_llm_key():
    k = "vl-" + secrets.token_urlsafe(24)
    _write_secret(LLM_KEY_FILE, k)
    return k


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    _ensure_home()
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


def api(method, path, body=None, timeout=60, retries=4):
    url = ("https://console.vast.ai/api" + path) if path.startswith("/v1/") else API + path
    data = json.dumps(body).encode() if body is not None else None
    for i in range(retries):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + get_vast_key())
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            if e.code == 410 and "/api/v0/" in url and "deprecated" in raw:
                url = url.replace("/api/v0/", "/api/v1/")  # endpoint moved to v1
                continue
            if e.code == 429 and i < retries - 1:
                time.sleep(2 + 2 * i)
                continue
            raise VastError("Vast API %s %s -> %s %s" % (method, path.split("?")[0], e.code, raw[:300]))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if i < retries - 1:
                time.sleep(2 + 2 * i)
                continue
            raise VastError("Vast API 연결 실패: %s" % e)


def credit():
    d = api("GET", "/users/current/")
    return float(d.get("credit", 0) or 0)


def my_instances():
    d = api("GET", "/v1/instances/?owner=me")
    return d.get("instances", d.get("instances_found", [])) or []


def our_instances():
    ids = set(load_state().get("instance_ids", []))
    return [i for i in my_instances()
            if str(i.get("label") or "").startswith(LABEL_PREFIX) or i.get("id") in ids]


# ---- 시작 시간 추정 모델 (2026-12-14 실측 기반: 광고 속도의 약 40~45%만 실제로 나옴, 실행 프로그램 받기 ~3분)
PULL_S = 170          # 실행 프로그램(llama.cpp) 받기 + 서버 시작
LOAD_S = 75           # 다운로드 끝난 뒤 모델 로딩 + 헬스체크
EFF = 0.42            # 광고된 inet_down 대비 실제 다운로드 효율
EFF_CAP_MBPS = 1500   # 허깅페이스 쪽/16연결 한계로 이 이상은 안 나온다고 가정
WAIT_USD_PER_MIN = 0.02   # 기다리는 시간의 가치 (자동 추천 점수용, 약 30원/분)
AUTO_MAX_DPH = 0.95       # 자동 추천 가격 상한 ($/h)


def est_startup_s(o):
    dl_gb = ANIMA_DL_GB
    eff = min(float(o.get("inet_down") or 0) * EFF, EFF_CAP_MBPS)
    bw = float(o.get("disk_bw") or 0)       # MB/s, 쓰기 속도 한계
    if bw:
        eff = min(eff, bw * 8 * 0.7)
    eff = max(eff, 20.0)
    return PULL_S + dl_gb * 8000.0 / eff + LOAD_S + 60


def _enrich(o):
    geo = str(o.get("geolocation") or "")
    cc = geo.split(",")[-1].strip()
    dl_gb = ANIMA_DL_GB
    dl_cost = dl_gb * float(o.get("inet_down_cost") or 0)
    est = est_startup_s(o)
    dph = float(o["dph_total"])
    penalty = 0.10 if o.get("verification") != "verified" else 0.0
    # 자동 추천 점수: (시작 대기 중 요금 + 다운로드 요금 + 1시간 사용료) + 기다림의 가치
    o["_cc"], o["_dl_cost"], o["_est_s"] = cc, dl_cost, est
    o["_total"] = dph
    o["_score"] = dph * (1 + est / 3600.0) + dl_cost + WAIT_USD_PER_MIN * est / 60.0 + penalty
    return o


MIN_DRIVER = 570   # CUDA 12.8 이미지에 필요한 최소 NVIDIA 드라이버 메이저 버전


def _driver_major(o):
    try:
        return int(str(o.get("driver_version") or "0").split(".")[0])
    except ValueError:
        return 0


def list_offers(min_down=300, min_rel=0.95, allow_unverified=False, bid=False):
    """화면 목록용: 기본 필터만 (중국 제외, 디스크 속도 최소). 선택은 사용자가."""
    if bid:
        min_rel = max(min_rel, BID_MIN_REL)
    q = {"limit": 300, "type": ("bid" if bid else "on-demand"), "rentable": {"eq": True}, "rented": {"eq": False},
         "num_gpus": {"eq": 1}, "gpu_name": {"eq": GPU_NAME},
         "reliability2": {"gte": min_rel}, "cpu_ram": {"gte": 60000}, "disk_space": {"gte": 80},
         "inet_down": {"gte": min_down}, "cuda_max_good": {"gte": 12.8},
         "direct_port_count": {"gte": 1}, "order": [["dph_total", "asc"]]}
    q.update({"disk_space": {"gte": ANIMA_DISK_GB}, "direct_port_count": {"gte": 2}})
    offers = api("POST", "/bundles/", q).get("offers", [])
    return _filter_offers(offers, allow_unverified, bid)


def _filter_offers(offers, allow_unverified=False, bid=False):
    bad = bad_machines()
    out = []
    for o in offers:
        geo = str(o.get("geolocation") or "")
        cc = geo.split(",")[-1].strip()
        if cc in ("CN", "HK") or "China" in geo or "Hong Kong" in geo:
            continue  # Hugging Face blocked / unreliable
        if (o.get("disk_bw") or 0) < 1000:
            continue
        if str(o.get("machine_id")) in bad:
            continue  # 최근에 문제가 있었던 서버
        if o.get("verification") != "verified" and not allow_unverified:
            continue  # 미검증/검증탈락 서버 제외: 2026-12-14 일본/스웨덴(deverified)은 실행 프로그램을 못 받거나 OCI 오류, 직접 성공한 서버는 verified
        if _driver_major(o) < MIN_DRIVER:
            continue  # CUDA 12.8 이미지가 요구하는 드라이버보다 낮으면 OCI runtime 오류가 남
        if float(o.get("disk_space") or 0) < ANIMA_DISK_GB:
            continue
        if bid:
            mb = float(o.get("min_bid") or 0)
            if mb <= 0:
                continue
            o["_bid"] = round(mb * BID_MARKUP, 3)
            o["_is_bid"] = True
            o["dph_total"] = float(o["dph_total"]) + (o["_bid"] - mb)   # 실제 내는 값 = 입찰가 + 저장공간 등
        out.append(_enrich(o))
    return out


def auto_pick(offers):
    """자동 추천 순서: 믿을 만하고(안정성 98%+) 빠른(1000Mbps+) 서버 중 점수 낮은 순. 없으면 기준을 낮춤."""
    tiers = ((1000, 0.98), (500, 0.98), (300, 0.95))
    for pool in ([o for o in offers if o.get("verification") == "verified"], offers):  # verified 먼저
        for min_down, min_rel in tiers:
            c = [o for o in pool if (o.get("inet_down") or 0) >= min_down and (o.get("reliability2") or 0) >= min_rel
                 and float(o["dph_total"]) <= AUTO_MAX_DPH]
            if c:
                c.sort(key=lambda o: o["_score"])
                return c
    return sorted(offers, key=lambda o: o["_score"])


def search_offers():
    return auto_pick(list_offers())


def describe_offer(o):
    return "#%s %s %s $%.3f/h (+다운로드 $%.2f) 안정성 %.1f%% 회선 %dMbps 예상 시작 %.0f분" % (
        o["id"], o.get("geolocation"), o.get("verification"), o["dph_total"], o["_dl_cost"],
        o["reliability2"] * 100, o["inet_down"], o["_est_s"] / 60.0)




def onstart_anima_script():
    """합체(Qwen 경량 + Anima) 설치 스크립트. gzip+base64 로 감싸서 보냄."""
    import base64, gzip
    with open(os.path.join(HERE, "onstart_anima.sh"), "rb") as f:
        b64 = base64.b64encode(gzip.compress(f.read(), 9)).decode()
    return ("#!/bin/bash\necho '%s' | base64 -d | gunzip > /root/onstart_anima.sh && "
            "exec bash /root/onstart_anima.sh\n" % b64)


def hf_anima_sizes():
    """(unet, clip, vae) 바이트 크기. 못 읽으면 0."""
    try:
        with urllib.request.urlopen("https://huggingface.co/api/models/%s/tree/main?recursive=1" % ANIMA_HF_REPO, timeout=30) as r:
            tree = {x["path"]: int(x.get("size") or 0) for x in json.load(r) if x.get("type") == "file"}
        return tree.get(ANIMA_UNET, 0), tree.get(ANIMA_CLIP, 0), tree.get(ANIMA_VAE, 0)
    except Exception:
        return 0, 0, 0



def hf_mmproj_size():
    try:
        with urllib.request.urlopen("https://huggingface.co/api/models/%s/tree/main" % HF_REPO, timeout=30) as r:
            tree = {x["path"]: x.get("size", 0) for x in json.load(r)}
        return int(tree[MMPROJ])
    except Exception as e:
        raise VastError("Hugging Face 에서 이미지용 파일(mmproj) 크기를 못 읽었어요: %s" % e)


def hf_sizes():
    f1, f2 = QUANT_FILES
    try:
        with urllib.request.urlopen("https://huggingface.co/api/models/%s/tree/main" % HF_REPO, timeout=30) as r:
            tree = {x["path"]: x.get("size", 0) for x in json.load(r)}
        return tree[f1], tree[f2]
    except Exception as e:
        raise VastError("Hugging Face 파일 목록을 못 읽었어요: %s" % e)


def endpoint_of(inst):
    ip = inst.get("public_ipaddr")
    m = (inst.get("ports") or {}).get("%d/tcp" % LLM_PORT) or []
    if ip and m:
        return "http://%s:%s/v1" % (ip.strip(), m[0].get("HostPort"))
    return None


def anima_endpoint_of(inst):
    ip = inst.get("public_ipaddr")
    m = (inst.get("ports") or {}).get("%d/tcp" % ANIMA_PORT) or []
    if ip and m:
        return "http://%s:%s" % (ip.strip(), m[0].get("HostPort"))
    return None


def _outbid(inst):
    """중단 가능(입찰) 서버가 다른 사람에게 밀려서 멈췄는지"""
    return bool(inst.get("is_bid")) and (inst.get("actual_status") in ("exited", "stopped", "offline")
                                         or inst.get("intended_status") == "stopped")


def instance_info(inst):
    st = inst.get("start_date")
    up_s = max(0, time.time() - float(st)) if st and inst.get("actual_status") in ("running", "loading") else 0
    dph = float(inst.get("dph_total") or 0)
    return {"id": inst.get("id"), "status": inst.get("actual_status"), "intended": inst.get("intended_status"),
            "msg": (inst.get("status_msg") or "")[:200], "gpu": inst.get("gpu_name"), "geo": inst.get("geolocation"),
            "is_bid": bool(inst.get("is_bid")), "outbid": _outbid(inst),
            "dph": dph, "uptime_s": up_s, "accrued": dph * up_s / 3600.0, "endpoint": endpoint_of(inst),
            "anima_endpoint": anima_endpoint_of(inst)}


def status(check_ready=True):
    insts = our_instances()
    st = load_state()
    c = credit()
    res = {"credit": c, "instances": [instance_info(i) for i in insts],
           "all_instances_in_account": len(my_instances()), "has_key": True,
           "credit_at_start": st.get("credit_at_start"), "server_ready": False}
    if st.get("credit_at_start") is not None:
        res["spent_since_start"] = max(0.0, st["credit_at_start"] - c)
    if check_ready:
        for i in res["instances"]:
            if i["endpoint"] and llm_health(i["endpoint"]):
                res["server_ready"] = i["ready"] = True
    for k in ("max_life_h", "idle_h", "quant", "bid"):
        res[k] = st.get(k)
    return res


def fetch_logs(iid, tail=60):
    try:
        r = api("PUT", "/instances/request_logs/%s/" % iid, {"tail": str(tail)}, timeout=30, retries=2)
        url = r.get("result_url")
        if not url:
            return ""
        for _ in range(6):
            time.sleep(2)
            try:
                with urllib.request.urlopen(url, timeout=20) as f:
                    return f.read().decode("utf-8", "replace")
            except urllib.error.HTTPError:
                continue
    except Exception as e:
        return "(로그 조회 실패: %s)" % e
    return ""


def llm_headers():
    return {"Authorization": "Bearer " + get_llm_key(), "Content-Type": "application/json"}


def llm_health(endpoint, timeout=5):
    try:
        base = endpoint[:-3] if endpoint.endswith("/v1") else endpoint
        with urllib.request.urlopen(base + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


_SI = {"ep": None, "t": 0.0, "n": None}


def server_ctx():
    """켜진 서버의 실제 컨텍스트 길이 (llama-server /props). 5분 캐시. 못 읽으면 None."""
    ep = current_endpoint_cached()
    if not ep:
        return None
    if _SI["ep"] == ep and time.time() - _SI["t"] < 20 and _SI["n"]:
        return _SI["n"]
    try:
        rq = urllib.request.Request(ep[:-3] + "/props", headers=llm_headers())
        with urllib.request.urlopen(rq, timeout=5) as r:
            j = json.loads(r.read())
        n = (j.get("default_generation_settings") or {}).get("n_ctx") or j.get("n_ctx")
        _SI.update(ep=ep, t=time.time(), n=int(n) if n else None)
        return _SI["n"]
    except Exception:
        return None


def current_endpoint_cached():
    st = load_state()
    return st.get("endpoint")


def current_endpoint():
    for i in our_instances():
        ep = endpoint_of(i)
        if ep and i.get("actual_status") == "running":
            return ep
    return None


def chat_payload(messages, thinking=False, max_tokens=4096, temperature=0.8, stream=False):
    p = {"messages": messages, "max_tokens": int(max_tokens), "temperature": float(temperature), "stream": stream,
         "chat_template_kwargs": {"enable_thinking": bool(thinking)}}
    if stream:
        p["stream_options"] = {"include_usage": True}
    return p


def ask(prompt, thinking=False, max_tokens=2048, system=None, temperature=0.8):
    ep = current_endpoint()
    if not ep:
        raise VastError("실행 중인 서버가 없어요. 먼저 켜주세요.")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    req = urllib.request.Request(ep + "/chat/completions", method="POST",
                                 data=json.dumps(chat_payload(msgs, thinking, max_tokens, temperature)).encode(),
                                 headers=llm_headers())
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.load(r)
    d["_elapsed"] = time.time() - t0
    return d


def destroy_one(iid):
    for _ in range(3):
        try:
            api("DELETE", "/instances/%s/" % iid, retries=3)
            return True
        except VastError as e:
            if "404" in str(e):
                return True
            time.sleep(3)
    return False


def destroy_all(log=print):
    CANCEL.set()
    insts = our_instances()
    if not insts:
        log("삭제할 서버가 없어요")
    for i in insts:
        log("인스턴스 #%s 삭제 요청" % i.get("id"))
        destroy_one(i.get("id"))
    for _ in range(10):
        left = our_instances()
        if not left:
            break
        time.sleep(3)
        for i in left:
            destroy_one(i.get("id"))
    left = our_instances()
    total_left = len(my_instances())
    st = load_state()
    st["instance_ids"] = []
    st.pop("endpoint", None)
    save_state(st)
    c = credit()
    if left:
        log("경고: 아직 남은 인스턴스 %s" % [i.get("id") for i in left])
    else:
        log("확인 완료: 남은 인스턴스 0개 (계정 전체 %d개). 잔액 $%.2f" % (total_left, c))
    return {"remaining": len(left), "account_total": total_left, "credit": c}


# ---- 진행 단계 / 문제 서버 기록 ---------------------------------------------------
BAD_FILE = os.path.join(HOME, "bad_machines.json")
BAD_TTL_S = 24 * 3600
MM_SIZE_HINT = [0]
PROGRESS_LOCK = threading.Lock()
PROGRESS = {"stage": "idle", "pct": None, "speed_mbs": None, "eta_s": None, "detail": "", "attempt": 0,
            "max_attempts": 3, "t_start": None, "t_end": None, "events": [], "warn": None, "offer": None}
STAGE_KO = {"idle": "대기", "search": "서버 찾는 중", "create": "서버 계약 중", "image": "실행 프로그램(llama.cpp) 받는 중",
            "download": "모델 받는 중", "load": "모델 로딩 중", "ready": "준비됨", "failed": "실패"}
ERR_PAT = ("OCI runtime", "failed to create", "Error response from daemon", "unable to retrieve", "shim",
           "no such file or directory", "driver failed", "nvidia-container", "manifest unknown", "port is already allocated")
STALL_S = 180            # 진행이 이만큼 없으면 문제 서버로 보고 교체
ERR_GRACE_S = 90         # 설치 오류 메시지가 이만큼 계속되고 컨테이너 로그가 없으면 교체
IMAGE_MAX_S = 5 * 60     # 실행 프로그램 받기 최대 (정상은 ~2.5분, 플로리다 실측 2분 27초; 일본 서버는 created 에서 멈춤)
START_MAX_S = 4 * 60     # running 인데 onstart 로그가 이만큼 없으면 교체
LOAD_MAX_S = 12 * 60     # 다운로드 끝난 뒤 로딩 최대 (큰 컨텍스트 실패 시 작은 설정으로 다시 띄우는 시간 포함)
SLOW_PROJECT_S = 25 * 60  # 다운로드 시작 4분 뒤 예상 남은 시간이 이보다 길면 느린 서버로 보고 교체 (마지막 시도 제외)


class HostFail(Exception):
    """이 서버(호스트) 문제: 삭제하고 다음 후보로."""


def pset(**kw):
    with PROGRESS_LOCK:
        PROGRESS.update(kw)


def pevent(msg):
    with PROGRESS_LOCK:
        PROGRESS["events"].append({"t": time.time(), "msg": msg})
        del PROGRESS["events"][:-8]


def progress_snapshot():
    with PROGRESS_LOCK:
        p = dict(PROGRESS)
        p["events"] = list(PROGRESS["events"])[-5:]
    end = p.get("t_end") or time.time()
    p["elapsed_s"] = (end - p["t_start"]) if p.get("t_start") else 0
    p["stage_ko"] = STAGE_KO.get(p["stage"], p["stage"])
    return p


def bad_machines():
    try:
        with open(BAD_FILE) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in d.items() if now - float(v.get("t", 0)) < BAD_TTL_S}


def mark_bad(machine_id, reason):
    if not machine_id:
        return
    d = bad_machines()
    d[str(machine_id)] = {"t": time.time(), "reason": str(reason)[:200]}
    _ensure_home()
    with open(BAD_FILE, "w") as f:
        json.dump(d, f, ensure_ascii=False)


_UNIT = {"Ki": 1 / 1024.0, "Mi": 1.0, "Gi": 1024.0, "K": 1 / 1024.0, "M": 1.0, "G": 1024.0}
_RE_PROG = re.compile(r"\[#(\w+) ([\d.]+)(Ki|Mi|Gi)B/([\d.]+)(Ki|Mi|Gi)B\((\d+)%\)(?: CN:\d+)?(?: DL:([\d.]+)(Ki|Mi|Gi)?B)?")


def parse_log(txt, total_mib):
    """서버 로그 꼬리에서 단계/진행률을 읽음. 반환: dict(stage, pct, speed_mbs, done_mib, alive, failed)"""
    res = {"alive": ("[vastllm]" in txt or "[#" in txt or "Download Progress" in txt), "failed": None,
           "stage": None, "pct": None, "speed_mbs": None, "done_mib": None}
    if "DOWNLOAD FAILED" in txt:
        res["failed"] = "서버 안에서 모델 다운로드가 실패했어요"
    if "llama-server DIED" in txt:
        res["failed"] = "llama-server 가 죽었어요"
    last = {}
    for m in _RE_PROG.finditer(txt):
        gid, d, du, t, tu, pc, sp, su = m.groups()
        done = float(d) * _UNIT[du]
        speed = float(sp) * _UNIT.get(su or "M", 1.0) if sp else 0.0
        last[gid] = (done, speed)
    if last:
        done_mib = sum(v[0] for v in last.values())
        res["done_mib"] = done_mib
        res["speed_mbs"] = sum(v[1] for v in last.values())
        res["pct"] = max(0, min(99, int(done_mib * 100.0 / total_mib))) if total_mib else None
        res["stage"] = "download"
    if "download start" in txt and not last:
        res["stage"] = "download"
    if "download done" in txt:
        res["stage"], res["pct"] = "load", 100
    if "llama-server launched" in txt or "engine launched" in txt:
        res["stage"] = "load"
    if "SERVER READY" in txt:
        res["stage"] = "ready"
    return res


def _run_attempt(o, iid, label, s1, s2, last_attempt, log):
    """인스턴스 iid 가 준비(ready)될 때까지 감시. 호스트 문제면 HostFail."""
    total_mib = (s1 + s2 + MM_SIZE_HINT[0]) / 1048576.0
    t0 = time.time()
    pset(stage="image", pct=None, speed_mbs=None, eta_s=None, warn=None)
    inst, err_since = None, None
    # 1) 컨테이너가 running + 포트가 열릴 때까지
    while True:
        time.sleep(4)
        _check_cancel()
        lst = [i for i in my_instances() if i.get("id") == iid]
        inst = lst[0] if lst else None
        if inst is None:
            raise HostFail("서버가 사라졌어요 (호스트가 삭제했거나 오류)")
        if _outbid(inst):
            raise HostFail("다른 사람에게 밀려서 멈췄어요 (중단 가능 서버)")
        msg = str(inst.get("status_msg") or "")
        bad = any(p in msg for p in ERR_PAT)
        if bad:
            err_since = err_since or time.time()
            short = msg.strip().replace("\n", " ")[:160]
            pset(warn="호스트 경고가 떴어요. 대부분 그대로 진행되니 기다려 주세요. 안 되면 자동으로 다른 서버로 바꿔요.")
            if time.time() - err_since >= ERR_GRACE_S and inst.get("actual_status") != "running":
                raise HostFail("컨테이너 시작 오류가 %d초 넘게 계속돼요: %s" % (ERR_GRACE_S, short))
        else:
            err_since = None
            pset(warn=None)
        s = inst.get("actual_status")
        if s == "running" and endpoint_of(inst):
            break
        if time.time() - t0 > IMAGE_MAX_S:
            raise HostFail("%d분 넘게 실행 프로그램을 못 받았어요 (상태: %s)" % (IMAGE_MAX_S // 60, s))
    ep = endpoint_of(inst)
    t_run = time.time()
    log("컨테이너 실행 중. 엔드포인트 %s — 모델 다운로드/로딩 대기" % ep)
    pset(stage="image", detail="컨테이너 시작 확인 중")
    last_done, last_move, t_dl, t_load = None, time.time(), None, None
    last_fetch = 0
    shown = None
    t_ready = time.time()
    load_max = LOAD_MAX_S
    while time.time() - t_ready < 40 * 60:
        _check_cancel()
        if llm_health(ep, 6):
            pset(stage="ready", pct=100, speed_mbs=None, eta_s=0, warn=None)
            return inst, ep
        if time.time() - last_fetch >= 10:
            last_fetch = time.time()
            if o.get("_is_bid"):
                try:
                    cur = [i for i in my_instances() if i.get("id") == iid]
                    if not cur or _outbid(cur[0]):
                        raise HostFail("다른 사람에게 밀려서 멈췄어요 (중단 가능 서버)")
                except VastError:
                    pass
            txt = fetch_logs(iid, 60)
            lines = [l for l in txt.splitlines() if l.strip()]
            pr = parse_log(txt, total_mib)
            if pr["failed"]:
                raise HostFail(pr["failed"] + (": " + lines[-1][-100:] if lines else ""))
            if lines and lines[-1] != shown:
                shown = lines[-1]
                log("  [서버] " + shown[-170:])
            if not pr["alive"]:
                # 인스턴스는 running 인데 우리 스크립트 로그가 아직 없음
                msg = str(inst.get("status_msg") or "")
                if any(p in msg for p in ERR_PAT):
                    pset(warn="호스트 경고가 떴어요. 대부분 그대로 진행되니 기다려 주세요. 안 되면 자동으로 다른 서버로 바꿔요.")
                if time.time() - t_run > START_MAX_S:
                    raise HostFail("컨테이너가 %d분 넘게 시작되지 않았어요" % (START_MAX_S // 60))
                pset(stage="image", detail="컨테이너 시작 대기")
                continue
            pset(warn=None)
            st = pr["stage"] or "image"
            if st == "download":
                t_dl = t_dl or time.time()
                done = pr["done_mib"]
                if done is not None and (last_done is None or done > last_done + 1):
                    last_done, last_move = done, time.time()
                spd = pr["speed_mbs"] or 0
                eta = ((total_mib - (done or 0)) / spd) if spd > 0.5 and done is not None else None
                pset(stage="download", pct=pr["pct"], speed_mbs=spd, eta_s=eta, detail="")
                if time.time() - last_move > STALL_S:
                    raise HostFail("모델 다운로드가 %d분 넘게 멈췄어요" % (STALL_S // 60))
                if (not last_attempt and time.time() - t_dl > 240 and eta is not None and eta > SLOW_PROJECT_S):
                    raise HostFail("다운로드가 너무 느려요 (남은 예상 %d분, %.0fMB/s)" % (eta // 60, spd))
            elif st == "load":
                t_load = t_load or time.time()
                pset(stage="load", pct=100, speed_mbs=None, eta_s=None)
                if time.time() - t_load > load_max:
                    raise HostFail("모델 로딩이 %d분 넘게 걸려요" % (load_max // 60))
            elif st == "ready":
                pset(stage="load", pct=100)
            else:
                pset(stage="image")
        time.sleep(2)
    raise HostFail("40분 안에 서버가 준비되지 않았어요")


def up(log=print, max_life_h=DEFAULT_MAX_LIFE_H, idle_h=DEFAULT_IDLE_H,
       ctx=491520, extra="", offer_id=None, ready_timeout_s=40 * 60, max_attempts=3, bid=False):
    """Qwen4-35B 무검열(IQ3_S) + Anima-Aesthetic v1.1 합체 서버(RTX 5090)를 빌리고 준비될 때까지 기다림."""
    CANCEL.clear()
    t_start = time.time()
    with PROGRESS_LOCK:
        PROGRESS.update({"stage": "search", "pct": None, "speed_mbs": None, "eta_s": None, "detail": "", "attempt": 0,
                         "max_attempts": max_attempts, "t_start": t_start, "t_end": None, "events": [], "warn": None,
                         "offer": None})
    try:
        return _up(log, max_life_h, idle_h, ctx, extra, offer_id, max_attempts, t_start, bid)
    except BaseException as e:
        pset(stage="failed", t_end=time.time(), warn=str(e)[:200])
        raise
    finally:
        with PROGRESS_LOCK:
            if PROGRESS["t_end"] is None:
                PROGRESS["t_end"] = time.time()


def _up(log, max_life_h, idle_h, ctx, extra, offer_id, max_attempts, t_start, bid=False):
    quant = ANIMA_QUANT
    if our_instances():
        raise VastError("이미 서버가 있어요. 먼저 끄거나 상태를 확인하세요.")
    c0 = credit()
    log("크레딧 잔액 $%.2f" % c0)
    if c0 < MIN_CREDIT:
        raise VastError("크레딧이 $%.2f 뿐이에요 (최소 $%.1f 필요). 충전해 주세요." % (c0, MIN_CREDIT))
    s1, s2 = hf_sizes()
    s3 = hf_mmproj_size()
    au, ac, av = hf_anima_sizes()
    MM_SIZE_HINT[0] = s3 + au + ac + av
    log("Qwen4-35B 무검열 AD-%s (%.1f GB) + Anima Aesthetic v1.1 (%.1f GB)" % (quant, (s1 + s2) / 1e9, (au + ac + av) / 1e9))
    if bid:
        log("중단 가능 저렴 모드: 입찰가로 빌려요 (다른 사람이 더 높게 부르면 멈출 수 있어요)")
    all_offers = list_offers(bid=bid)
    auto = auto_pick(all_offers)
    if offer_id:
        first = [o for o in all_offers if o["id"] == int(offer_id)]
        if not first:
            raise VastError("고른 서버가 방금 다른 사람에게 빌려졌거나 사라졌어요. 목록을 새로고침해서 다시 골라 주세요.")
        offers = first   # 사용자가 직접 고른 서버만 시도 (자동 추천/싼 서버로 몰래 넘어가지 않음)
        max_attempts = 1
    else:
        offers = auto
    if not offers:
        raise VastError("조건에 맞는 GPU 서버가 지금 없어요. 잠시 뒤 다시 시도해 주세요.")
    log("후보 %d개. 상위:" % len(offers))
    for o in offers[:3]:
        log("  " + describe_offer(o))
    llm_key = new_llm_key()
    iid, tried_machines, attempts, rent_fail = None, set(), 0, 0
    try:
        for o in offers:
            if attempts >= max_attempts or rent_fail >= 8:
                break
            _check_cancel()
            if o.get("machine_id") in tried_machines:
                continue
            label = "%s-%d" % (LABEL_PREFIX, int(time.time()))
            actx = ctx if ctx and ctx != 491520 else ANIMA_CTX
            env = ("-e LLM_API_KEY=%s -e MAX_LIFE_H=%s -e IDLE_H=%s -e HF_REPO=%s -e F1=%s -e F2=%s "
                   "-e F1_SIZE=%d -e F2_SIZE=%d -e F3=%s -e F3_SIZE=%d -e CTX=%d -e LLAMA_EXTRA=%s "
                   "-e ANIMA_HF_REPO=%s -e ANIMA_UNET=%s -e ANIMA_CLIP=%s -e ANIMA_VAE=%s "
                   "-e ANIMA_UNET_SIZE=%d -e ANIMA_CLIP_SIZE=%d -e ANIMA_VAE_SIZE=%d "
                   "-p %d:%d -p %d:%d") % (
                llm_key, max_life_h, idle_h, HF_REPO, QUANT_FILES[0], QUANT_FILES[1], s1, s2, MMPROJ, s3, actx,
                ("'" + extra + "'") if extra else "''",
                ANIMA_HF_REPO, ANIMA_UNET, ANIMA_CLIP, ANIMA_VAE, au, ac, av,
                LLM_PORT, LLM_PORT, ANIMA_PORT, ANIMA_PORT)
            body = {"image": IMAGE, "disk": ANIMA_DISK_GB, "label": label, "runtype": "ssh", "env": env,
                    "onstart": onstart_anima_script(), "cancel_unavail": True}
            if o.get("_is_bid"):
                body["price"] = o["_bid"]   # 입찰가 ($/h, GPU 몫)
            pset(stage="create", detail="%s $%.3f/h" % (o.get("geolocation"), o["dph_total"]))
            log("[%d] 서버 #%s 임대 요청 ($%.3f/h, %s, 예상 시작 %.0f분)" % (attempts + 1, o["id"], o["dph_total"],
                                                                  o.get("geolocation"), o["_est_s"] / 60.0))
            try:
                r = api("PUT", "/asks/%s/" % o["id"], body)
            except VastError as e:
                log("  임대 실패: %s" % str(e)[:200])
                rent_fail += 1
                continue
            if not r.get("success"):
                log("  임대 실패: %s" % str(r)[:200])
                rent_fail += 1
                continue
            attempts += 1
            tried_machines.add(o.get("machine_id"))
            iid = r["new_contract"]
            pset(attempt=attempts, offer={"id": o["id"], "geo": o.get("geolocation"), "dph": o["dph_total"],
                                          "est_s": o["_est_s"]})
            save_state({"instance_ids": [iid], "label": label, "created": time.time(), "credit_at_start": c0,
                        "offer": {k: o.get(k) for k in ("id", "geolocation", "dph_total", "verification", "machine_id")},
                        "max_life_h": max_life_h, "idle_h": idle_h, "quant": quant, "bid": bool(o.get("_is_bid"))})
            log("  인스턴스 #%s 생성됨 — 켜지는 중 (실행 프로그램 받는 중일 수 있어요)" % iid)
            try:
                inst, ep = _run_attempt(o, iid, label, s1, s2, attempts >= max_attempts, log)
            except HostFail as hf:
                _check_cancel()
                mark_bad(o.get("machine_id"), hf)
                log("  ⚠ 이 서버는 문제가 있어요: %s" % hf)
                pevent("서버 #%s (%s) 문제: %s" % (o["id"], o.get("geolocation"), hf))
                destroy_one(iid)
                iid = None
                if attempts < max_attempts:
                    pevent("삭제하고 다음 후보로 다시 시도해요 (%d/%d)" % (attempts, max_attempts - 1))
                    pset(stage="search", pct=None, warn=None)
                continue
            elapsed = time.time() - t_start
            info = instance_info(inst)
            st = load_state()
            st.update({"endpoint": ep, "anima_endpoint": info.get("anima_endpoint"), "ready_at": time.time(), "setup_seconds": elapsed})
            save_state(st)
            log("준비 완료! 엔드포인트 %s  요금 $%.3f/h  설치 %.1f분" % (ep, info["dph"], elapsed / 60))
            return {"endpoint": ep, "dph": info["dph"], "setup_seconds": elapsed, "instance_id": iid,
                    "offer": describe_offer(o)}
        raise VastError("서버를 켜지 못했어요 (%d번 시도 모두 실패). 만든 건 모두 삭제했어요." % attempts)
    except BaseException as e:
        log("오류: %s — 만든 서버를 삭제합니다" % str(e)[:400])
        try:
            destroy_all(log)
        except Exception as e2:
            log("삭제 중 오류: %s" % e2)
        raise
