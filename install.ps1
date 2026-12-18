# こえ工房を入れる。使い方: powershell -ExecutionPolicy Bypass -File install.ps1
param([switch]$Shortcut, [switch]$SkipModel)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
function Invoke-Step { param($Exe) & $Exe @args; if ($LASTEXITCODE -ne 0) { throw "失敗しました: $Exe $args" } }

$need = if ($SkipModel) { 2 } else { 6 }
$free = (Get-PSDrive (Get-Location).Drive.Name).Free / 1GB
if ($free -lt $need) { throw ("空きが足りません。{0}GB 必要で、今は {1:N1}GB です" -f $need, $free) }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'uv(Python を用意する道具)を入れます'
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
if (-not (Test-Path .venv)) { Invoke-Step uv venv --python 3.12 .venv }
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
Invoke-Step uv pip install --python $py --index-strategy unsafe-best-match -r requirements.txt
Invoke-Step uv pip install --python $py --no-deps -r requirements-irodori.txt
if (-not $SkipModel) { Invoke-Step $py -m koe.setup_model }

if ($Shortcut) {
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'こえ工房.lnk'))
    $link.TargetPath = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
    $link.Arguments = '-m koe.desktop'
    $link.WorkingDirectory = $PSScriptRoot
    $link.Save()
}
Write-Host '終わりました。start.cmd をダブルクリックしてください'
