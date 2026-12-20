#!/usr/bin/env python3
"""Vast Anima Starter — GPU 서버 컨트롤 대시보드 + Open WebUI 용 고정 프록시.  실행: python3 app.py  ->  http://127.0.0.1:8790
표준 라이브러리만 사용 (Python 3.9+). Vast 키는 이 파이썬 백엔드에만 있고 브라우저로는 절대 안 나갑니다."""
import json, os, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vastcore as vc
import proxy
import gentools

PORT = int(os.environ.get("PORT", "8790"))
HOST = os.environ.get("HOST", "127.0.0.1")

JOB = {"running": False, "log": [], "error": None, "result": None, "started": None}
JOB_LOCK = threading.Lock()


def jlog(msg):
    with JOB_LOCK:
        JOB["log"].append(time.strftime("%H:%M:%S ") + msg)
        del JOB["log"][:-400]


def run_up(opts):
    try:
        res = vc.up(jlog, **opts)
        with JOB_LOCK:
            JOB["result"] = {"endpoint": res["endpoint"], "dph": res["dph"], "setup_seconds": res["setup_seconds"]}
    except BaseException as e:  # up() already destroyed what it created
        with JOB_LOCK:
            JOB["error"] = str(e)[:600]
    finally:
        with JOB_LOCK:
            JOB["running"] = False
        proxy.invalidate()


def start_server(opts=None):
    opts = opts or {}
    with JOB_LOCK:
        if JOB["running"]:
            return "이미 켜는 중이에요. 5~10분 걸려요."
    if not vc.has_vast_key():
        return "Vast API 키가 없어요. 대시보드에서 먼저 저장해 주세요."
    if vc.our_instances():
        return "이미 서버가 있어요 (새로 빌리지 않았어요). 상태를 확인해 보세요."
    with JOB_LOCK:
        if JOB["running"]:
            return "이미 켜는 중이에요."
        JOB.update({"running": True, "log": [], "error": None, "result": None, "started": time.time()})
    o = {"max_life_h": float(opts.get("max_life_h") or vc.DEFAULT_MAX_LIFE_H),
         "idle_h": float(opts.get("idle_h") or vc.DEFAULT_IDLE_H)}
    if opts.get("offer_id"):
        o["offer_id"] = int(opts["offer_id"])
    if opts.get("mode") == "bid":
        o["bid"] = True
    threading.Thread(target=run_up, args=(o,), daemon=True).start()
    proxy.invalidate()
    return "서버 켜기를 시작했어요. 보통 5~10분 걸려요."


def stop_server():
    lines = []
    with JOB_LOCK:
        running = JOB["running"]
        JOB["log"].append(time.strftime("%H:%M:%S ") + "삭제(Destroy) 중...")
    if running:
        vc.CANCEL.set()
    r = vc.destroy_all(lines.append)
    with JOB_LOCK:
        JOB["log"] += [time.strftime("%H:%M:%S ") + l for l in lines]
        JOB["error"] = None
        JOB["result"] = None
    proxy.invalidate()
    return r, lines


def _tool_stop():
    r, _ = stop_server()
    if r["remaining"] == 0:
        return "서버를 삭제(Destroy)했어요. 남은 서버 0개, 과금이 멈췄어요. Vast 잔액 $%.2f" % (r["credit"] or 0)
    return "삭제 요청은 했지만 아직 %s개가 남아 있어요. 잠시 뒤 상태를 다시 확인해 주세요." % r["remaining"]


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "VastAnimaStarter/1.0"

    def log_message(self, fmt, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            raise vc.VastError("요청이 너무 커요")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def _safe(self, fn, *a):
        try:
            fn(self, *a)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json({"error": {"message": "프록시 오류: %s" % type(e).__name__, "type": "proxy_error"}}, 500)
            except Exception:
                pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path.startswith("/v1/"):
            return self._safe(proxy.handle_v1, "GET")
        if u.path.startswith("/tools"):
            return self._safe(proxy.handle_tools, "GET")
        if u.path.startswith("/outputs/"):
            return self._safe(proxy.serve_output, u.path)
        try:
            if u.path in ("/", "/gpu", "/gpu/", "/gpu.html", "/index.html"):
                b = (HERE / "gpu.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif u.path == "/api/gpu":
                self._json(proxy.gpu_info())
            elif u.path == "/api/offers":
                q = parse_qs(u.query)
                self._json(proxy.offers_info(q.get("refresh", ["0"])[0] == "1", q.get("mode", ["ondemand"])[0]))
            elif u.path == "/api/outputs":
                self._json({"outputs": proxy.list_outputs(48)})
            else:
                self._json({"error": "not found"}, 404)
        except vc.VastError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "서버 오류: %s" % e}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path.startswith("/v1/"):
            return self._safe(proxy.handle_v1, "POST")
        if u.path.startswith("/tools"):
            return self._safe(proxy.handle_tools, "POST")
        try:
            if u.path == "/api/key":
                vc.set_vast_key(str(self._body().get("key", "")))
                try:
                    c = vc.credit()
                except vc.VastError as e:
                    vc.save_dotenv_value("VAST_API_KEY", "")
                    raise vc.VastError("키가 Vast에서 거부됐어요: %s" % str(e)[:120])
                proxy.invalidate()
                self._json({"ok": True, "credit": c})
            elif u.path == "/api/up":
                b = self._body()
                with JOB_LOCK:
                    if JOB["running"]:
                        return self._json({"error": "이미 켜는 중이에요"}, 409)
                msg = start_server(b)
                if msg.startswith("이미 서버") or msg.startswith("Vast API"):
                    return self._json({"error": msg}, 409)
                self._json({"ok": True, "message": msg})
            elif u.path == "/api/down":
                self._body()
                r, lines = stop_server()
                self._json({"ok": True, "remaining": r["remaining"], "account_total": r.get("account_total"),
                            "credit": r["credit"], "log": lines})
            elif u.path == "/api/anima/test":
                b = self._body()
                b.setdefault("filename_prefix", "test")
                if not str(b.get("prompt") or "").strip():
                    b["prompt"] = "1girl, solo, long hair, smile, upper body, looking at viewer, simple background"
                self._json(gentools.generate_anima_image(b, "http://" + (self.headers.get("Host") or "127.0.0.1:%d" % PORT)))
            else:
                self._json({"error": "not found"}, 404)
        except vc.VastError as e:
            self._json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json({"error": "서버 오류: %s" % e}, 500)
            except Exception:
                pass


def main():
    proxy.LOCAL_ONLY[0] = HOST in ("127.0.0.1", "localhost", "::1")
    proxy.proxy_key()
    gentools.PUBLIC_BASE[0] = "http://127.0.0.1:%d" % PORT

    def _job_view():
        with JOB_LOCK:
            return {"running": JOB["running"], "error": JOB["error"], "log": list(JOB["log"][-6:])}

    proxy._JOB_FN[0] = _job_view
    proxy.HOOKS.update(start=start_server, stop=_tool_stop)
    srv = ThreadingHTTPServer((HOST, PORT), H)
    url = "http://127.0.0.1:%d" % PORT
    print("=" * 60)
    print("Vast Anima Starter 대시보드: %s" % url)
    print("Open WebUI 연결 주소: %s/v1   /   도구: %s/tools/web   (API 키: sk-local)" % (url, url))
    print("Vast API 키: %s" % ("저장됨" if vc.has_vast_key() else "없음 -> 대시보드에서 입력하세요"))
    if not proxy.LOCAL_ONLY[0]:
        print("주의: HOST=%s 로 외부에 열려 있어요. API 키는 data/proxy_key 값이어야 해요." % HOST)
    print("종료: Ctrl+C. 이 창을 닫아도 GPU 서버는 계속 켜져 과금되니, 끝나면 꼭 [삭제(Destroy)]를 누르세요.")
    print("=" * 60)
    if os.environ.get("OPEN_BROWSER", "1") != "0":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
