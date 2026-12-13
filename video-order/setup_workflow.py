#!/usr/bin/env python3
"""動画発注窓口用の ComfyUI ワークフローを用意する。

使い方:
  A) いま動いているワークフローを変換（おすすめ）
     python3 setup_workflow.py --from ~/Downloads/my_wan_workflow_api.json

  B) Mac mini に入っているモデルから Wan 2.2 TI2V-5B 用ワークフローを自動で組む
     python3 setup_workflow.py

どちらも workflows/ に次の3つを書き出す:
  video_api.json      … 文章→動画
  video_i2v_api.json  … 画像→動画（添付画像を1コマ目にする）
  workflow_meta.json  … 元ワークフローの fps・steps・ネガティブなど
"""
import argparse
import copy
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
WF_DIR = BASE / "workflows"

# Wan 2.2 公式テンプレートのネガティブ（umt5 は中国語ネガティブがよく効く）
WAN_NEGATIVE = (
    "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，低质量，"
    "JPEG压缩残留，丑陋的，残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，毁容的，形态畸形的肢体，"
    "手指融合，静止不动的画面，杂乱的背景，三条腿，背景人很多，倒着走"
)

OUTPUT_CLASSES = {"SaveVideo", "VHS_VideoCombine", "SaveAnimatedWEBP", "SaveAnimatedPNG", "SaveWEBM", "SaveImage", "PreviewImage"}
FPS_KEYS = {"CreateVideo": "fps", "VHS_VideoCombine": "frame_rate", "SaveAnimatedWEBP": "fps", "SaveAnimatedPNG": "fps", "SaveWEBM": "fps"}
IMAGE_INPUTS = ("start_image", "end_image", "image", "clip_vision_output", "start_frame")


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int))


def say(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ A) 変換
def trace_text_encoder(wf, nid, seen=None):
    """conditioning を逆にたどって text 入力を持つノードを探す。"""
    seen = seen or set()
    if nid in seen or nid not in wf:
        return None
    seen.add(nid)
    node = wf[nid]
    if isinstance(node["inputs"].get("text"), str):
        return nid
    for k, v in node["inputs"].items():
        if is_link(v) and ("cond" in k or k in ("positive", "negative")):
            found = trace_text_encoder(wf, str(v[0]), seen)
            if found:
                return found
    return None


def ancestors(wf, nid, acc=None):
    acc = set() if acc is None else acc
    if nid in acc or nid not in wf:
        return acc
    acc.add(nid)
    for v in wf[nid]["inputs"].values():
        if is_link(v):
            ancestors(wf, str(v[0]), acc)
    return acc


def prune(wf):
    outs = [n for n, node in wf.items() if node["class_type"] in OUTPUT_CLASSES or node["class_type"].startswith("Save")]
    keep = set()
    for n in outs:
        ancestors(wf, n, keep)
    return {n: node for n, node in wf.items() if n in keep}


def convert(wf):
    if "nodes" in wf and "links" in wf:
        sys.exit("✗ これは画面保存用の形式です。ComfyUI のメニューから「Export (API)」で書き出したファイルを指定してください。")
    wf = {str(k): v for k, v in wf.items() if isinstance(v, dict) and "class_type" in v}
    meta = {"source": "converted"}
    notes = []

    # プロンプト
    pos = neg = None
    for nid, node in wf.items():
        ins = node["inputs"]
        if is_link(ins.get("positive")) and pos is None:
            pos = trace_text_encoder(wf, str(ins["positive"][0]))
        if is_link(ins.get("negative")) and neg is None:
            neg = trace_text_encoder(wf, str(ins["negative"][0]))
    if not pos:
        sys.exit("✗ ポジティブプロンプトのノードが見つかりません（KSampler の positive につながる CLIPTextEncode）")
    wf[pos]["inputs"]["text"] = "{{PROMPT}}"
    notes.append(f"プロンプト  → ノード {pos} ({wf[pos]['class_type']})")
    if neg and neg != pos:
        meta["default_negative"] = wf[neg]["inputs"]["text"]
        wf[neg]["inputs"]["text"] = "{{NEGATIVE}}"
        notes.append(f"ネガティブ  → ノード {neg}（元の文言は標準ネガティブとして保存）")

    # シード・ステップ
    step_nodes = []
    for nid, node in wf.items():
        ins = node["inputs"]
        for k in ("seed", "noise_seed"):
            if isinstance(ins.get(k), int):
                ins[k] = "{{SEED}}"
                notes.append(f"シード      → ノード {nid}.{k}")
        if isinstance(ins.get("steps"), int):
            step_nodes.append(nid)
    if len(step_nodes) == 1:
        nid = step_nodes[0]
        meta["steps"] = wf[nid]["inputs"]["steps"]
        wf[nid]["inputs"]["steps"] = "{{STEPS}}"
        notes.append(f"ステップ    → ノード {nid}（元の値 {meta['steps']} を本番画質で使用）")
    elif step_nodes:
        notes.append("ステップ    → サンプラーが複数あるので変更しません（下書き画質でも同じステップ数）")

    # 解像度・長さ
    latent = None
    for nid, node in wf.items():
        ins = node["inputs"]
        if all(isinstance(ins.get(k), int) for k in ("width", "height")) and any(isinstance(ins.get(k), int) for k in ("length", "num_frames", "frames")):
            latent = nid
            meta["source_size"] = [ins["width"], ins["height"]]
            ins["width"], ins["height"] = "{{WIDTH}}", "{{HEIGHT}}"
            for k in ("length", "num_frames", "frames"):
                if isinstance(ins.get(k), int):
                    meta["source_frames"] = ins[k]
                    ins[k] = "{{FRAMES}}"
            notes.append(f"解像度・長さ → ノード {nid} ({node['class_type']}, 元 {meta['source_size'][0]}x{meta['source_size'][1]}, {meta.get('source_frames')}フレーム)")
            break
    if not latent:
        notes.append("⚠ 解像度・長さのノードが見つかりません（縦横比と秒数の指定は効きません）")

    # fps
    for nid, node in wf.items():
        k = FPS_KEYS.get(node["class_type"])
        if k and isinstance(node["inputs"].get(k), (int, float)):
            meta["fps"] = node["inputs"][k]
            node["inputs"][k] = "{{FPS}}"
            notes.append(f"fps         → ノード {nid}（元の値 {meta['fps']}）")

    # 画像入力の有無で t2v / i2v を作り分け
    loaders = [n for n, node in wf.items() if node["class_type"] == "LoadImage"]
    if loaders:
        i2v = copy.deepcopy(wf)
        for n in loaders:
            i2v[n]["inputs"]["image"] = "{{IMAGE}}"
        t2v = copy.deepcopy(wf)
        img_nodes = set(loaders)
        for n, node in t2v.items():
            if n in img_nodes:
                continue
            for k in list(node["inputs"]):
                v = node["inputs"][k]
                if k in IMAGE_INPUTS and is_link(v) and img_nodes & ancestors(t2v, str(v[0])):
                    del node["inputs"][k]
        t2v = prune(t2v)
        notes.append(f"画像入力    → LoadImage ノード {', '.join(loaders)}（文章のみの注文ではこの経路を外します）")
    else:
        t2v = wf
        i2v = copy.deepcopy(wf)
        if latent and wf[latent]["class_type"] in ("Wan22ImageToVideoLatent", "WanImageToVideo"):
            new_id = str(max(int(n) for n in wf if n.isdigit()) + 1)
            i2v[new_id] = {"class_type": "LoadImage", "inputs": {"image": "{{IMAGE}}"}}
            i2v[latent]["inputs"]["start_image"] = [new_id, 0]
            notes.append(f"画像入力    → LoadImage ノード {new_id} を追加して {latent}.start_image につなぎました")
        else:
            i2v = None
            notes.append("⚠ 画像→動画には対応できない構成なので、画像つき注文は使えません")
    return t2v, i2v, meta, notes


# ------------------------------------------------------------------ B) 自動生成
def object_info(base, cls):
    try:
        with urllib.request.urlopen(f"{base}/object_info/{cls}", timeout=10) as r:
            return json.loads(r.read()).get(cls)
    except urllib.error.URLError as e:
        sys.exit(f"✗ ComfyUI ({base}) に接続できません: {e.reason}\n  先に ComfyUI を起動してください（cd ~/ComfyUI && python main.py）")


def combo(info, name):
    if not info:
        return []
    for sect in ("required", "optional"):
        spec = info.get("input", {}).get(sect, {}).get(name)
        if spec:
            if isinstance(spec[0], list):
                return spec[0]
            if spec[0] == "COMBO" and len(spec) > 1:
                return spec[1].get("options", [])
    return []


def pick(cands, must, prefer=(), avoid=()):
    low = lambda s: s.lower().replace("_", "").replace("-", "").replace(".", "")
    hits = [c for c in cands if all(any(m in low(c) for m in group) for group in must)]
    hits.sort(key=lambda c: (any(a in low(c) for a in avoid), [p not in low(c) for p in prefer]))
    return hits


def build(base, args):
    gguf_unet = object_info(base, "UnetLoaderGGUF")
    clip_gguf = object_info(base, "CLIPLoaderGGUF")
    if not gguf_unet:
        say("ℹ ComfyUI-GGUF のノードが見つかりません（safetensors のモデルだけを探します）")

    unets = [("UnetLoaderGGUF", f) for f in combo(gguf_unet, "unet_name")]
    unets += [("UNETLoader", f) for f in combo(object_info(base, "UNETLoader"), "unet_name")]
    wan_group = ("wan22", "wan2.2", "wan2_2")
    if args.model:
        model = next(((c, f) for c, f in unets if f == args.model), None) or sys.exit(f"✗ モデル {args.model} が見つかりません")
    else:
        names = pick([f for _, f in unets], [("wan22",), ("ti2v", "5b")], prefer=("gguf",))
        if not names:
            say("✗ Wan 2.2 TI2V-5B のモデルが見つかりません。見つかったモデル:")
            for _, f in unets:
                say("   - " + f)
            sys.exit("  --model ファイル名 で指定してください")
        model = next((c, f) for c, f in unets if f == names[0])

    clip_list = combo(clip_gguf, "clip_name") if clip_gguf else combo(object_info(base, "CLIPLoader"), "clip_name")
    clips = [args.clip] if args.clip else pick(clip_list, [("umt5",)], prefer=("gguf", "fp16", "bf16"), avoid=("fp8",))
    if not clips:
        sys.exit("✗ テキストエンコーダ（umt5_xxl）が見つかりません。models/text_encoders に入れてください")
    clip = clips[0]
    clip_cls = "CLIPLoaderGGUF" if clip.lower().endswith(".gguf") else "CLIPLoader"

    vaes = [args.vae] if args.vae else pick(combo(object_info(base, "VAELoader"), "vae_name"), [("wan22", "wan2.2"), ("vae",)])
    if not vaes:
        sys.exit("✗ wan2.2_vae.safetensors が見つかりません（5B は Wan 2.2 専用の VAE が必要です。2.1 の VAE は使えません）")
    vae = vaes[0]

    for f in (model[1], clip):
        if "fp8" in f.lower():
            say(f"⚠ {f} は fp8 です。Mac (MPS) は fp8 を扱えずエラーになることがあります。fp16 か GGUF 版をおすすめします")

    save_info = object_info(base, "SaveVideo")
    save_inputs = {"video": ["10", 0], "filename_prefix": "video-order/clip"}
    fmts = combo(save_info, "format")
    save_inputs["format"] = "mp4" if "mp4" in fmts else (fmts[0] if fmts else "mp4")
    if "codec" in (save_info or {}).get("input", {}).get("required", {}):
        save_inputs["codec"] = "auto"

    unet_inputs = {"unet_name": model[1]} if model[0] == "UnetLoaderGGUF" else {"unet_name": model[1], "weight_dtype": "default"}
    clip_inputs = {"clip_name": clip, "type": "wan"} if clip_cls == "CLIPLoaderGGUF" else {"clip_name": clip, "type": "wan", "device": "default"}

    t2v = {
        "1": {"class_type": model[0], "inputs": unet_inputs},
        "2": {"class_type": clip_cls, "inputs": clip_inputs},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "{{PROMPT}}"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "{{NEGATIVE}}"}},
        "7": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"vae": ["3", 0], "width": "{{WIDTH}}", "height": "{{HEIGHT}}", "length": "{{FRAMES}}", "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0], "latent_image": ["7", 0],
                                                  "seed": "{{SEED}}", "steps": "{{STEPS}}", "cfg": 5.0, "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "CreateVideo", "inputs": {"images": ["9", 0], "fps": "{{FPS}}"}},
        "11": {"class_type": "SaveVideo", "inputs": save_inputs},
    }
    i2v = copy.deepcopy(t2v)
    i2v["12"] = {"class_type": "LoadImage", "inputs": {"image": "{{IMAGE}}"}}
    i2v["7"]["inputs"]["start_image"] = ["12", 0]
    meta = {"source": "generated", "fps": 24, "steps": 20, "default_negative": WAN_NEGATIVE}
    notes = [f"モデル      → {model[1]} ({model[0]})", f"テキスト    → {clip} ({clip_cls})", f"VAE         → {vae}",
             "設定        → shift 8 / cfg 5 / uni_pc / simple / 24fps / 本番20ステップ（Wan 2.2 5B 公式テンプレート準拠）"]
    return t2v, i2v, meta, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", help="ComfyUI から Export (API) したワークフロー JSON")
    ap.add_argument("--comfy", default="http://127.0.0.1:8188", help="ComfyUI のアドレス")
    ap.add_argument("--model", help="自動生成時: 使うモデルのファイル名")
    ap.add_argument("--clip", help="自動生成時: テキストエンコーダのファイル名")
    ap.add_argument("--vae", help="自動生成時: VAE のファイル名")
    args = ap.parse_args()

    if args.src:
        src = Path(args.src).expanduser()
        say(f"▶ {src} を変換します")
        t2v, i2v, meta, notes = convert(json.loads(src.read_text(encoding="utf-8")))
    else:
        say(f"▶ {args.comfy} に入っているモデルから Wan 2.2 TI2V-5B 用ワークフローを組みます")
        t2v, i2v, meta, notes = build(args.comfy.rstrip("/"), args)

    for n in notes:
        say("  " + n)
    WF_DIR.mkdir(exist_ok=True)
    (WF_DIR / "video_api.json").write_text(json.dumps(t2v, ensure_ascii=False, indent=2), encoding="utf-8")
    written = ["video_api.json"]
    if i2v:
        (WF_DIR / "video_i2v_api.json").write_text(json.dumps(i2v, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append("video_i2v_api.json")
    (WF_DIR / "workflow_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append("workflow_meta.json")
    say("✓ workflows/ に書き出しました: " + ", ".join(written))
    say("  server.py を起動（または再起動）すれば使えます")


if __name__ == "__main__":
    main()
