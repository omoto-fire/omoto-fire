# ComfyUI ワークフローの置き方

1. ComfyUI でいつも使っている動画生成ワークフローを開く
2. 設定（歯車）→「開発者モード（Dev mode）」を ON
3. メニューから **Export (API)** / 「API形式で保存」を選び、`video_api.json` としてこのフォルダに保存
4. `video_api.json` をテキストエディタで開き、値を次の「差し込み記号」に書き換える

| 書き換える場所 | 差し込み記号 |
|---|---|
| ポジティブプロンプトの `"text"` | `"{{PROMPT}}"` |
| ネガティブプロンプトの `"text"` | `"{{NEGATIVE}}"` |
| `"seed"` / `"noise_seed"` | `"{{SEED}}"` |
| `"width"` | `"{{WIDTH}}"` |
| `"height"` | `"{{HEIGHT}}"` |
| `"length"` / `"num_frames"` / `"frames"` | `"{{FRAMES}}"` |
| `"frame_rate"` / `"fps"` | `"{{FPS}}"` |

- 引用符ごと `"{{SEED}}"` と書いてOK。数値欄は自動で数値に戻ります。
- 書き換えなかった値（モデル名・steps・cfg など）はそのまま使われます。
- 出力は `SaveVideo` / `SaveAnimatedWEBP` / `VHS_VideoCombine` などの保存ノードから自動で回収します。

`example_wan_t2v_api.json` は書き換え例です（Wan 2.x テキスト→動画）。モデルのファイル名は自分の環境に合わせてください。
