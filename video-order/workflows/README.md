# workflows/

`setup_workflow.py` を実行すると、ここに次の3つが作られます（`.gitignore` 済み）。

| ファイル | 中身 |
|---|---|
| `video_api.json` | 文章→動画のワークフロー（API 形式） |
| `video_i2v_api.json` | 画像→動画のワークフロー（添付画像を1コマ目に使う） |
| `workflow_meta.json` | 元ワークフローの fps・steps・ネガティブなどの標準値 |

手で編集する場合に使える差し込み記号（文字列全体を `"{{SEED}}"` のように書けば数値として入ります）:

`{{PROMPT}}` `{{NEGATIVE}}` `{{SEED}}` `{{STEPS}}` `{{WIDTH}}` `{{HEIGHT}}` `{{FRAMES}}` `{{FPS}}` `{{IMAGE}}`
