param([string]$Python = 'python', [string]$Destination = "$PSScriptRoot\dist")
$ErrorActionPreference = 'Stop'
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name MEmuCleaner `
    --paths $PSScriptRoot --collect-submodules dissect.extfs --collect-submodules dissect.hypervisor.disk `
    --add-data "$PSScriptRoot\native;native" --add-data "$PSScriptRoot\licenses;licenses" `
    --distpath $Destination --workpath "$PSScriptRoot\build" --specpath "$PSScriptRoot\build" `
    "$PSScriptRoot\main.py"
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
