#!/bin/bash
# 합체 모드: Qwen4-35B-A3B 경량(IQ3_S) + Anima-Aesthetic v1.1 (non-Turbo, ComfyUI --lowvram)
# 0.0.0.0:8080 = Qwen OpenAI API, 0.0.0.0:8189 = Anima 이미지 생성 API (둘 다 LLM_API_KEY 보호)
env | grep _ >> /etc/environment 2>/dev/null
LOG=/root/vastllm.log
stage() { echo "$1" > /root/anima_stage; }
stage init
exec > >(tee -a "$LOG") 2>&1
export LD_LIBRARY_PATH=/app:${LD_LIBRARY_PATH:-}
export DEBIAN_FRONTEND=noninteractive PIP_BREAK_SYSTEM_PACKAGES=1 PIP_ROOT_USER_ACTION=ignore
T0=$(date +%s)
ts() { echo "t+$(( $(date +%s) - T0 ))s"; }
echo "[vastllm] onstart-anima $(date -u +%FT%TZ)  CONTAINER_ID set: ${CONTAINER_ID:+yes}  CONTAINER_API_KEY set: ${CONTAINER_API_KEY:+yes}"

selfdestroy() {
  echo "[vastllm] SELF-DESTROY: $1"
  curl -s -X DELETE -H "Authorization: Bearer $CONTAINER_API_KEY" "https://console.vast.ai/api/v0/instances/$CONTAINER_ID/"; echo
}

# 1) max lifetime timer
LIFE_S=$(awk "BEGIN{print int(${MAX_LIFE_H:-4}*3600)}")
( sleep "$LIFE_S"; selfdestroy "max lifetime ${MAX_LIFE_H}h reached" ) &

# 2) tools install
echo "[vastllm] $(ts) tools install"
(apt-get update -qq && apt-get install -y -qq aria2 git python3 python3-venv python3-pip curl ca-certificates) > /root/apt.log 2>&1 || echo "[vastllm] apt warning"

# 3) Anima shim (0.0.0.0:8189 -> ComfyUI 127.0.0.1:8188)
cat > /root/anima_shim.py <<'SHIM_PY'
import hmac, http.client, http.server, json, os, random, sys, threading, time, urllib.parse

KEY = os.environ.get("LLM_API_KEY", "")
COMFY = ("127.0.0.1", 8188)
UNET_NAME = os.environ.get("ANIMA_UNET_NAME", "anima-aesthetic-v1.1.safetensors")
CLIP_NAME = os.environ.get("ANIMA_CLIP_NAME", "qwen_3_06b_base.safetensors")
VAE_NAME = os.environ.get("ANIMA_VAE_NAME", "qwen_image_vae.safetensors")
LOCK = threading.Lock()
GEN_LOCK = threading.Lock()
STATS = {"total": 0, "active": 0}

def comfy_req(method, path, body=None, timeout=30):
    c = http.client.HTTPConnection(COMFY[0], COMFY[1], timeout=timeout)
    try:
        hdrs = {}
        if body is not None:
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
        c.request(method, path, body=body, headers=hdrs)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()

def comfy_ready():
    try:
        st, _ = comfy_req("GET", "/system_stats", timeout=3)
        return st == 200
    except Exception:
        return False

_POS_BOX = {"left": (0.0, 0.0, 0.55, 1.0), "right": (0.45, 0.0, 0.55, 1.0), "center": (0.2, 0.0, 0.6, 1.0),
            "top": (0.0, 0.0, 1.0, 0.55), "bottom": (0.0, 0.45, 1.0, 0.55)}

def _f01(v):
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return None

def _strips(k, vertical=False):
    """k regions along one axis with slight overlap (2 -> 0.55 wide, offset 0.45)."""
    if k <= 1:
        return [(0.0, 0.0, 1.0, 1.0)]
    size = 0.55 if k == 2 else min(1.0, 1.0 / k + 0.1)
    out = []
    for j in range(k):
        s = j * (1.0 - size) / (k - 1)
        out.append((0.0, s, 1.0, size) if vertical else (s, 0.0, size, 1.0))
    return out

def _center_of(c):
    ctr = c.get("center")
    if not isinstance(ctr, dict):
        cs = c.get("centers")
        ctr = cs[0] if isinstance(cs, list) and cs and isinstance(cs[0], dict) else None
    if not isinstance(ctr, dict):
        return None
    x, y = _f01(ctr.get("x")), _f01(ctr.get("y"))
    if x is None and y is None:
        return None
    return (0.5 if x is None else x, 0.5 if y is None else y)

def _char_list(p):
    raw = p.get("characters")
    if not isinstance(raw, list):
        return []
    out = []
    for c in raw:
        if isinstance(c, str) and c.strip():
            out.append({"prompt": c.strip()})
        elif isinstance(c, dict) and str(c.get("prompt") or "").strip():
            out.append(c)
    return out

def _char_regions(chars):
    """Per-character (x, y, w, h): explicit box > position > center coordinates > order (left->right)."""
    n = len(chars)
    boxes, rest = [None] * n, []
    for i, c in enumerate(chars):
        w, h = _f01(c.get("width")), _f01(c.get("height"))
        if w and h:
            boxes[i] = (_f01(c.get("x")) or 0.0, _f01(c.get("y")) or 0.0, w, h)
            continue
        pb = _POS_BOX.get(str(c.get("position") or "").strip().lower())
        if pb:
            boxes[i] = pb
            continue
        rest.append(i)
    if not rest:
        return boxes
    ctrs = {i: _center_of(chars[i]) for i in rest}
    known = [v for v in ctrs.values() if v is not None]
    sx = (max(v[0] for v in known) - min(v[0] for v in known)) if known else 0.0
    sy = (max(v[1] for v in known) - min(v[1] for v in known)) if known else 0.0
    distinct = len(known) == len(rest) and (sx >= 0.08 or sy >= 0.08)
    if not distinct:
        strips = _strips(n)
        for i in rest:
            boxes[i] = strips[i]
    elif sy > sx + 0.02:
        order = sorted(rest, key=lambda i: ctrs[i][1])
        strips = _strips(len(order), vertical=True)
        for k, i in enumerate(order):
            boxes[i] = strips[k]
    else:
        for i in rest:
            x = ctrs[i][0]
            boxes[i] = (0.0, 0.0, 0.55, 1.0) if x < 0.4 else ((0.45, 0.0, 0.55, 1.0) if x > 0.6 else (max(0.0, min(0.4, x - 0.3)), 0.0, 0.6, 1.0))
    return boxes

def build_workflow(p, regional=True):
    pos = str(p.get("prompt") or "")
    neg = str(p.get("negative_prompt") or "")
    W = (max(512, min(1536, int(p.get("width") or 832))) // 16) * 16
    H = (max(512, min(1536, int(p.get("height") or 1216))) // 16) * 16
    steps = max(4, min(50, int(p.get("steps") or 30)))
    cfg = float(p.get("cfg") if p.get("cfg") is not None else 4.0)
    seed = int(p.get("seed") if p.get("seed") is not None else random.randint(0, 2**32 - 1))
    sampler = str(p.get("sampler_name") or "er_sde")
    scheduler = str(p.get("scheduler") or "simple")
    wf = {
        "44": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET_NAME, "weight_dtype": "default"}},
        "45": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP_NAME, "type": "stable_diffusion", "device": "default"}},
        "15": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_NAME}},
        "28": {"class_type": "EmptyLatentImage", "inputs": {"width": W, "height": H, "batch_size": 1}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": pos, "clip": ["45", 0]}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["45", 0]}},
        "19": {"class_type": "KSampler", "inputs": {"model": ["44", 0], "positive": ["11", 0], "negative": ["12", 0], "latent_image": ["28", 0], "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": sampler, "scheduler": scheduler, "denoise": 1.0}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["19", 0], "vae": ["15", 0]}},
        "46": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "Anima"}},
    }
    chars = _char_list(p)
    if chars and regional:
        regions = _char_regions(chars)
        combined = ["11", 0]
        for i, c in enumerate(chars):
            x, y, w, h = regions[i]
            try:
                stg = float(c.get("strength")) if c.get("strength") not in (None, "") else REGIONAL_STRENGTH
            except (TypeError, ValueError):
                stg = REGIONAL_STRENGTH
            stg = max(0.0, min(10.0, stg))
            wf["c%d" % i] = {"class_type": "CLIPTextEncode", "inputs": {"text": str(c.get("prompt") or ""), "clip": ["45", 0]}}
            # Mask-based regional conditioning: Anima latents are 5D (Wan2.1 format, B,C,T,H,W), so
            # ConditioningSetAreaPercentage crashes in KSampler (IndexError). Masks work on Anima.
            rx, ry, rw, rh, fl, ft, fr, fb = _mask_px((x, y, w, h), W, H)
            wf["bg%d" % i] = {"class_type": "SolidMask", "inputs": {"value": 0.0, "width": W, "height": H}}
            wf["r%d" % i] = {"class_type": "SolidMask", "inputs": {"value": 1.0, "width": rw, "height": rh}}
            wf["f%d" % i] = {"class_type": "FeatherMask", "inputs": {"mask": ["r%d" % i, 0], "left": fl, "top": ft, "right": fr, "bottom": fb}}
            wf["k%d" % i] = {"class_type": "MaskComposite", "inputs": {"destination": ["bg%d" % i, 0], "source": ["f%d" % i, 0], "x": rx, "y": ry, "operation": "add"}}
            wf["s%d" % i] = {"class_type": "ConditioningSetMask", "inputs": {"conditioning": ["c%d" % i, 0], "mask": ["k%d" % i, 0], "strength": stg, "set_cond_area": "default"}}
            wf["m%d" % i] = {"class_type": "ConditioningCombine", "inputs": {"conditioning_1": combined, "conditioning_2": ["s%d" % i, 0]}}
            combined = ["m%d" % i, 0]
        wf["19"]["inputs"]["positive"] = combined
    return wf

REGIONAL_STRENGTH = 0.85
REGIONAL_FEATHER = 0.10  # feather width as a fraction of the canvas, only on inner (non-border) edges

def _mask_px(box, W, H):
    """Region (x, y, w, h) in 0..1 -> pixel rect (x, y, w, h) + feather (left, top, right, bottom)."""
    x, y, w, h = box
    x0 = max(0, min(W - 1, int(round(x * W))))
    y0 = max(0, min(H - 1, int(round(y * H))))
    x1 = max(x0 + 1, min(W, int(round((x + w) * W))))
    y1 = max(y0 + 1, min(H, int(round((y + h) * H))))
    rw, rh = x1 - x0, y1 - y0
    fl = ft = fr = fb = 0
    if x0 > 0:
        fl = min(rw // 2, max(1, int(round(REGIONAL_FEATHER * W))))
    if x1 < W:
        fr = min(rw // 2, max(1, int(round(REGIONAL_FEATHER * W))))
    if y0 > 0:
        ft = min(rh // 2, max(1, int(round(REGIONAL_FEATHER * H))))
    if y1 < H:
        fb = min(rh // 2, max(1, int(round(REGIONAL_FEATHER * H))))
    return x0, y0, rw, rh, fl, ft, fr, fb

def _spatial_sentence(c, box):
    x, y, w, h = box
    cx, cy = x + w / 2.0, y + h / 2.0
    if h < w - 0.05:
        where = "top" if cy < 0.45 else ("bottom" if cy > 0.55 else "middle")
    else:
        where = "left" if cx < 0.45 else ("right" if cx > 0.55 else "center")
    txt = str(c.get("prompt") or "").strip().rstrip(",. ")
    return "On the %s: %s." % (where, txt) if txt else ""

def fallback_request(p):
    """Plain single-prompt request: base prompt + one spatial sentence per character."""
    q = dict(p)
    chars = _char_list(p)
    base = str(p.get("prompt") or "").strip()
    if chars:
        regions = _char_regions(chars)
        sents = [s for s in (_spatial_sentence(c, regions[i]) for i, c in enumerate(chars)) if s]
        if sents and not all(s.split(": ", 1)[-1].rstrip(".") in base for s in sents):
            base = (base.rstrip(", ") + (", " if base and not base.endswith(".") else " ") + " ".join(sents)).strip()
    q["prompt"] = base
    q.pop("characters", None)
    return q

def _log(msg):
    try:
        sys.stderr.write("[anima_shim] %s\n" % msg)
        sys.stderr.flush()
    except Exception:
        pass

def _short(s, n=160):
    s = " ".join(str(s or "").split())
    return s[:n]

def _history_error(item):
    status = item.get("status") or {}
    for m in status.get("messages") or []:
        if isinstance(m, (list, tuple)) and len(m) >= 2 and m[0] == "execution_error" and isinstance(m[1], dict):
            d = m[1]
            return "node %s (%s): %s: %s" % (d.get("node_id"), d.get("node_type"), d.get("exception_type") or "error", _short(d.get("exception_message"), 300))
    return "comfy execution error (no details)"

def _prompt_error(st, data):
    txt = data[:2000].decode("utf-8", "replace")
    try:
        j = json.loads(txt)
        parts = []
        err = j.get("error")
        if isinstance(err, dict):
            parts.append("%s: %s" % (err.get("type", ""), err.get("message", "")))
        elif err:
            parts.append(str(err))
        for nid, ne in (j.get("node_errors") or {}).items():
            for e in (ne.get("errors") or [])[:2]:
                parts.append("node %s (%s): %s %s" % (nid, ne.get("class_type"), e.get("message", ""), _short(e.get("details"), 120)))
        if parts:
            return "comfy prompt rejected (%d): %s" % (st, _short("; ".join(parts), 400))
    except Exception:
        pass
    return "comfy prompt failed (%d): %s" % (st, _short(txt, 200))

def run_comfy(wf, timeout=180):
    """Submit workflow, wait. Returns (png, None) or (None, (http_code, error_text))."""
    st, data = comfy_req("POST", "/prompt", {"prompt": wf}, timeout=30)
    if st != 200:
        return None, (502, _prompt_error(st, data))
    pid = json.loads(data.decode("utf-8")).get("prompt_id")
    if not pid:
        return None, (502, "no prompt_id from comfy")
    t0, img_info = time.time(), None
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        hst, hdata = comfy_req("GET", "/history/" + pid, timeout=15)
        if hst != 200:
            continue
        item = json.loads(hdata.decode("utf-8")).get(pid)
        if not item:
            continue
        status = item.get("status") or {}
        if status.get("status_str") == "error" or any(isinstance(m, (list, tuple)) and m and m[0] == "execution_error" for m in status.get("messages") or []):
            return None, (500, _history_error(item))
        for node_out in (item.get("outputs") or {}).values():
            imgs = node_out.get("images") or []
            if imgs:
                img_info = imgs[0]
                break
        if img_info:
            break
    if not img_info:
        return None, (504, "comfy generation timeout")
    q = urllib.parse.urlencode({"filename": img_info["filename"], "subfolder": img_info.get("subfolder", ""), "type": img_info.get("type", "output")})
    vst, png = comfy_req("GET", "/view?" + q, timeout=30)
    if vst != 200 or not png:
        return None, (502, "failed to fetch generated image")
    return png, None

def _hdr_safe(s):
    return "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in _short(s, 180)) or "unknown"

def _rd(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""

def _sz(path):
    try:
        return os.path.getsize(path)
    except Exception:
        return 0

def _gb(n):
    return "%.1f" % (n / 1e9)

def _last_line(path):
    txt = _rd(path).replace(chr(13), chr(10))
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    return lines[-1][:120] if lines else ""

def anima_progress():
    """설치 진행 상황을 한국어 message 로 요약 (/root/anima_stage 마커 + 파일 크기 + 설치 로그)."""
    try:
        err = _rd("/root/anima_error").strip()
        if err:
            return {"stage": "error", "detail": err, "message": err}
        st = _rd("/root/anima_stage").strip() or "init"
        stage_file_age = 0
        try:
            stage_file_age = time.time() - os.path.getmtime("/root/anima_stage")
        except Exception:
            pass
        if st in ("init", "qwen_dl"):
            msg = "Qwen 모델 다운로드 중 (끝난 뒤 Anima / ComfyUI 설치 시작)"
        elif st == "anima_dl":
            files = [
                (os.environ.get("ANIMA_UNET", "split_files/diffusion_models/anima-aesthetic-v1.1.safetensors"), os.environ.get("ANIMA_UNET_SIZE", "0")),
                (os.environ.get("ANIMA_CLIP", "split_files/text_encoders/qwen_3_06b_base.safetensors"), os.environ.get("ANIMA_CLIP_SIZE", "0")),
                (os.environ.get("ANIMA_VAE", "split_files/vae/qwen_image_vae.safetensors"), os.environ.get("ANIMA_VAE_SIZE", "0")),
            ]
            have = want = 0
            done = 0
            for rel, w in files:
                pth = "/models/anima/" + os.path.basename(rel)
                h = _sz(pth) + _sz(pth + ".aria2") * 0  # aria2 는 실제 파일에 바로 씀
                try:
                    w = int(w or 0)
                except Exception:
                    w = 0
                have += min(h, w) if w else h
                want += w
                if w and h >= w:
                    done += 1
            if want:
                msg = "Anima 모델 다운로드 중 (%d/3 완료, %s/%sGB, %d%%)" % (done, _gb(have), _gb(want), min(100, int(have * 100 / want)))
            else:
                msg = "Anima 모델 다운로드 중 (%d/3 완료, %sGB 받음)" % (done, _gb(have))
            rc = _rd("/root/comfy_setup.rc").strip()
            if rc == "0":
                msg += " · ComfyUI 설치 완료"
            elif rc:
                msg += " · ComfyUI 설치 실패"
            elif os.path.exists("/root/comfy_install.log"):
                msg += " · ComfyUI/PyTorch 설치 진행 중"
        elif st == "comfy_install":
            rc = _rd("/root/comfy_setup.rc").strip()
            if rc and rc != "0":
                msg = "ComfyUI 설치 실패 (로그 확인 중)"
            else:
                msg = "PyTorch / ComfyUI 패키지 설치 중 (%d초 경과)" % int(stage_file_age)
                ll = _last_line("/root/comfy_install.log")
                if ll and not ll.startswith("Cloning"):
                    msg += " — " + ll
        elif st == "comfy_start":
            msg = "ComfyUI 서버 시작 중"
            ll = _last_line("/root/comfy.log")
            if ll:
                msg += " — " + ll
        elif st == "ready":
            msg = "ComfyUI 시작됨, Anima 응답 대기 중"
        else:
            msg = "Anima(ComfyUI) 설치/부팅 중"
        return {"stage": st, "detail": msg, "message": msg}
    except Exception as e:
        m = "Anima(ComfyUI) 설치/부팅 중 (%s)" % type(e).__name__
        return {"stage": "unknown", "detail": m, "message": m}

class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *a): pass
    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def _auth_ok(self):
        a = self.headers.get("Authorization") or ""
        return bool(KEY and a[:7].lower() == "bearer " and hmac.compare_digest(a[7:].strip().encode(), KEY.encode()))
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health":
            ok = comfy_ready()
            if ok:
                return self._json(200, {"status": "ok", "model": UNET_NAME, "stage": "ready", "message": "Anima 준비 완료"})
            prog = anima_progress()
            prog.update({"status": "loading", "model": UNET_NAME})
            return self._json(503, prog)
        if p == "/metrics":
            with LOCK: tot, act = STATS["total"], STATS["active"]
            b = ("anima_requests_total %d\nanima_requests_active %d\n" % (tot, act)).encode()
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.send_header("Content-Length", str(len(b))); self.end_headers()
            return self.wfile.write(b)
        return self._json(404, {"error": "not found"})
    def do_POST(self):
        if self.path.split("?")[0] != "/generate": return self._json(404, {"error": "not found"})
        if not self._auth_ok(): return self._json(401, {"error": "unauthorized"})
        if not comfy_ready(): return self._json(503, {"error": "ComfyUI is still starting up"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads((self.rfile.read(n) if n else b"{}").decode("utf-8"))
        except Exception as e:
            return self._json(400, {"error": "bad json: %s" % e})
        with LOCK: STATS["total"] += 1; STATS["active"] += 1
        try:
            with GEN_LOCK:
                regional = bool(_char_list(req))
                extra = {}
                png, err = run_comfy(build_workflow(req, regional=regional))
                if err and regional:
                    _log("regional failed: %s" % err[1])
                    extra["X-Anima-Regional-Fallback"] = _hdr_safe(err[1])
                    png, err2 = run_comfy(build_workflow(fallback_request(req), regional=False))
                    if err2:
                        _log("fallback failed: %s" % err2[1])
                        err = (err2[0], "%s (regional failed: %s)" % (err2[1], err[1]))
                    else:
                        err = None
                        _log("fallback plain prompt succeeded")
                elif regional:
                    extra["X-Anima-Regional-Applied"] = "1"
                elif err:
                    _log("generation failed: %s" % err[1])
                if err:
                    return self._json(err[0], {"error": _short(err[1], 500)})
                self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Content-Length", str(len(png)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(png)
        except Exception as e:
            self._json(500, {"error": str(e)[:300]})
        finally:
            with LOCK: STATS["active"] = max(0, STATS["active"] - 1)

if __name__ == "__main__":
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", 8189), H)
    srv.daemon_threads = True
    srv.serve_forever()
SHIM_PY

nohup python3 /root/anima_shim.py > /root/anima_shim.log 2>&1 &
SHIM_PID=$!

# 4) Background ComfyUI install (runs while models download)
setup_comfy() {
  rm -f /root/comfy_setup.rc
  echo "[vastllm] $(ts) comfyui install start"
  if [ ! -d /opt/ComfyUI ]; then
    git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /opt/ComfyUI >> /root/comfy_install.log 2>&1 || return 1
  fi
  if [ ! -d /opt/comfy-venv ]; then
    python3 -m venv /opt/comfy-venv >> /root/comfy_install.log 2>&1 || return 1
  fi
  /opt/comfy-venv/bin/pip install --no-cache-dir -q --upgrade pip >> /root/comfy_install.log 2>&1 || true
  /opt/comfy-venv/bin/pip install --no-cache-dir -q torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128 >> /root/comfy_install.log 2>&1 \
    || /opt/comfy-venv/bin/pip install --no-cache-dir -q torch torchvision torchaudio >> /root/comfy_install.log 2>&1 || return 1
  /opt/comfy-venv/bin/pip install --no-cache-dir -q -r /opt/ComfyUI/requirements.txt >> /root/comfy_install.log 2>&1 || return 1
  echo "[vastllm] $(ts) comfyui install done"
  return 0
}
setup_comfy_wrap() { setup_comfy; echo $? > /root/comfy_setup.rc; }
# setup_comfy starts after model downloads finish so HuggingFace gets 100% bandwidth

# 5) Model downloads (Qwen IQ3_S + mmproj + Anima 3 files)
mkdir -p /models /models/anima
BASE="https://huggingface.co/${HF_REPO}/resolve/main"
ANIMA_BASE="https://huggingface.co/${ANIMA_HF_REPO:-circlestone-labs/Anima}/resolve/main"

dl_url() {
  local url="$1" out="$2" want="$3" n=0
  mkdir -p "$(dirname "$out")"
  while [ "$n" -lt 4 ]; do
    if command -v aria2c >/dev/null 2>&1; then
      aria2c -x 16 -s 16 -k 8M --min-split-size=8M --disk-cache=64M --file-allocation=none -c --max-tries=8 --retry-wait=2 \
        --connect-timeout=10 --timeout=20 --lowest-speed-limit=64K --summary-interval=20 --console-log-level=warn \
        -d "$(dirname "$out")" -o "$(basename "$out")" "$url"
    else
      curl -sL -C - --retry 5 -o "$out" "$url"
    fi
    have=$(stat -c %s "$out" 2>/dev/null || echo 0)
    if [ -z "$want" ] || [ "$want" = "0" ] || [ "$have" = "$want" ]; then
      echo "[vastllm] downloaded $(basename "$out") ($have bytes)"
      return 0
    fi
    echo "[vastllm] size mismatch $(basename "$out") have=$have want=$want (try $n)"
    n=$((n+1)); sleep 3
  done
  return 1
}

echo "[vastllm] $(ts) download start (phase 1: Qwen)"
stage qwen_dl
dl_url "$BASE/$F1" "/models/$F1" "$F1_SIZE" & P1=$!
dl_url "$BASE/$F2" "/models/$F2" "$F2_SIZE" & P2=$!
R3=0
if [ -n "${F3:-}" ]; then dl_url "$BASE/$F3" "/models/$F3" "$F3_SIZE" & P3=$!; fi
wait $P1; R1=$?
wait $P2; R2=$?
if [ -n "${P3:-}" ]; then wait $P3; R3=$?; fi
if [ $R1 -ne 0 ] || [ $R2 -ne 0 ] || [ $R3 -ne 0 ]; then
  echo "[vastllm] DOWNLOAD FAILED (qwen=$R1,$R2,$R3)"
  exit 1
fi
echo "[vastllm] $(ts) Qwen download done; starting phase 2: Anima + ComfyUI setup"
stage anima_dl
setup_comfy_wrap &
COMFY_SETUP_PID=$!
ANIMA_MODEL_URL="${ANIMA_MODEL_URL:-$ANIMA_BASE/$ANIMA_UNET}"
ANIMA_UNET_FILE="$(basename "${ANIMA_MODEL_URL%%\?*}")"
export ANIMA_UNET_NAME="$ANIMA_UNET_FILE"
dl_url "$ANIMA_MODEL_URL" "/models/anima/$ANIMA_UNET_FILE" "${ANIMA_UNET_SIZE:-0}" & PA1=$!
dl_url "$ANIMA_BASE/$ANIMA_CLIP" "/models/anima/$(basename "$ANIMA_CLIP")" "${ANIMA_CLIP_SIZE:-0}" & PA2=$!
dl_url "$ANIMA_BASE/$ANIMA_VAE" "/models/anima/$(basename "$ANIMA_VAE")" "${ANIMA_VAE_SIZE:-0}" & PA3=$!
wait $PA1; RA1=$?
wait $PA2; RA2=$?
wait $PA3; RA3=$?
if [ $RA1 -ne 0 ] || [ $RA2 -ne 0 ] || [ $RA3 -ne 0 ]; then
  echo "Anima 모델 다운로드 실패" > /root/anima_error
  echo "[vastllm] DOWNLOAD FAILED (anima=$RA1,$RA2,$RA3)"
  exit 1
fi
echo "[vastllm] $(ts) download done (container start -> done)"
stage comfy_install

# 6) Start llama-server leaving >= 9.5GB VRAM free for Anima
CTX_BIG="${CTX:-131072}"
MIN_FREE_MIB="${MIN_FREE_MIB:-9500}"
SAMPLING="--temp 0.7 --top-k 20 --top-p 0.8 --min-p 0 --presence-penalty 1.0"
CFG_NAME=(); CFG_ARGS=()
for C in 131072 98304 65536 49152 32768; do
  if [ "$C" -le "$CTX_BIG" ]; then
    CFG_NAME+=("ctx$C-fa-q8kv")
    CFG_ARGS+=("-c $C -fa on -ctk q8_0 -ctv q8_0 -b 2048 -ub 1024 --reasoning off $SAMPLING")
  fi
done
CFG_NAME+=("ctx32768-safe")
CFG_ARGS+=("-c 32768 -fa on -ctk q8_0 -ctv q8_0 --reasoning off $SAMPLING")

LP=""
launch_cfg() {
  local i=$1
  echo "$i ${CFG_NAME[$i]}" > /root/vastllm_config.txt
  echo "[vastllm] $(ts) starting config $i: ${CFG_NAME[$i]}"
  nohup /app/llama-server -m "/models/$F1" --host 0.0.0.0 --port 8080 --api-key "$LLM_API_KEY" \
    -ngl 99 -ot per_layer_token_embd=CPU ${F3:+--mmproj /models/$F3} --jinja --metrics -np 1 ${CFG_ARGS[$i]} ${LLAMA_EXTRA:-} \
    > /root/llama.log 2>&1 &
  LP=$!
  echo "[vastllm] $(ts) llama-server launched"
}
wait_ready() {
  local limit=$1 s; s=$(date +%s)
  while [ $(( $(date +%s) - s )) -lt "$limit" ]; do
    curl -sf http://127.0.0.1:8080/health >/dev/null 2>&1 && return 0
    kill -0 $LP 2>/dev/null || return 1
    sleep 1
  done
  return 2
}
stop_server() { [ -n "$LP" ] && kill $LP 2>/dev/null; sleep 1; pkill -9 llama-server 2>/dev/null; sleep 2; }
CUR=-1
start_from() {
  local i=$1 rc
  while [ "$i" -lt "${#CFG_NAME[@]}" ]; do
    launch_cfg $i
    wait_ready 240; rc=$?
    if [ $rc -eq 0 ]; then
      FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d " ")
      if [ -n "$FREE" ] && [ "$FREE" -lt "$MIN_FREE_MIB" ] 2>/dev/null && [ $((i+1)) -lt "${#CFG_NAME[@]}" ]; then
        echo "[vastllm] config $i (${CFG_NAME[$i]}) loaded but only $FREE MiB VRAM free (< $MIN_FREE_MIB) - falling back"
        stop_server; i=$((i+1)); continue
      fi
      CUR=$i
      echo "[vastllm] SERVER READY after $(( $(date +%s) - T0 ))s (config $i: ${CFG_NAME[$i]}, free=${FREE:-?}MiB)"
      return 0
    fi
    echo "[vastllm] config $i (${CFG_NAME[$i]}) failed: $([ $rc -eq 1 ] && echo died || echo timeout) - falling back"
    tail -n 12 /root/llama.log | sed "s/^/[llama-fail] /"
    stop_server
    i=$((i+1))
  done
  return 1
}

if ! start_from 0; then
  echo "[vastllm] llama-server DIED: all configs failed"; tail -n 40 /root/llama.log; exit 1
fi
echo "[vastllm] GPU: $(nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader 2>/dev/null)"

# 7) Finish ComfyUI launch in background (after llama-server is already live)
launch_comfy() {
  # launch_comfy 는 백그라운드 서브셸이라 setup_comfy 를 wait 할 수 없음 -> 결과 파일로 대기
  while [ ! -f /root/comfy_setup.rc ]; do sleep 3; done
  if [ "$(cat /root/comfy_setup.rc)" != "0" ]; then
    echo "ComfyUI / PyTorch 설치 실패" > /root/anima_error
    echo "[vastllm] ANIMA COMFYUI INSTALL FAILED"
    tail -n 20 /root/comfy_install.log | sed "s/^/[comfy-fail] /"
    return 1
  fi
  mkdir -p /opt/ComfyUI/models/diffusion_models /opt/ComfyUI/models/text_encoders /opt/ComfyUI/models/vae
  ln -sf "/models/anima/$ANIMA_UNET_FILE" "/opt/ComfyUI/models/diffusion_models/$ANIMA_UNET_FILE"
  ln -sf "/models/anima/$(basename "$ANIMA_CLIP")" "/opt/ComfyUI/models/text_encoders/$(basename "$ANIMA_CLIP")"
  ln -sf "/models/anima/$(basename "$ANIMA_VAE")" "/opt/ComfyUI/models/vae/$(basename "$ANIMA_VAE")"
  stage comfy_start
  cd /opt/ComfyUI
  nohup /opt/comfy-venv/bin/python main.py --listen 127.0.0.1 --port 8188 --lowvram --disable-auto-launch > /root/comfy.log 2>&1 &
  echo $! > /root/comfy.pid
  echo "[vastllm] $(ts) ComfyUI launched (pid=$(cat /root/comfy.pid))"
  for _ in $(seq 1 90); do
    if curl -sf http://127.0.0.1:8188/system_stats >/dev/null 2>&1; then
      stage ready
      echo "[vastllm] $(ts) ANIMA READY (ComfyUI + shim on :8189)"
      return 0
    fi
    sleep 2
  done
  echo "ComfyUI 서버 시작 실패(시간 초과)" > /root/anima_error
  echo "[vastllm] ComfyUI startup timeout"; tail -n 20 /root/comfy.log | sed "s/^/[comfy] /"
}
launch_comfy &

# 8) Idle watcher (monitors BOTH llama-server AND Anima shim)
IDLE_S=$(awk "BEGIN{print int(${IDLE_H:-0.3333}*3600+0.5)}")
last=$(date +%s); prev=""
while true; do
  sleep 30
  if ! kill -0 $LP 2>/dev/null; then
    echo "[vastllm] llama-server exited unexpectedly (config $CUR) - restarting with next smaller config"
    NEXT=$(( CUR + 1 < ${#CFG_NAME[@]} ? CUR + 1 : CUR ))
    start_from $NEXT || echo "[vastllm] restart failed"
    last=$(date +%s)
  fi
  m=$(curl -s -H "Authorization: Bearer $LLM_API_KEY" http://127.0.0.1:8080/metrics)
  am=$(curl -s http://127.0.0.1:8189/metrics)
  busy_llm=$(printf "%s\n" "$m" | awk "/^llamacpp:(requests_processing|requests_deferred) /{s+=\$2} END{print (s>0)?1:0}")
  busy_ani=$(printf "%s\n" "$am" | awk "/^anima_requests_active /{s+=\$2} END{print (s>0)?1:0}")
  cur=$(printf "%s\n%s\n" "$m" "$am" | grep -E "^(llamacpp:.*_total|anima_requests_total)" | md5sum)
  if [ "$busy_llm" = "1" ] || [ "$busy_ani" = "1" ] || [ "$cur" != "$prev" ]; then
    prev="$cur"; last=$(date +%s)
  fi
  if [ $(( $(date +%s) - last )) -ge "$IDLE_S" ]; then
    selfdestroy "idle ${IDLE_S}s"
    break
  fi
done
