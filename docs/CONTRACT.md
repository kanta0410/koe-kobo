# 画面・サーバー・MCP の約束

共通の入口は `koe/service.py` の `Service`。作る順番は、この PC で1列、Colab で1列。この約束を変えるときは、このファイルも直す。
試験は `KOE_ENGINE=fake`(モデル不要)と `KOE_HOME=<一時フォルダ>` で回す。標準ライブラリの `unittest` を使う。

## HTTP(`koe/server.py`。127.0.0.1 だけで待つ)
| 方法と道 | 入力(JSON) | 返り |
|---|---|---|
| GET `/` | | `koe/ui/index.html` |
| GET `/api/state` | | `Service.state()` |
| GET `/api/prompt?topic=&count=&style=` | | `{"prompt": str}` |
| POST `/api/speak` | `{text, voice, style, device?, keep?}` | `{"job_id"}` |
| POST `/api/samples` | `{voice, device}` | `{job_id}`(12の型の見本) |
| POST `/api/batch` | `{script, voice, device?, keep?}` device は local / colab。keep は連続生成 | `{"job_id"}` |
| GET `/api/jobs/<id>` | | `Service.job()` |
| POST `/api/jobs/<id>/cancel` | | `{}` |
| POST `/api/open` | `{job_id}` | 出力フォルダを開く `{}` |
| POST `/api/voices` | `{name, filename, data_base64, consent}` | `{name, lora}` |
| GET `/audio/<job_id>/<file>` | | wav |
| POST `/api/sample` | `{voice, style}` | `{url, job_id}`(作ってあれば url) |
| GET `/api/colab` | | `{connected, busy, keep, message, error, idle_seconds_left}` |
| POST `/api/colab/disconnect` | `{}` | `{}`(止めるのは裏で行う) |
| GET `/api/settings` | | `{design, save_dir, keep_connected, designs}` |
| POST `/api/settings` | 上の3つのうち変えるもの | 変えた後の設定 |
| POST `/api/save` | `{job_ids, dest?}` | `{folder, count}` |
| POST `/api/packs` | `{data_base64, consent}` | `{name, lora}` |
| POST `/api/export` | `{name}` | `{path}`(フォルダも開く) |

- エラーは 400 `{"error": str, "errors": [{"line", "message"}]}`(errors は台本のときだけ)。無いものは 404。
- 安全: Host が `127.0.0.1:<port>` か `localhost:<port>` 以外は 403。POST は `Content-Type: application/json` 以外は 415。
  `Origin` があって自分と違えば 403。`/audio` は出力フォルダの外に出られないこと。
