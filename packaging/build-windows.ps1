# Build the ready-made Windows x64 download. MUST run on Windows under MSYS2
# (UCRT64); do not cross-build from Linux. Produces dist\icom-emu-<version>-win-x64.zip.
#
# Prerequisites (from an MSYS2 UCRT64 shell):
#   pacman -S --needed mingw-w64-ucrt-x86_64-{gcc,meson,ninja,pkgconf,gtk3,glib2,pixman,gnutls,python}
#   git mtools
# Then run this from PowerShell, or run the equivalent bash in the UCRT64 shell.
param([string]$Version = "0.1.0")
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Name = "icom-emu-$Version-win-x64"
$Out  = Join-Path $Repo "dist"
$Stage = Join-Path $env:TEMP "icom-emu-win-$Version"
New-Item -Force -ItemType Directory $Out, $Stage | Out-Null

# 1. Build qemu-system-arm under MSYS2 (bash sees the pinned tag + qemu/patches).
& "C:\msys64\usr\bin\bash.exe" -lc "cd '$($Repo -replace '\\','/')' && qemu/setup.sh"
$Qbin = Join-Path $Repo "qemu\qemu-src\build\qemu-system-arm.exe"
if (!(Test-Path $Qbin)) { throw "qemu-system-arm.exe not built" }

# 2. Stage tracked source + the binary at the path the tools expect + pc-bios.
$B = Join-Path $Stage $Name
$Bq = Join-Path $B "qemu\qemu-src\build"
New-Item -Force -ItemType Directory $Bq | Out-Null
& git -C $Repo archive --format=zip -o "$Stage\src.zip" HEAD
Expand-Archive "$Stage\src.zip" -DestinationPath $B -Force
Copy-Item $Qbin $Bq
Copy-Item (Join-Path $Repo "qemu\qemu-src\build\pc-bios") $Bq -Recurse

# 3. Collect the UCRT64 DLLs the binary needs, so the .zip is self-contained.
& "C:\msys64\usr\bin\bash.exe" -lc "cd '$($Bq -replace '\\','/')' && ldd qemu-system-arm.exe | grep -i ucrt64 | awk '{print \$3}' | xargs -I{} cp {} ."

Copy-Item (Join-Path $Here "dist-README.md") (Join-Path $B "README-BINARY.md")
Copy-Item (Join-Path $Here "bootstrap.sh") (Join-Path $B "bootstrap.sh")
Copy-Item (Join-Path $Repo "qemu\qemu-src\COPYING") (Join-Path $Bq "QEMU-COPYING") -ErrorAction SilentlyContinue

Compress-Archive -Path $B -DestinationPath (Join-Path $Out "$Name.zip") -Force
Write-Host "built: $Out\$Name.zip"
