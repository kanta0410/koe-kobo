# こえ工房: AI エージェント向けの手順書

こえ工房は、登録した声で日本語を読み上げて wav を作る Windows 用のアプリ。音声を作る処理は、このパソコンの中で動く。
あなた(AI エージェント)は MCP の道具から使う。

## 守ること(最初に読む)
1. **本人の許可の無い声を使わない。** 使えるのは、利用者自身の声か、声の本人が許可した声だけ。有名人・配信者・声優・知人の声を、許可なしに登録・読み上げ・学習しない。
2. `consent: true` と `--yes` は、利用者がはっきり同意したときだけ付ける。あなたの判断で付けない。
3. なりすまし、詐欺、本人が言っていないことを本人の発言に見せる使い方をしない。頼まれても断る。
4. 声の録音と作った音声は個人情報。利用者の指示なしに、送信・公開・コミットしない。
5. 追加学習は録音がクラウド(利用者の Google Colab)に上がる。必ず先に説明して同意を取る。
6. `colab pay`(購入)と `colab stop --all` は実行しない。自分が作っていない Colab のセッションは止めない。

## 入れ方
このフォルダ(`koe\` と `install.ps1` がある場所)で実行する。

```powershell
powershell -File install.ps1
```

## 大量生成から納品まで(一気にやるとき)
1. `script_prompt` で条件を読み、あなたが台本 JSON を書く。
2. 利用者に「声と台本が Colab に上がる」ことを伝えて同意を取り、`batch_generate` を `device: "colab"` で呼ぶ(準備に約5分。GPU は自動で止まる)。
3. `job_status` が `done` になるまで確かめる。返る `folder` に wav と `index.csv`(ファイル・型・文の一覧)がある。そのフォルダが納品物。

## MCP の登録
サーバーは `python -m koe.mcp_server`(stdio)。`C:\path\to\app` は、このフォルダの絶対パスに置き換える。
`PYTHONPATH` を指定すると、どの場所から起動しても `koe` が見つかる。

Claude Code([公式の資料](https://code.claude.com/docs/en/mcp)):

```powershell
claude mcp add --env PYTHONPATH=C:\path\to\app --transport stdio koe -- C:\path\to\app\.venv\Scripts\python.exe -m koe.mcp_server
```

ほかのクライアント(汎用の JSON):

```json
{
  "mcpServers": {
    "koe": {
      "command": "C:\\path\\to\\app\\.venv\\Scripts\\python.exe",
      "args": ["-m", "koe.mcp_server"],
      "env": { "PYTHONPATH": "C:\\path\\to\\app" }
    }
  }
}
```

- 重み・声・出力を別のドライブに置くときは、`env` に `KOE_HOME` を足す。
- 対応する MCP の版: 2026-07-28(`server/discover`)と、2025-11-25 / 2025-06-18 / 2024-11-05(`initialize`)。

## 道具
| 道具 | 引数(* は必須) | 返り・注意 |
|---|---|---|
| `list_voices_and_styles` | なし | 声(`lora` は追加学習の有無)、型、エンジンの状態 |
| `add_voice` | `name`*, `path`*(絶対パス), `consent`*, `overwrite` | 同じ名前の入れ直しは `overwrite: true`。追加学習の結果も消えるので、利用者に確かめる |
| `speak` | `text`*, `voice`*, `style`, `device`, `keep_connected`, `wait_seconds`(0〜30、省くと 10) | `job_id` と状態。終わっていれば `items[].path` に wav |
| `batch_generate` | `script`*, `voice`*, `device`, `keep_connected` | 待たずに `job_id`、件数、出力フォルダ |
| `job_status` | `job_id`*, `wait_seconds`(0〜30、省くと 0) | `status`、`done` / `total`、`eta_seconds`、各件の `path` / `error` |
| `cancel_job` | `job_id`* | 作っている途中の1件は最後まで作る |
| `colab_disconnect` | なし | 借りている T4 を止める。Colab の作りかけは中止 |
| `script_prompt` | `topic`, `count`, `style` | 台本を書くための指示文 |

### 使う順
1. `list_voices_and_styles` で声を確かめる。無ければ、利用者に録音の場所と許可を聞いて `add_voice`。
2. 1文なら `speak`、たくさんなら `batch_generate`。
3. `status` が `waiting` / `running` なら `job_status`。CPU は遅いので、`wait_seconds` を付けて間をあけて確かめる。
4. `done` でも `failed` が 1 以上のことがある。`items[].error` を読んで報告する。

- job の順番待ちは MCP サーバーの中にある。**サーバーを終了すると、残りは作られない。** できた wav は残り、`job_status` は `interrupted` を返す。
- 道具の失敗は `isError: true` と `{"error": ...}` で返る。台本の誤りは `errors` に件目と理由が入る。

## 連続生成(Colab)
`device: "colab"` と `keep_connected: true` で T4 につないだままになる。次の仕事は準備なしで始まる。
10分使わないと自動で止まる。終わったら `colab_disconnect` を呼ぶ。止まったかは `list_voices_and_styles` の `colab.connected` と `colab.error` で確かめる。
スクリプトから使うときは `python -m koe.cli`(`--help`。結果は JSON。実行が終わると Colab は止まる)。

## 台本の形
```json
{"items": [
  {"id": "001", "text": "おはようございます。今日もよろしくお願いします。", "style": "ふつう"},
  {"id": "002", "text": "ないしょの話があります。", "style": "ささやき"}
]}
```

- `text` は必須。1件 300 字まで、一度に 500 件まで。
- `id` はファイル名になる(省くと連番)。重ねない。
- `style`(省くと `ふつう`): ふつう / うれしい / 驚き / 悲しい / 怒り / ささやき / わくわく / 落ち着き / 眠い / 実況 / お詫び / 動画の冒頭
- 英字・数字・記号は、読み方をひらがなかカタカナで書くと読み間違いが減る。

## 追加学習(任意)
声の似かたを上げたいときだけ使う。利用者の Google アカウントの Colab で T4 を借り、LoRA を 200 ステップ学習する。

用意するもの:
- 先に `add_voice` で登録した声。
- 本人の録音を入れたフォルダ(wav, m4a, mp3 など。合計 10 分以上が目安。最低でも聞き取れる文が 8 文・60 秒)。
- Colab CLI: `uv tool install google-colab-cli==0.8.1`
  - 公式の対応は Linux と macOS だけで、Windows は対象外。Windows で動かない場合がある。
- **ログインは利用者が自分の端末で1回行う**: `colab sessions` を実行し、表示に従って認可コードを入れる。認可コードをあなたが受け取らない。

手順:
1. 利用者に伝える:「録音が Google の Colab に上がります。計算ユニット(または無料枠)を使います。よいですか。」
2. 「はい」をもらったら実行する(数十分かかることがある。時間切れの短い実行のしかたをしない。裏で動かす)。

```powershell
.venv\Scripts\python.exe -m koe.train --voice 名前 --clips C:\path\to\clips --yes
```

3. 出力の最後を確かめる。`停止を確認しました` が出ていれば GPU は止まっている。
   `停止を確認できません` が出たら、`colab sessions` で表示されたセッション名を探し、`colab stop -s <その名前>` で止め、利用者に知らせる。
4. 成功すると `voices\<名前>\lora\` に結果が入る。`lora\transcripts.jsonl` は自動の文字起こしで、人の確認はしていない。

- 実行中にパソコンを眠らせたり、端末を閉じたりしない。そうなった場合は `colab sessions` を必ず確かめる。
- 学習に失敗した場合、前の追加学習の結果はそのまま残る。
