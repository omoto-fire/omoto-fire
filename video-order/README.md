# 🎬 動画発注窓口（ローカル専用）

Mac mini の動画生成ツールに、**チャットで直接注文する窓口**です。
クラウド（Claude など）は一切通さず、**Mac mini 上のローカルLLM** が注文をヒアリングして注文書にまとめ、そのまま生成ツールへ発注します。トークン課金なしで使い放題です。

```
スマホ / Mac のブラウザ
        │  日本語で「こんな動画がほしい」
        ▼
  動画発注窓口 (server.py, Mac mini)
        │  ① ローカルLLM（Ollama 等）が注文書を作成（英語プロンプト・縦横比・秒数）
        │  ② 確認・編集して「発注」
        ▼
  動画生成ツール（ComfyUI / 任意のコマンド） → 完成動画を窓口に表示・保存
```

- Python 3 の標準ライブラリだけで動きます（`pip install` 不要）
- 発注は順番待ちキューで 1 本ずつ処理（Mac mini のメモリを取り合わない）
- 履歴・動画は `outputs/` に保存。サーバーを再起動しても残ります

---

## 1. ローカルLLMを用意（どれか1つ）

**Ollama（おすすめ）**
```bash
brew install ollama
ollama serve            # 常駐（アプリ版なら起動するだけ）
ollama pull qwen3:14b   # 日本語◎。メモリ16GBなら qwen3:8b、32GB以上なら qwen3:32b も可
```
→ `config.json` の `llm.base_url` は `http://127.0.0.1:11434/v1`、`llm.model` は `qwen3:14b`

**LM Studio** を使う場合: サーバーを起動し `base_url` を `http://127.0.0.1:1234/v1`、`model` を読み込んだモデル名に。
**mlx_lm.server / llama.cpp server** なども OpenAI 互換APIなのでそのまま使えます。

## 2. 動画生成ツールとつなぐ

`config.json` の `backend.type` で選びます。

### A. ComfyUI を使っている場合（`"type": "comfyui"`）
1. ComfyUI を起動（標準 `http://127.0.0.1:8188`）
2. いつもの動画ワークフローを **API形式で書き出し**、`workflows/video_api.json` に保存
3. プロンプトやシードの値を `{{PROMPT}}` などの差し込み記号に書き換える
   → 手順は [`workflows/README.md`](workflows/README.md)、例は `workflows/example_wan_t2v_api.json`

### B. コマンドで動くツールの場合（`"type": "command"`）
mlx 系スクリプトや自作の生成スクリプトなど、コマンド1発で動画を出すツールなら何でもOK。
```json
"backend": {
  "type": "command",
  "command": ["python3", "/Users/あなた/tools/generate.py",
              "--prompt", "{{PROMPT}}", "--negative", "{{NEGATIVE}}",
              "--width", "{{WIDTH}}", "--height", "{{HEIGHT}}",
              "--frames", "{{FRAMES}}", "--seed", "{{SEED}}",
              "--output", "{{OUTPUT}}"],
  "cwd": "/Users/あなた/tools",
  "output_ext": "mp4"
}
```
`{{OUTPUT}}` に動画を書き出してもらえば窓口に表示されます。ログは `outputs/<注文ID>.log`。

### C. まず試すだけ（`"type": "mock"`）
生成せず注文内容をテキストで保存します。LLMとの会話だけ確かめたいときに。

使える差し込み記号: `{{PROMPT}}` `{{NEGATIVE}}` `{{WIDTH}}` `{{HEIGHT}}` `{{FRAMES}}` `{{FPS}}` `{{SECONDS}}` `{{SEED}}`（command では加えて `{{OUTPUT}}` `{{OUTPUT_DIR}}` `{{JOB_ID}}`）

## 3. 起動

```bash
cd video-order
cp config.example.json config.json   # 初回のみ。中身を自分の環境に合わせる
python3 server.py
```
または Finder で `start.command` をダブルクリック。
ブラウザで **http://localhost:8765/** を開く。右上の ● が両方緑なら接続OK。

## 4. スマホから使う（任意）

`config.json` を次のようにして再起動:
```json
"host": "0.0.0.0",
"access_token": "好きな合言葉"
```
同じWi-Fiのスマホで `http://<Mac miniのIP>:8765/?token=合言葉` を開く（一度開けば合言葉は記憶されます）。
Mac mini の IP は「システム設定 → Wi-Fi → 詳細」で確認。
外出先から使うなら **Tailscale** を Mac mini とスマホに入れて、Tailscale のIPで開くのが安全です（ポート開放は不要）。

## 5. Mac mini 起動時に自動で立ち上げる（任意）

「システム設定 → 一般 → ログイン項目」に `start.command` を追加するのが一番簡単です。

---

### 解像度・長さの調整
`config.json` の `generation`:
- `fps`: 生成ツールのフレームレート（Wan 系は 16、LTX 系は 24 など）
- `frame_multiple` / `frame_offset`: フレーム数の制約（Wan 系は 4n+1 → 4 と 1。LTX 系は 8n+1 → 8 と 1）
- `max_seconds`: LLM が提案する最大秒数
- 縦横比ごとの解像度は `server.py` の `ASPECTS` で変更できます

### プライバシー
会話・プロンプト・動画はすべて Mac mini 内で完結します。外部への通信は、あなたが `config.json` に書いたローカルのLLM / 生成ツールのアドレスだけです。
