# こえ工房の導入(AI エージェント向け)

利用者の Windows に、こえ工房を入れて、利用者のパイプラインから使えるようにする手順書です。
あなた(Claude Code などの AI エージェント)は、上から順に実行してください。
利用者は、次のように頼むだけで始められます。

> この SETUP_AGENT.md を読んで、こえ工房を入れて、私の作業から使えるようにして。

## 守ること
1. **Google のログインは利用者本人が行う。** 認可コード、パスワード、トークンを受け取らない・読まない・書き残さない。
2. 買わない。`colab pay`、有料プランの申し込み、支払いの操作はしない。
3. `colab stop --all` は使わない。自分が作っていない Colab のセッションは止めない。
4. 利用者の今の設定を、黙って書き換えない。変える前に、何を変えるかを伝える。
5. 声は、利用者本人の声か、本人の許可がある声だけ(詳しくは `AGENTS.md`)。
6. 失敗したら、出たエラーをそのまま利用者に伝える。できていないことを「できた」と言わない。

## 0. 利用者に聞くこと(最初にまとめて聞く)
| 聞くこと | 既定 |
|---|---|
| アプリを置くフォルダ | `%USERPROFILE%\koe-kobo`(日本語や OneDrive の下は避ける) |
| 声・重み・出力を置くフォルダ(`KOE_HOME`) | アプリと同じ場所 |
| できた音声をまとめて保存するフォルダ | `%USERPROFILE%\Documents\こえ` |
| Colab(T4)を使うか。声と台本が利用者の Google の Colab に上がる | 使う |
| 見た目: classic(昔ながら)/ modern(すっきり)/ dark(夜)/ large(大きな文字) | classic |
| 組み込み先(MCP / コマンド / なし)と、そのプロジェクトの場所 | MCP |

## 1. 確かめる
```powershell
$PSVersionTable.PSVersion          # Windows PowerShell 5.1 以上
git --version                      # 無ければ: winget install --id Git.Git -e
Get-PSDrive C | Select-Object Free # 置き先のドライブに 6GB 以上
```

## 2. 取ってくる・入れる
```powershell
git clone https://github.com/kanta0410/koe-kobo.git "$env:USERPROFILE\koe-kobo"
Set-Location "$env:USERPROFILE\koe-kobo"
powershell -ExecutionPolicy Bypass -File install.ps1 -Shortcut
```

- `install.ps1` が uv、Python 3.12、部品、Colab CLI(`.venv\Scripts\colab.exe`、版 0.8.1)、重みを入れます。
- 数分から十数分かかります(回線しだい)。時間切れのある実行のしかたを避け、裏で動かして終わりを待つ。
- `KOE_HOME` を別の場所にするときは、**`install.ps1` の前に**設定します。

```powershell
$env:KOE_HOME = 'D:\koe-data'                                       # 今の端末
[Environment]::SetEnvironmentVariable('KOE_HOME', $env:KOE_HOME, 'User')  # 次から(利用者に伝えてから)
```

## 3. 設定
`config.json`(アプリのフォルダ)が既定です。聞いた内容を書きます。`save_dir` は `\` を2つ重ねます。

```json
{
  "design": "modern",
  "save_dir": "C:\\Users\\名前\\Documents\\こえ",
  "keep_connected": false
}
```

画面で変えた値は `KOE_HOME\settings.json` に入り、`config.json` より優先されます。

## 4. 動くことを確かめる(声の登録の前)
```powershell
.venv\Scripts\python.exe -m unittest discover -s tests   # 全部 OK
.venv\Scripts\python.exe tools\smoke.py                  # 配布元の見本の声で1文。OK と出る
```

`smoke.py` は「見本」という声を登録します。要らなければ、あとで `KOE_HOME\voices\見本` を消してよいか利用者に聞きます。

## 5. Google の認証(Colab を使う場合。利用者が行う)
利用者にこう伝えます。

> ご自分の PowerShell を開いて、次の2行を実行してください。表示された URL をブラウザで開き、ご自分の Google アカウントで許可し、出てきたコードを**その端末に**貼ってください。コードは私に送らないでください。
> 初めて Colab を使う場合は、先に https://colab.research.google.com/ を一度開いて、規約に同意してください。

```powershell
Set-Location "$env:USERPROFILE\koe-kobo"
.venv\Scripts\colab.exe sessions
```

利用者が終わったと言ったら、あなたが `.venv\Scripts\colab.exe sessions` を実行して、ログインを求められずに一覧(または `No active sessions`)が出ることを確かめます。
ログインを求める表示が出たら、そこで止めて利用者にもう一度お願いします。

Colab CLI の公式の対応は Linux と macOS です。Windows では 0.8.1 で動作を確認していますが、版は上げないでください。

## 6. 声を登録する
利用者に、30秒ほどの静かな録音の場所と、本人の声(または許可がある声)であることを確かめます。
画面の「声を足す」か、MCP の `add_voice`(`consent: true` は利用者が明言したときだけ)を使います。
受け取った `.koevoice` がある場合:

```powershell
.venv\Scripts\python.exe -m koe.pack import C:\path\to\声.koevoice   # 利用者が yes と答える
```

## 7. パイプラインに組み込む

### A. MCP(AI エージェントから使う)
`AGENTS.md` の「MCP の登録」のとおりです。利用者のプロジェクトのフォルダで実行します。

```powershell
claude mcp add --env PYTHONPATH=C:\path\to\koe-kobo --transport stdio koe -- C:\path\to\koe-kobo\.venv\Scripts\python.exe -m koe.mcp_server
claude mcp list   # koe が Connected
```

`KOE_HOME` を使う場合は `--env KOE_HOME=...` も足します。
続けて何度も作るときは `device: "colab"` と `keep_connected: true`、終わったら `colab_disconnect`。

### B. コマンド(スクリプトや動画の自動編集から使う)
アプリのフォルダで実行します(ほかの場所からは `PYTHONPATH` にアプリのフォルダを指定)。

```powershell
.venv\Scripts\python.exe -m koe.cli --voice 名前 --script C:\work\台本.json --device colab --save C:\work\audio
```

標準出力は JSON 1つです(`status`, `done`, `failed`, `folder`, `files`, `errors`, `saved.folder`)。終了コード 0 は全部成功。
台本の形は `AGENTS.md` を見てください。組み込み先には、この呼び出しを1つの関数にして、終了コードと `errors` を必ず確かめるように書きます。

## 8. 最後の確認と報告
1. 短い台本1本で、選んだ組み込み方(A か B)で実際に作る。
2. Colab を使った場合は `.venv\Scripts\colab.exe sessions` で、こえ工房のセッション(`koe-tts-...`)が残っていないことを確かめる。
3. 利用者に報告する: 置いた場所、保存先、見た目、組み込み方と呼び出し例、できたこと、できなかったこと。

## 困ったとき
| 症状 | すること |
|---|---|
| `install.ps1` が途中で失敗 | 出たエラーを読み、同じコマンドをもう一度(途中から進みます) |
| T4 が借りられない(`Allocation refused`) | 時間を置く。動いたままの自分のセッションが無いか確かめる。無料枠は借りられないことがあります |
| `停止を確認できません` | `.venv\Scripts\colab.exe sessions` で表示された `koe-tts-...` を `.venv\Scripts\colab.exe stop -s <名前>` で止め、利用者に知らせる |
| PC の電源が切れた・眠った | 次にアプリを開くと止め直します。念のため `colab sessions` を確かめる |
