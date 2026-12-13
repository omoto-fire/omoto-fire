# 🎬 動画発注窓口（ローカル専用）

Mac mini の **ComfyUI + Wan 2.2 TI2V-5B** に、チャットで直接注文する窓口です。
クラウド（Claude など）は一切通さず、**Mac mini 上のローカルLLM** が注文をヒアリングして注文書にまとめ、そのまま ComfyUI へ発注します。トークン課金なしで使い放題です。

```
スマホ / Mac のブラウザ
        │  日本語で「こんな動画がほしい」（📎で画像も添付できる）
        ▼
  動画発注窓口 server.py（Mac mini, :8765）
        │  ① ローカルLLM（Ollama）が注文書を作成 … 英語プロンプト・縦横比・秒数
        │  ② 確認・編集して「発注」
        │  ③ LLM をメモリから降ろす（Mac はメモリ共有のため）
        ▼
  ComfyUI（127.0.0.1:8188）+ Wan 2.2 TI2V-5B（GGUF）
        │  ④ 完成したら ComfyUI のモデルも降ろして、LLM 用にメモリを空ける
        ▼
  完成動画を窓口に表示・保存（outputs/）
```

- Python 3 の標準機能だけで動きます（`pip install` 不要。ComfyUI の Python 環境とも別で OK）
- 発注は順番待ちで 1 本ずつ処理します
- **画質は2段階**: 下書き（832×480 など・速い）→ 気に入ったら「本番画質で作る」（1280×704 の 720p）
- **画像→動画**: 📎 で添付した画像を1コマ目にして動かします（TI2V の画像モード）
- 履歴・動画は `outputs/` に保存。サーバーを再起動しても残ります

---

## 1. ローカルLLM（Ollama）を入れる

```bash
brew install ollama
brew services start ollama      # 常駐させる
ollama pull qwen3:14b           # 日本語が得意
```

Mac mini のメモリに合わせてモデルを選んでください（生成中は自動で LLM を降ろすので、動画生成と取り合いません）。

| Mac mini のメモリ | おすすめ |
|---|---|
| 16GB | `qwen3:8b` |
| 24〜32GB | `qwen3:14b`（標準設定） |
| 48GB 以上 | `qwen3:32b` |

モデルを変えたら `config.json` の `llm.model` を合わせます。

## 2. ワークフローを用意する（初回だけ）

ComfyUI をいつもの方法で起動しておいてから、次の **A か B** を行います。

### A. いま使っているワークフローを変換する（おすすめ）
すでに Mac mini で動いている設定（GGUF の読み込み、MPS 向けの調整など）をそのまま使えるので確実です。

1. ブラウザで ComfyUI（http://127.0.0.1:8188）を開き、いつもの Wan 2.2 5B のワークフローを読み込む
2. メニューの **ワークフロー → エクスポート (API)**（Workflow → Export (API)）で JSON を保存
3. 変換する:
   ```bash
   cd video-order
   python3 setup_workflow.py --from ~/Downloads/保存したファイル.json
   ```
   プロンプト・ネガティブ・シード・ステップ・解像度・長さ・fps を見つけて、差し込み用の記号に置き換えます。
   元のネガティブ・steps・fps は「標準値」として引き継がれます。
   LoadImage がある場合は、画像あり用と文章のみ用の2本を自動で作り分けます。

### B. 入っているモデルから自動で組む
```bash
cd video-order
python3 setup_workflow.py
```
ComfyUI に入っているモデル一覧を調べて、Wan 2.2 TI2V-5B（GGUF を優先）・umt5 テキストエンコーダ・Wan 2.2 VAE を選び、公式テンプレートと同じ設定（shift 8 / cfg 5 / uni_pc / simple / 24fps）で組みます。
選ばれたファイルが違うときは `--model` `--clip` `--vae` でファイル名を指定できます。

> ⚠ Mac（MPS）は **fp8** のモデルを扱えないことがあります。テキストエンコーダは `umt5_xxl_fp16.safetensors` か GGUF 版（`umt5-xxl-encoder-Q8_0.gguf` など）がおすすめです。
> 5B モデルには **Wan 2.2 専用の VAE（wan2.2_vae.safetensors）** が必要です。2.1 の VAE は使えません。

## 3. 起動

```bash
cd video-order
cp config.example.json config.json   # 初回のみ
python3 server.py
```
または Finder で `start.command` をダブルクリック。
ブラウザで **http://localhost:8765/** を開き、右上の ● が2つとも緑なら準備完了です。

### 使い方のコツ
- まず **下書き** で動きを確認 → 履歴の「本番画質で作る」で 720p にする（解像度が変わるので構図は少し変わることがあります）
- Wan 2.2 5B は 24fps・最長 121 フレーム（約5秒）なので、秒数は最大5秒にしています
- 動きは1〜2個に絞ると破綻しにくいです（LLM にもそう指示してあります）
- LLM は画像の中身を見られません。画像を添付したら「この猫が振り向く」のように、何をどう動かすかを書いてください

## 4. スマホから使う（任意）

ComfyUI は今まで通り Mac mini の中だけ（127.0.0.1）で待ち受けたままで OK です。窓口だけを公開します。
`config.json` を次のようにして再起動:
```json
"host": "0.0.0.0",
"access_token": "好きな合言葉"
```
同じ Wi-Fi のスマホで `http://<Mac miniのIP>:8765/?token=合言葉` を開きます（一度開けば合言葉は記憶されます）。
外出先から使うなら **Tailscale** を Mac mini とスマホに入れて、Tailscale の IP で開くのが安全です（ルーターのポート開放は不要）。

## 5. Mac mini の起動時に自動で立ち上げる（任意）

「システム設定 → 一般 → ログイン項目」に `start.command` を追加します。ComfyUI と Ollama も自動で起動するようにしておいてください。

---

## 設定（config.json）

| 項目 | 意味 |
|---|---|
| `llm.model` | Ollama のモデル名 |
| `llm.unload_before_generate` | 生成前に LLM をメモリから降ろす（標準: する） |
| `backend.free_after` | 生成後に ComfyUI のモデルを降ろす（標準: する。続けて何本も作るなら `false` の方が速い） |
| `backend.timeout_sec` | 1本あたりの待ち時間の上限（標準 3 時間） |
| `generation.default_quality` | `draft`（下書き）か `standard`（本番） |
| `generation.max_seconds` | 最大秒数（5B は 5 秒まで） |
| `generation.resolutions` | 画質・縦横比ごとの解像度を上書き（32 の倍数）。例: `{"draft": {"16:9": [640, 352]}}` |
| `generation.draft_steps` | 下書きのステップ数（未指定なら本番の 3/4） |

ComfyUI 以外の、コマンドで動く生成ツールにつなぐこともできます（`backend.type` を `"command"` にする。`server.py` の `run_command` を参照）。

## うまくいかないとき

| 症状 | 確認すること |
|---|---|
| 右上の LLM が赤 | `ollama list` でモデルがあるか、`brew services list` で ollama が動いているか |
| 右上の comfyui が赤 | ComfyUI が起動しているか（http://127.0.0.1:8188 が開けるか） |
| 「HTTP 400 … value_not_in_list」 | ワークフロー内のモデルのファイル名が違う → `setup_workflow.py` をやり直す |
| 「Float8 … MPS」系のエラー | fp8 のモデルを使っている → fp16 か GGUF 版に替える |
| 途中で止まる・とても遅い | 下書き画質や短い秒数で試す。ComfyUI のターミナルに出ている表示も確認 |

ComfyUI 側のエラーは窓口の履歴カードにそのまま表示されます。

## プライバシー
会話・プロンプト・画像・動画はすべて Mac mini の中で完結します。通信先は `config.json` に書いたローカルの Ollama と ComfyUI だけです。
