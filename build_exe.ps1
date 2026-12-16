# Builds dist\DefiladeTrainer.exe in a separate environment, so the project's own stays clean.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = "build\env\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $base = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
    & $base -m venv build\env
    if ($LASTEXITCODE) { throw "Could not create the build environment." }
}
& $python -m pip install --quiet --disable-pip-version-check -r requirements.txt pyinstaller
if ($LASTEXITCODE) { throw "Could not install the build tools." }
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --log-level WARN `
    --name DefiladeTrainer --specpath build --workpath build\work --distpath dist `
    --icon "$PSScriptRoot\trainer_art\icon.ico" --add-data "$PSScriptRoot\trainer_art;trainer_art" `
    defilade_trainer.py
if ($LASTEXITCODE) { throw "The build failed." }
Get-Item dist\DefiladeTrainer.exe
