#!/usr/bin/env python3
"""動画発注窓口 — Mac mini 上で動くローカル専用の受付サーバー。

クラウドを一切通さず、
  ローカルLLM（Ollama / LM Studio / mlx_lm.server など OpenAI 互換API）で注文をヒアリングし、
  ローカルの動画生成ツール（ComfyUI API または任意のコマンド）へ直接発注する。

Python 3.9+ の標準ライブラリだけで動く。
"""
import json
import mimetypes
import os
import random
import re
import shlex
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("VIDEO_ORDER_CONFIG", BASE / "config.json"))


def load_config():
    path = CONFIG_PATH if CONFIG_PATH.exists() else BASE / "config.example.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


CFG = load_config()
OUT_DIR = (BASE / CFG.get("output_dir", "outputs")).resolve()
OUT_DIR.mkdir(parents=True, exist_ok=True)
JOBS_PATH = OUT_DIR / "jobs.json"

UPLOAD_DIR = OUT_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

# Wan 2.2 TI2V-5B 向け（幅・高さは 32 の倍数）。config の generation.resolutions で上書き可。
DEFAULT_RESOLUTIONS = {
    "standard": {"16:9": [1280, 704], "9:16": [704, 1280], "1:1": [960, 960], "4:3": [1024, 768], "3:4": [768, 1024]},
    "draft": {"16:9": [832, 480], "9:16": [480, 832], "1:1": [640, 640], "4:3": [704, 544], "3:4": [544, 704]},
}
QUALITIES = ("draft", "standard")


def resolutions():
    r = {q: dict(v) for q, v in DEFAULT_RESOLUTIONS.items()}
    for q, v in CFG.get("generation", {}).get("resolutions", {}).items():
        r.setdefault(q, {}).update(v)
    return r


ASPECTS = tuple(DEFAULT_RESOLUTIONS["standard"])


def workflow_meta():
    """setup_workflow.py が書き出す、元ワークフローの既定値（fps・steps など）。"""
    p = BASE / "workflows" / "workflow_meta.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def gen_setting(key, default=None):
    gen = CFG.get("generation", {})
    if key in gen:
        return gen[key]
    return workflow_meta().get(key, default)

SYSTEM_PROMPT = """あなたは動画生成ツールの「発注窓口」担当です。ユーザーは日本語で作りたい動画を伝えてきます。
あなたの仕事:
1. 必要なら短く質問して内容を固める（被写体・動き・カメラワーク・雰囲気・時間帯・画風・縦横比・長さ）。曖昧でも推測で埋めてよい。質問は一度に2つまで。
2. 内容が固まったら、日本語で短く要約したうえで、必ず次の形式の注文書を出す:

```order
{
  "title": "日本語の短いタイトル",
  "prompt": "English prompt for the video model. Describe subject, action, camera motion, lighting, style in one rich paragraph.",
  "negative": "",
  "aspect": "16:9",
  "seconds": 5,
  "seed": null
}
```

ルール:
- prompt は必ず英語。被写体の見た目・動き・カメラの動き・光・質感を具体的に。動きは1〜2個に絞る（短い動画なので）。
- negative は基本は空文字 ""。ユーザーが「〇〇は出さないで」と言ったときだけ英語で書く（標準のネガティブは自動で付く）。
- ユーザーが画像を添付している場合、その画像が動画の1コマ目になる。prompt にはその画像から「どう動くか」を中心に書く。
- aspect は 16:9 / 9:16 / 1:1 / 4:3 / 3:4 のどれか。seconds は 1〜{max_seconds}。
- 修正依頼が来たら、修正後の注文書を丸ごと出し直す。
- 注文書以外の説明は簡潔に。"""


# ---------------------------------------------------------------- jobs store
class JobStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.jobs = {}
        if path.exists():
            try:
                for j in json.loads(path.read_text(encoding="utf-8")):
                    if j["status"] in ("queued", "running"):
                        j["status"] = "error"
                        j["error"] = "サーバー再起動で中断されました"
                    self.jobs[j["id"]] = j
            except Exception:
                traceback.print_exc()

    def save(self):
        data = sorted(self.jobs.values(), key=lambda j: j["created"])
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, job):
        with self.lock:
            self.jobs[job["id"]] = job
            self.save()

    def update(self, jid, **kw):
        with self.lock:
            self.jobs[jid].update(kw)
            self.save()

    def list(self):
        with self.lock:
            return sorted((dict(j) for j in self.jobs.values()), key=lambda j: -j["created"])


STORE = JobStore(JOBS_PATH)
QUEUE = []
QUEUE_CV = threading.Condition()


# ---------------------------------------------------------------- helpers
def http_json(url, payload=None, timeout=600):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    llm = CFG.get("llm", {})
    if llm.get("api_key") and url.startswith(llm.get("base_url", "\0")):
        req.add_header("Authorization", "Bearer " + llm["api_key"])
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:1500]
        raise RuntimeError(f"{url} が HTTP {e.code} を返しました: {detail}") from None


def http_multipart(url, fields, file_field, filename, data, timeout=120):
    boundary = "----vo" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, data=b"".join(parts), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def unload_llm():
    """Mac はメモリ共有なので、生成前に Ollama のモデルをメモリから降ろす（Ollama 以外では何もしない）。"""
    llm = CFG["llm"]
    if not llm.get("unload_before_generate", True):
        return
    native = re.sub(r"/v1/?$", "", llm["base_url"].rstrip("/"))
    try:
        http_json(native + "/api/generate", {"model": llm["model"], "keep_alive": 0}, timeout=30)
    except Exception:
        pass


def strip_think(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def extract_order(text):
    m = re.search(r"```order\s*(\{.*?\})\s*```", text, re.S) or re.search(
        r"```(?:json)?\s*(\{[^`]*\"prompt\"[^`]*\})\s*```", text, re.S
    )
    if not m:
        return None
    try:
        return normalize_order(json.loads(m.group(1)))
    except Exception:
        return None


def normalize_order(o):
    gen = CFG.get("generation", {})
    max_s = gen.get("max_seconds", 5)
    aspect = o.get("aspect") if o.get("aspect") in ASPECTS else gen.get("default_aspect", "16:9")
    quality = o.get("quality") if o.get("quality") in QUALITIES else gen.get("default_quality", "draft")
    image = os.path.basename(str(o.get("image") or "")) or None
    if image and not (UPLOAD_DIR / image).is_file():
        image = None
    try:
        seconds = max(1, min(max_s, float(o.get("seconds") or gen.get("default_seconds", 5))))
    except (TypeError, ValueError):
        seconds = gen.get("default_seconds", 5)
    seed = o.get("seed")
    try:
        seed = int(seed) if seed not in (None, "", "null") else None
    except (TypeError, ValueError):
        seed = None
    return {
        "title": str(o.get("title") or "無題")[:80],
        "prompt": str(o.get("prompt") or "").strip(),
        "negative": str(o.get("negative") or "").strip(),
        "aspect": aspect,
        "seconds": seconds,
        "seed": seed,
        "quality": quality,
        "image": image,
    }


def render_params(order):
    gen = CFG.get("generation", {})
    w, h = resolutions()[order["quality"]][order["aspect"]]
    fps = gen_setting("fps", 24)
    step = gen.get("frame_multiple", 4)  # Wan 系は 4n+1 フレーム
    frames = int(round(order["seconds"] * fps)) // step * step + gen.get("frame_offset", 1)
    seed = order["seed"] if order["seed"] is not None else random.randint(0, 2**31 - 1)
    steps = gen_setting("steps", 20)
    if order["quality"] == "draft":
        steps = gen.get("draft_steps") or max(8, int(steps * 0.75))
    negative = ", ".join(x for x in (gen_setting("default_negative", ""), order["negative"]) if x)
    return {
        "PROMPT": order["prompt"],
        "NEGATIVE": negative,
        "WIDTH": w,
        "HEIGHT": h,
        "FRAMES": frames,
        "FPS": fps,
        "SECONDS": order["seconds"],
        "SEED": seed,
        "STEPS": steps,
        "IMAGE": "",
    }


def fill_placeholders(obj, params):
    """{{NAME}} を置換。文字列全体が {{NAME}} なら数値型のまま入れる。"""
    if isinstance(obj, dict):
        return {k: fill_placeholders(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fill_placeholders(v, params) for v in obj]
    if isinstance(obj, str):
        m = re.fullmatch(r"\{\{(\w+)\}\}", obj)
        if m and m.group(1) in params:
            return params[m.group(1)]
        return re.sub(r"\{\{(\w+)\}\}", lambda mm: str(params.get(mm.group(1), mm.group(0))), obj)
    return obj


# ---------------------------------------------------------------- backends
def run_comfyui(job, params):
    bc = CFG["backend"]
    base = bc.get("url", "http://127.0.0.1:8188").rstrip("/")
    image = job["order"].get("image")
    if image:
        wf_path = BASE / bc.get("workflow_i2v", "workflows/video_i2v_api.json")
        if not wf_path.exists():
            raise RuntimeError(f"画像つき注文用のワークフロー {wf_path.name} がありません（setup_workflow.py を実行してください）")
        up = http_multipart(base + "/upload/image", {"overwrite": "true", "subfolder": "video-order", "type": "input"},
                            "image", image, (UPLOAD_DIR / image).read_bytes())
        params["IMAGE"] = f"{up['subfolder']}/{up['name']}" if up.get("subfolder") else up["name"]
        STORE.update(job["id"], params=params)
    else:
        wf_path = BASE / bc.get("workflow", "workflows/video_api.json")
    if not wf_path.exists():
        raise RuntimeError(f"ワークフロー {wf_path.name} がありません（setup_workflow.py を実行してください）")
    workflow = fill_placeholders(json.loads(wf_path.read_text(encoding="utf-8")), params)
    unload_llm()
    try:
        return _comfy_wait(job, base, bc, workflow)
    finally:
        if bc.get("free_after", True):
            try:  # 生成が終わったら ComfyUI のモデルを降ろし、LLM が使えるメモリを空ける
                http_json(base + "/free", {"unload_models": True, "free_memory": True}, timeout=30)
            except Exception:
                pass


def _comfy_wait(job, base, bc, workflow):
    res = http_json(base + "/prompt", {"prompt": workflow, "client_id": "video-order"})
    if res.get("node_errors"):
        raise RuntimeError("ComfyUI ノードエラー: " + json.dumps(res["node_errors"], ensure_ascii=False)[:500])
    pid = res["prompt_id"]
    STORE.update(job["id"], backend_ref=pid)
    deadline = time.time() + bc.get("timeout_sec", 10800)
    while time.time() < deadline:
        time.sleep(3)
        hist = http_json(f"{base}/history/{pid}", timeout=30)
        if pid not in hist:
            continue
        entry = hist[pid]
        status = entry.get("status", {})
        if status.get("status_str") == "error":
            msgs = [m for m in status.get("messages", []) if m and m[0] == "execution_error"]
            raise RuntimeError("ComfyUI 実行エラー: " + json.dumps(msgs, ensure_ascii=False)[:800])
        files = []
        for out in entry.get("outputs", {}).values():
            for key in ("videos", "gifs", "images"):
                for f in out.get(key, []):
                    if f.get("type") == "temp":
                        continue
                    files.append(f)
        if not files and not status.get("completed"):
            continue
        # 動画を優先
        files.sort(key=lambda f: 0 if f["filename"].lower().endswith((".mp4", ".webm", ".mov", ".gif")) else 1)
        saved = []
        for f in files[:4]:
            q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")})
            name = f"{job['id']}_{os.path.basename(f['filename'])}"
            with urllib.request.urlopen(f"{base}/view?{q}", timeout=300) as r, open(OUT_DIR / name, "wb") as w:
                w.write(r.read())
            saved.append(name)
        if not saved:
            raise RuntimeError("ComfyUI は完了しましたが出力ファイルが見つかりません（Save/VideoCombine ノードを確認）")
        return saved
    raise RuntimeError("タイムアウトしました")


def run_command(job, params):
    bc = CFG["backend"]
    ext = bc.get("output_ext", "mp4")
    name = f"{job['id']}.{ext}"
    p = dict(params, OUTPUT=str(OUT_DIR / name), OUTPUT_DIR=str(OUT_DIR), JOB_ID=job["id"])
    if job["order"].get("image"):
        p["IMAGE"] = str(UPLOAD_DIR / job["order"]["image"])
    cmd = bc["command"]
    args = fill_placeholders(cmd if isinstance(cmd, list) else shlex.split(cmd), p)
    args = [str(a) for a in args]
    log_path = OUT_DIR / f"{job['id']}.log"
    with open(log_path, "w", encoding="utf-8") as log:
        log.write("$ " + shlex.join(args) + "\n\n")
        log.flush()
        proc = subprocess.run(
            args, cwd=bc.get("cwd") or None, stdout=log, stderr=subprocess.STDOUT,
            timeout=bc.get("timeout_sec", 3600),
        )
    if proc.returncode != 0:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-800:]
        raise RuntimeError(f"コマンドが終了コード {proc.returncode} で失敗:\n{tail}")
    if not (OUT_DIR / name).exists():
        # ツールが別名で保存した場合: job id を含む最新ファイルを拾う
        cands = sorted((f for f in OUT_DIR.glob(f"{job['id']}*") if f.suffix not in (".log",)), key=lambda f: f.stat().st_mtime)
        if not cands:
            raise RuntimeError(f"出力ファイル {name} が作られませんでした（{{{{OUTPUT}}}} を使っているか確認）")
        return [c.name for c in cands]
    return [name]


def run_mock(job, params):
    """動作確認用: 何も生成せず、注文内容をテキストで保存する。"""
    time.sleep(2)
    name = f"{job['id']}_mock.txt"
    (OUT_DIR / name).write_text(json.dumps(params, ensure_ascii=False, indent=2), encoding="utf-8")
    return [name]


BACKENDS = {"comfyui": run_comfyui, "command": run_command, "mock": run_mock}


def worker():
    while True:
        with QUEUE_CV:
            while not QUEUE:
                QUEUE_CV.wait()
            jid = QUEUE.pop(0)
        job = STORE.jobs[jid]
        STORE.update(jid, status="running", started=time.time())
        try:
            params = render_params(job["order"])
            STORE.update(jid, params=params)
            files = BACKENDS[CFG["backend"]["type"]](job, params)
            STORE.update(jid, status="done", files=files, finished=time.time())
        except Exception as e:
            traceback.print_exc()
            STORE.update(jid, status="error", error=str(e), finished=time.time())


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "VideoOrder/1.0"

    def log_message(self, fmt, *args):
        if not self.path.startswith("/api/jobs"):
            super().log_message(fmt, *args)

    # --- auth: config の access_token を設定すると LAN 内でも合言葉が必要
    def authed(self):
        token = CFG.get("access_token")
        if not token:
            return True
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if q.get("token", [None])[0] == token:
            return True
        cookie = self.headers.get("Cookie", "")
        return f"vo_token={token}" in cookie.replace(" ", "").split(";")

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if not self.authed():
            return self.send(401, "<h1>401</h1><p>URL に ?token=合言葉 を付けて開いてください。</p>", "text/html; charset=utf-8")
        extra = {}
        token = CFG.get("access_token")
        if token:
            extra["Set-Cookie"] = f"vo_token={token}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly"
        if url.path in ("/", "/index.html"):
            return self.send(200, (BASE / "static/index.html").read_bytes(), "text/html; charset=utf-8", extra)
        if url.path == "/api/status":
            return self.send(200, status_info())
        if url.path == "/api/jobs":
            return self.send(200, STORE.list())
        if url.path.startswith(("/files/", "/uploads/")):
            folder = UPLOAD_DIR if url.path.startswith("/uploads/") else OUT_DIR
            name = os.path.basename(urllib.parse.unquote(url.path.split("/", 2)[2]))
            f = folder / name
            if not f.is_file():
                return self.send(404, {"error": "not found"})
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return self.send_file(f, ctype)
        self.send(404, {"error": "not found"})

    def send_file(self, f, ctype):
        size = f.stat().st_size
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and (m := re.match(r"bytes=(\d*)-(\d*)", rng)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            elif m.group(2):
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = fh.read(min(1 << 20, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_POST(self):
        if not self.authed():
            return self.send(401, {"error": "unauthorized"})
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/chat":
                return self.send(200, chat(self.body()))
            if path == "/api/order":
                return self.send(200, submit(self.body()))
            if path == "/api/upload":
                return self.send(200, upload(self))
        except urllib.error.URLError as e:
            return self.send(502, {"error": f"接続できません: {e.reason}（ローカルLLM/生成ツールが起動しているか確認）"})
        except Exception as e:
            traceback.print_exc()
            return self.send(500, {"error": str(e)})
        self.send(404, {"error": "not found"})


def chat(req):
    llm = CFG["llm"]
    max_s = CFG.get("generation", {}).get("max_seconds", 5)
    messages = [{"role": "system", "content": SYSTEM_PROMPT.replace("{max_seconds}", str(max_s))}]
    for m in req.get("messages", [])[-40:]:
        if m.get("role") in ("user", "assistant") and m.get("content"):
            messages.append({"role": m["role"], "content": m["content"]})
    payload = {"model": llm["model"], "messages": messages, "temperature": llm.get("temperature", 0.6), "stream": False}
    payload.update(llm.get("extra", {}))
    res = http_json(llm["base_url"].rstrip("/") + "/chat/completions", payload, timeout=llm.get("timeout_sec", 600))
    text = strip_think(res["choices"][0]["message"].get("content") or "")
    return {"reply": text, "order": extract_order(text)}


def upload(h):
    n = int(h.headers.get("Content-Length") or 0)
    if n <= 0 or n > 30 * 1024 * 1024:
        raise ValueError("画像は 30MB までです")
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(h.headers.get("Content-Type", "").split(";")[0])
    if not ext:
        raise ValueError("PNG / JPEG / WebP の画像を選んでください")
    name = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6] + ext
    (UPLOAD_DIR / name).write_bytes(h.rfile.read(n))
    return {"image": name}


def submit(req):
    order = normalize_order(req.get("order") or {})
    if not order["prompt"]:
        raise ValueError("prompt が空です")
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    job = {"id": jid, "created": time.time(), "status": "queued", "order": order, "files": []}
    STORE.add(job)
    with QUEUE_CV:
        QUEUE.append(jid)
        QUEUE_CV.notify()
    return job


def status_info():
    llm, bc = CFG["llm"], CFG["backend"]
    info = {"llm_model": llm["model"], "backend": bc["type"], "llm_ok": False, "backend_ok": bc["type"] != "comfyui"}
    try:
        http_json(llm["base_url"].rstrip("/") + "/models", timeout=3)
        info["llm_ok"] = True
    except Exception:
        pass
    if bc["type"] == "comfyui":
        try:
            http_json(bc.get("url", "http://127.0.0.1:8188").rstrip("/") + "/system_stats", timeout=3)
            info["backend_ok"] = True
        except Exception:
            pass
    info["queue"] = len(QUEUE)
    info["max_seconds"] = CFG.get("generation", {}).get("max_seconds", 5)
    info["resolutions"] = resolutions()
    info["i2v"] = bc["type"] != "comfyui" or (BASE / bc.get("workflow_i2v", "workflows/video_i2v_api.json")).exists()
    return info


def main():
    threading.Thread(target=worker, daemon=True).start()
    host, port = CFG.get("host", "127.0.0.1"), int(CFG.get("port", 8765))
    srv = ThreadingHTTPServer((host, port), Handler)
    shown = "localhost" if host in ("0.0.0.0", "127.0.0.1") else host
    print(f"動画発注窓口: http://{shown}:{port}/  (LLM={CFG['llm']['model']}, backend={CFG['backend']['type']})")
    if host == "0.0.0.0":
        print("  同じWi-Fiのスマホからは http://<Mac miniのIP>:%d/ で開けます" % port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
