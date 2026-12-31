#requires -Version 5.1
<#
PhotoVault starten -- der Weg fuer neue Nutzer unter Windows.

    start.bat            starten; beim ersten Mal der Einrichtungsassistent
    start.bat stop       Verbund anhalten (Index und Einstellungen bleiben)
    start.bat status
    start.bat restart
    start.bat setup      Assistent erzwingen, auch wo eine lokale Installation liegt
    start.bat lan        auch vom Handy im Heimnetz erreichbar machen, mit Passwort
    start.bat lan-aus    wieder nur auf diesem Rechner
    start.bat zurueck    nach einem Update zur vorigen Fassung, bis "aktuell"
    start.bat aktuell    wieder die neueste Fassung

Was dieses Skript tut, und warum es das tut:

1. Docker pruefen und im Klartext sagen, was fehlt.
2. .env anlegen (freie Ports, gemessener Grafikspeicher).
3. docker-compose.override.yml erzeugen: alle festen Laufwerke *lesend*
   unter /host/<laufwerk>, die gewaehlten Fotoordner (data/sources.txt)
   zusaetzlich *beschreibbar* am selben Pfad. Nur dort darf PhotoVault
   schreiben -- Papierkorb, Verschieben, exif_repair --, und nirgends sonst.
   Die Grenze zieht Docker, nicht der Code.
4. Verbund hochfahren, Browser auf die Einrichtung.
5. Zweite Phase: sobald im Browser die Ordner gewaehlt sind, die Override
   mit den beschreibbaren Mounts neu schreiben und den Container neu
   erstellen. Der Nutzer tippt dafuer nichts; die Seite wartet.

Pfade, Ordner und Modelle stehen nicht in diesem Skript -- .env, data/ und
die Override-Datei sind die Ablage, alle drei nicht im Git.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Action = "start",
    # Nur fuer Tests: Override-Text fuer diese Quellenliste erzeugen (in
    # -OutFile, UTF-8 ohne BOM wie im echten Lauf), nichts starten.
    [string]$EmitOverride,
    [string]$OutFile,
    [string[]]$Drives
)

$ErrorActionPreference = "Continue"
$Repo = Split-Path -Parent $MyInvocation.MyCommand.Path
# -LiteralPath: "photovault [neu]" waere sonst ein Suchmuster.
Set-Location -LiteralPath $Repo

$EnvFile = Join-Path $Repo ".env"
$DataDir = Join-Path $Repo "data"
$SourcesFile = Join-Path $DataDir "sources.txt"
$OverrideFile = Join-Path $Repo "docker-compose.override.yml"
#: Netzwerkfreigaben als CIFS-Volumes -- schreibt der Server (ingest/nas.py),
#: weil er Zugangsdaten und Quellen kennt. Hier nur in COMPOSE_FILE eintragen.
$NasFile = Join-Path $DataDir "nas-volumes.yml"

function Say($m) { Write-Host "  $m" }
function Ok($m) { Write-Host "  * $m" }
function Warn($m) { Write-Host "  ! $m" }
function Bad($m) { Write-Host "  x $m" }

# --------------------------------------------------------------------------
# .env
# --------------------------------------------------------------------------

function Read-EnvFile {
    $map = [ordered]@{}
    if (-not (Test-Path -LiteralPath $EnvFile)) { return $map }
    foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith("#")) { continue }
        $eq = $t.IndexOf("=")
        if ($eq -lt 1) { continue }
        $map[$t.Substring(0, $eq).Trim()] = $t.Substring($eq + 1).Trim()
    }
    return $map
}

function Set-EnvValue([string]$Key, [string]$Value) {
    # Eine Zeile ersetzen oder anhaengen -- Kommentare und andere Zeilen bleiben.
    $lines = @()
    if (Test-Path -LiteralPath $EnvFile) { $lines = @(Get-Content -LiteralPath $EnvFile -Encoding UTF8) }
    $done = $false
    $out = foreach ($line in $lines) {
        if ($line -match "^\s*$([regex]::Escape($Key))\s*=") { $done = $true; "$Key=$Value" } else { $line }
    }
    if (-not $done) { $out = @($out) + "$Key=$Value" }
    # UTF-8 ohne BOM, wie Compose es liest. Mit `ascii` (bis 31.12.2026) wurde aus
    # einem Umlaut in PHOTOVAULT_UPLOAD_DIR bei jedem Start ein "?".
    [System.IO.File]::WriteAllLines($EnvFile, [string[]]@($out), [System.Text.UTF8Encoding]::new($false))
}

function Test-PortFree([int]$Port) {
    # Erst fragen, ob jemand antwortet: Ports, die Docker veroeffentlicht, haengen
    # unter Windows an [::], und daneben gelingt ein Bind auf 127.0.0.1. Der Port
    # galt dann als frei, und `compose up` scheiterte an "port is already allocated".
    $c = [System.Net.Sockets.TcpClient]::new()
    try { if ($c.ConnectAsync("127.0.0.1", $Port).Wait(300) -and $c.Connected) { return $false } }
    catch { Write-Verbose "Port $Port antwortet nicht" }
    finally { $c.Dispose() }
    try {
        $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
        $l.Start(); $l.Stop(); return $true
    } catch { return $false }
}

function Get-FreePort([int]$From) {
    for ($p = $From; $p -lt $From + 50; $p++) { if (Test-PortFree $p) { return $p } }
    return $From
}

function Test-OwnPort([int]$Port) {
    # Unser eigener Container darf den Port natuerlich haben.
    return [bool](& docker ps -q --filter "label=com.docker.compose.project=photovault" --filter "publish=$Port" 2>$null)
}

function Repair-Port([string]$Key, [int]$Default, [string]$What) {
    # Die Ports stehen seit dem ersten Start in der .env. Belegt spaeter ein anderes
    # Programm einen (ein eigenes Ollama etwa nimmt 11434), startete der Verbund nicht mehr.
    $old = $Default
    $stored = (Read-EnvFile)[$Key]
    if ($stored) { $old = [int]$stored }
    if ((Test-OwnPort $old) -or (Test-PortFree $old)) { return }
    $new = Get-FreePort $old
    if ($new -eq $old) { return }
    Set-EnvValue $Key $new
    Warn "Port $old benutzt inzwischen ein anderes Programm -- $What nimmt jetzt $new."
}

function Get-VramMb {
    # nvidia-smi liegt bei jedem NVIDIA-Treiber; ohne Karte gibt es den Befehl nicht.
    $cmd = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { return 0 }
    try {
        $raw = & $cmd.Source --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1
        $n = 0
        if ([int]::TryParse(("$raw").Trim(), [ref]$n)) { return $n }
    } catch {}
    return 0
}

#: Ab diesem Treiber gibt es CUDA 13 -- die cuda-Variante des Images ist
#: dagegen gebaut (torch cu130, onnxruntime-gpu). Aelter: CPU-Variante.
$MinDriver = 580

function Get-DriverMajor {
    $cmd = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { return 0 }
    try {
        $raw = & $cmd.Source --query-gpu=driver_version --format=csv,noheader 2>$null | Select-Object -First 1
        $n = 0
        if ([int]::TryParse((("$raw").Trim() -split "\.")[0], [ref]$n)) { return $n }
    } catch {}
    return 0
}

# --------------------------------------------------------------------------
# Laufwerke und Override
# --------------------------------------------------------------------------

function Get-FixedDrives {
    # Nur feste Platten (DriveType 3). Netzlaufwerke (4) mountet Docker Desktop
    # nicht zuverlaessig, Wechselmedien (2) sind beim naechsten Start weg.
    try {
        # Ohne Dateisystem heisst: gesperrt (BitLocker) oder nicht formatiert. Eines davon
        # in der Liste, und Docker startet gar nichts.
        return @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" -ErrorAction Stop |
            Where-Object { $_.FileSystem } |
            ForEach-Object { $_.DeviceID.Substring(0, 1).ToUpper() } | Sort-Object)
    } catch {
        return @(Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Z]:\\$' } |
            ForEach-Object { $_.Name.ToUpper() } | Sort-Object)
    }
}

function Get-ChosenHostPaths([string]$File) {
    <#
    Aktive Quellen aus data/sources.txt als Windows-Pfade.
    /host/d/Fotos/Alben  ->  D:/Fotos/Alben
    Ausschluesse (fuehrendes -) und stillgelegte Zeilen (#) zaehlen nicht:
    ein Ausschluss braucht keinen Schreibzugriff, und was still ist, ist still.
    #>
    $out = @()
    if (-not (Test-Path -LiteralPath $File)) { return $out }
    foreach ($line in Get-Content -LiteralPath $File -Encoding UTF8) {
        $t = ($line -split "#", 2)[0].Trim()
        if (-not $t -or $t.StartsWith("-")) { continue }
        if ($t -match '^/host/([A-Za-z])(/(.*))?$') {
            $letter = $Matches[1].ToUpper()
            $rest = if ($Matches[3]) { $Matches[3].TrimEnd("/") } else { "" }
            if (-not $rest) { continue }   # ein ganzes Laufwerk beschreibbar: nein
            $out += [pscustomobject]@{ Host = "$($letter):/$rest"; Target = "/host/$($letter.ToLower())/$rest" }
        }
    }
    return $out
}

function New-OverrideText([string[]]$DriveLetters, $Chosen, [bool]$Gpu = $false, [bool]$ApiGpu = $Gpu, [string]$LanPort = "") {
    $sb = [System.Text.StringBuilder]::new()
    [void]$sb.AppendLine("# Von start.ps1 erzeugt -- bei jedem Start neu. Nicht von Hand aendern.")
    [void]$sb.AppendLine("# Laufwerke lesend unter /host/<laufwerk>; die gewaehlten Fotoordner aus")
    [void]$sb.AppendLine("# data/sources.txt zusaetzlich beschreibbar am selben Pfad.")
    [void]$sb.AppendLine("services:")
    if ($Gpu) {
        # Nur mit gemessener NVIDIA-Karte: ohne sie liesse die Reservierung
        # den ganzen Verbund nicht starten ("could not select device driver").
        # Beide bekommen sie: Ollama fuer die Beschreibungen, die API fuer
        # Gesichter und CLIP (Image-Variante `cuda`, ~10x beim Einlesen).
        [void]$sb.AppendLine("  ollama:")
        [void]$sb.AppendLine("    deploy:")
        [void]$sb.AppendLine("      resources:")
        [void]$sb.AppendLine("        reservations:")
        [void]$sb.AppendLine("          devices:")
        [void]$sb.AppendLine("            - driver: nvidia")
        [void]$sb.AppendLine("              count: all")
        [void]$sb.AppendLine("              capabilities: [gpu]")
    }
    [void]$sb.AppendLine("  api:")
    if ($ApiGpu) {
        [void]$sb.AppendLine("    deploy:")
        [void]$sb.AppendLine("      resources:")
        [void]$sb.AppendLine("        reservations:")
        [void]$sb.AppendLine("          devices:")
        [void]$sb.AppendLine("            - driver: nvidia")
        [void]$sb.AppendLine("              count: all")
        [void]$sb.AppendLine("              capabilities: [gpu]")
    }
    if ($LanPort) {
        # Der zweite Eingang, mit Anmeldung (api/heimnetz.py). Nur IPv4: ueber
        # IPv6 waere der Rechner in vielen Netzen auch von aussen anzusprechen.
        [void]$sb.AppendLine("    environment:")
        [void]$sb.AppendLine("      PHOTOVAULT_LAN_PORT: `"$LanPort`"")
        [void]$sb.AppendLine("    ports:")
        [void]$sb.AppendLine("      - `"0.0.0.0:$($LanPort):8001`"")
    }
    [void]$sb.AppendLine("    volumes:")
    foreach ($d in $DriveLetters) {
        [void]$sb.AppendLine("      - type: bind")
        [void]$sb.AppendLine("        source: `"$($d.ToUpper()):/`"")
        [void]$sb.AppendLine("        target: /host/$($d.ToLower())")
        [void]$sb.AppendLine("        read_only: true")
    }
    foreach ($c in @($Chosen)) {
        if (-not $c) { continue }
        [void]$sb.AppendLine("      - type: bind")
        # `$` ist in Compose-Dateien eine Variable; `$$` meint das Zeichen.
        [void]$sb.AppendLine("        source: `"$($c.Host.Replace('$', '$$'))`"")
        [void]$sb.AppendLine("        target: $($c.Target.Replace('$', '$$'))")
    }
    return $sb.ToString()
}

function Write-Override([bool]$Gpu = $false, [bool]$ApiGpu = $Gpu) {
    $drives = Get-FixedDrives
    $chosen = @(Get-ChosenHostPaths $SourcesFile | Where-Object { Test-Path -LiteralPath $_.Host })
    $text = New-OverrideText $drives $chosen $Gpu $ApiGpu $script:LanPort
    # UTF-8 ohne BOM: Ordnernamen mit Umlauten muessen so ankommen, wie sie
    # heissen, und ein BOM am Dateianfang mag nicht jeder YAML-Leser.
    [System.IO.File]::WriteAllText($OverrideFile, $text, [System.Text.UTF8Encoding]::new($false))
    return $chosen
}

# --------------------------------------------------------------------------
# Docker
# --------------------------------------------------------------------------

function Test-Docker {
    $cmd = Get-Command docker.exe -ErrorAction SilentlyContinue
    if (-not $cmd) {
        Bad "Docker ist nicht installiert."
        Say ""
        Say "Docker Desktop laden und installieren, Rechner neu starten, Docker Desktop"
        Say "oeffnen und warten, bis das Wal-Symbol unten links ruhig steht:"
        Say "https://www.docker.com/products/docker-desktop/"
        return $false
    }
    & docker version *> $null
    if ($LASTEXITCODE -eq 0) { return $true }
    Bad "Docker laeuft nicht."
    Say ""
    Say "Docker Desktop starten und warten, bis das Wal-Symbol ruhig steht. Dann"
    Say "start.bat erneut. Startet Docker Desktop selbst nicht, sind es fast immer:"
    Say "  - Virtualisierung im BIOS aus (bei AMD 'SVM Mode', bei Intel 'VT-x')"
    Say "  - WSL 2 fehlt: in einer Eingabeaufforderung 'wsl --update' ausfuehren"
    try {
        $v = (Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1).VirtualizationFirmwareEnabled
        if ($v -eq $false) { Warn "Gemessen: Virtualisierung ist im BIOS AUS. Das ist die Ursache." }
        elseif ($v -eq $true) { Ok "Gemessen: Virtualisierung ist im BIOS an." }
    } catch {}
    return $false
}

function Compose { & docker compose @args }

function Test-DockerGpu {
    <#
    Sieht Docker die Karte? Unter Docker Desktop kommt sie ueber die
    WSL2-GPU-Durchreichung des NVIDIA-Treibers -- ohne Eintrag in einer
    .wslconfig, ohne Toolkit. Wenn das fehlschlaegt (Hyper-V-Backend statt
    WSL 2, alter Treiber, altes WSL), scheiterte sonst erst `compose up` mit
    "could not select device driver nvidia" -- fuer den Nutzer ein Raetsel.
    Deshalb vorher messen, mit dem Basis-Image, das ohnehin gebraucht wird.
    #>
    $out = & docker run --rm --gpus all python:3.11-slim nvidia-smi -L 2>&1
    if ($LASTEXITCODE -eq 0 -and "$out" -match "GPU 0") { return $true }
    Warn "Docker sieht die Grafikkarte nicht -- alles rechnet der Prozessor. Meist hilft:"
    Say "  - Docker Desktop -> Settings -> General: 'Use the WSL 2 based engine' an"
    Say "  - NVIDIA-Treiber aktualisieren (ab 580), dann 'wsl --update' und Neustart"
    Say ("  Docker sagte: " + (("$out" -split "`n")[-1]).Trim())
    return $false
}

function Wait-Api([string]$Url, [int]$Seconds, [string]$Note) {
    $t0 = Get-Date
    $shown = $false
    while (((Get-Date) - $t0).TotalSeconds -lt $Seconds) {
        try {
            $r = Invoke-WebRequest -UseBasicParsing -Uri "$Url/api/health" -TimeoutSec 3 -ErrorAction Stop
            if ($r.StatusCode -eq 200) { Write-Host ""; return $true }
        } catch {}
        if (-not $shown -and ((Get-Date) - $t0).TotalSeconds -gt 25 -and $Note) { Write-Host ""; Say $Note; $shown = $true }
        Write-Host -NoNewline "."
        Start-Sleep -Seconds 2
    }
    Write-Host ""
    return $false
}

function Get-SetupStep([string]$Url) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "$Url/api/setup/state" -TimeoutSec 5 -ErrorAction Stop
        $j = $r.Content | ConvertFrom-Json
        return "$($j.setup.step)"
    } catch { return "" }
}

# --------------------------------------------------------------------------
# Lokale Installation? (Entwicklungsmaschine)
# --------------------------------------------------------------------------

function Test-WslDistro {
    # Eine eigene Linux-Installation, nicht die von Docker Desktop. Aus der Registry,
    # denn ohne WSL fragt wsl.exe "Beliebige Taste zum Installieren" und wartet eine
    # Minute -- unsichtbar, weil die Ausgabe hier verworfen wird.
    param([string]$Key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss")
    if (-not (Test-Path -LiteralPath $Key)) { return $false }
    $names = @(Get-ChildItem -LiteralPath $Key | ForEach-Object { $_.GetValue("DistributionName") })
    return [bool]($names | Where-Object { $_ -and $_ -notlike "docker-desktop*" })
}

function Test-LocalInstall {
    $rt = Join-Path $env:USERPROFILE ".config\photovault\runtime"
    if ((Test-Path -LiteralPath $rt) -and (Select-String -Path $rt -Pattern '^RUNTIME=local' -Quiet)) { return $true }
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if ($wsl -and (Test-WslDistro)) {
        & wsl.exe -e bash -lc "test -x ~/.venvs/photovault/bin/python" *> $null
        if ($LASTEXITCODE -eq 0) { return $true }
    }
    return $false
}

# --------------------------------------------------------------------------
# Ablauf
# --------------------------------------------------------------------------

if ($EmitOverride) {
    # Testmodus: Override fuer diese Quellenliste erzeugen, sonst nichts.
    # `-Drives C,D` kommt von einer fremden Shell als ein String an.
    $letters = if ($Drives) { @($Drives -split ",") } else { Get-FixedDrives }
    $chosen = @(Get-ChosenHostPaths $EmitOverride)
    $text = New-OverrideText $letters $chosen ([bool]$env:PHOTOVAULT_TEST_GPU) -LanPort "$env:PHOTOVAULT_TEST_LAN"
    if ($OutFile) { [System.IO.File]::WriteAllText($OutFile, $text, [System.Text.UTF8Encoding]::new($false)) }
    else { Write-Output $text }
    exit 0
}

$force = $false
if ($Action -in @("setup", "--docker")) { $force = $true; $Action = "start" }

if (-not $force -and (Test-Path -LiteralPath (Join-Path $Repo "start-local.bat")) -and (Test-LocalInstall)) {
    # Nicht den Docker-Wizard neben die lokale Installation stellen: zwei
    # Indizes, die auf verschiedene Pfade zeigen.
    & (Join-Path $Repo "start-local.bat") $Action
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "  PhotoVault"
Write-Host "  =========="
Write-Host ""

if ($Action -eq "stop") { Compose down; exit $LASTEXITCODE }
if ($Action -eq "status") { Compose ps; exit $LASTEXITCODE }
if ($Action -notin @("start", "restart", "lan", "lan-aus", "zurueck", "aktuell")) { Bad "Unbekannt: $Action (start, stop, status, restart, setup, lan, lan-aus, zurueck, aktuell)"; exit 2 }

if (-not (Test-Docker)) { exit 1 }

# --- .env: Ports beim ersten Mal, Grafikspeicher bei jedem Start ----------
$envMap = Read-EnvFile
if (-not (Test-Path -LiteralPath $EnvFile)) {
    $api = Get-FreePort 8000
    $qd = Get-FreePort 6333
    $ol = Get-FreePort 11434
    Set-Content -LiteralPath $EnvFile -Value @(
        "# Von start.bat angelegt. Ports frei gewaehlt; Fotoordner stehen in data/sources.txt.",
        "API_PORT=$api",
        "QDRANT_PORT=$qd",
        "OLLAMA_PORT=$ol",
        "# Ollama aus dem Buendel. Eigenes Ollama? Zeile leeren (COMPOSE_PROFILES=) und",
        "# im Wizard die Adresse eintragen, z.B. http://host.docker.internal:11434.",
        "COMPOSE_PROFILES=ollama",
        "# 0 = NVIDIA-Karte nicht benutzen, auch wenn eine da ist (nur Prozessor).",
        "PHOTOVAULT_GPU=1",
        "GPU_VRAM_MB=0"
    ) -Encoding ascii
    if ($ol -ne 11434) { Say "Port 11434 ist belegt -- laeuft hier schon ein Ollama? Das Buendel nimmt $ol; im Wizard laesst sich auch das eigene eintragen." }
    if ($api -ne 8000 -or $qd -ne 6333) { Warn "Port 8000 oder 6333 war belegt -- PhotoVault nimmt $api / $qd." }
    $envMap = Read-EnvFile
}
Repair-Port "API_PORT" 8000 "PhotoVault (die Adresse im Browser)"
Repair-Port "QDRANT_PORT" 6333 "die Datenbank"
if ($envMap["COMPOSE_PROFILES"] -match "ollama") { Repair-Port "OLLAMA_PORT" 11434 "das mitgelieferte Ollama" }
$envMap = Read-EnvFile
$vram = Get-VramMb
# Die Karte benutzen, wenn eine da ist und der Treiber CUDA 13 kann -- es sei
# denn, die .env sagt nein. Ollama bekommt sie in jedem Fall, das eigene
# Image nur mit passendem Treiber.
$driver = Get-DriverMajor
$wantGpu = ($vram -gt 0) -and ($envMap["PHOTOVAULT_GPU"] -ne "0")
# Die Karte muss auch in Docker ankommen -- gemessen, nicht angenommen.
if ($wantGpu -and -not (Test-DockerGpu)) { $wantGpu = $false; $vram = 0 }
# Erst jetzt eintragen: der Wizard empfiehlt danach das Modell. Ohne nutzbare
# Karte muss dort 0 stehen, sonst raet er zum 27B-Modell auf dem Prozessor.
Set-EnvValue "GPU_VRAM_MB" $(if ($wantGpu) { $vram } else { 0 })
$useGpu = $wantGpu -and ($driver -ge $MinDriver)
if ($useGpu) {
    Set-EnvValue "PHOTOVAULT_IMAGE_TAG" "cuda"
    Set-EnvValue "TORCH_INDEX" "https://download.pytorch.org/whl/cu130"
    Set-EnvValue "ORT_PACKAGE" "onnxruntime-gpu"
    Ok "Grafikkarte: $([math]::Round($vram / 1024)) GB Speicher, Treiber $driver -- Beschreibungen, Gesichter und CLIP rechnen darauf."
} else {
    Set-EnvValue "PHOTOVAULT_IMAGE_TAG" "latest"
    Set-EnvValue "TORCH_INDEX" "https://download.pytorch.org/whl/cpu"
    Set-EnvValue "ORT_PACKAGE" "onnxruntime"
    if ($vram -gt 0 -and $envMap["PHOTOVAULT_GPU"] -eq "0") { Say "Grafikkarte gefunden, aber PHOTOVAULT_GPU=0 -- Gesichter und CLIP rechnet der Prozessor." }
    elseif ($vram -gt 0) { Warn "Grafikkarte gefunden, aber Treiber $driver ist aelter als $MinDriver (CUDA 13) -- Gesichter und CLIP rechnet der Prozessor. NVIDIA-Treiber aktualisieren, dann start.bat erneut." }
    else { Say "Keine NVIDIA-Grafikkarte gefunden -- alles rechnet der Prozessor." }
}

# --- Zur vorigen Fassung zurueck, und wieder nach vorn -----------------------
$ImageRepo = "ghcr.io/crack666/photovault"
if ($Action -eq "zurueck") {
    & docker image inspect "$($ImageRepo):vorher" *> $null
    if ($LASTEXITCODE -ne 0) { Bad "Keine vorige Fassung da. Es gibt sie erst nach dem naechsten Update."; exit 1 }
    Set-EnvValue "PHOTOVAULT_FASSUNG" "vorher"
}
if ($Action -eq "aktuell") { Set-EnvValue "PHOTOVAULT_FASSUNG" "" }
$envMap = Read-EnvFile
$pinned = $envMap["PHOTOVAULT_FASSUNG"] -eq "vorher"
if ($pinned) { Set-EnvValue "PHOTOVAULT_IMAGE_TAG" "vorher" }

$port = if ($envMap["API_PORT"]) { [int]$envMap["API_PORT"] } else { 8000 }
$url = "http://localhost:$port"
# Fuer die Abfragen des Skripts: Docker lauscht nur auf 127.0.0.1, und `localhost`
# probiert unter Windows erst ::1, was je Anfrage rund zwei Sekunden kostet.
$poll = "http://127.0.0.1:$port"

# --- Heimnetz: aus, solange es niemand einschaltet --------------------------
if ($Action -eq "lan") {
    Set-EnvValue "PHOTOVAULT_LAN" "1"
    if (-not $envMap["PHOTOVAULT_LAN_PORT"]) { Set-EnvValue "PHOTOVAULT_LAN_PORT" (Get-FreePort 8044) }
}
if ($Action -eq "lan-aus") { Set-EnvValue "PHOTOVAULT_LAN" "0" }
$envMap = Read-EnvFile
if ($envMap["PHOTOVAULT_LAN"] -eq "1") {
    Repair-Port "PHOTOVAULT_LAN_PORT" 8044 "die Adresse fuers Handy"
    $envMap = Read-EnvFile
}
$script:LanPort = ""
if ($envMap["PHOTOVAULT_LAN"] -eq "1") { $script:LanPort = if ($envMap["PHOTOVAULT_LAN_PORT"]) { $envMap["PHOTOVAULT_LAN_PORT"] } else { "8044" } }

function Write-LanAddress {
    # Aus dem Container ist die Adresse dieses Rechners nicht zu sehen; die Seite
    # /heimnetz zeigt, was hier gemessen wird. Nur Netze mit Router: die
    # virtuellen Adapter von Docker und WSL haben keinen.
    $ips = @()
    try {
        $ips = @(Get-NetIPConfiguration -ErrorAction Stop | Where-Object { $_.IPv4DefaultGateway } |
            ForEach-Object { $_.IPv4Address.IPAddress })
    } catch { Warn "Adresse dieses Rechners nicht messbar: $($_.Exception.Message)" }
    [System.IO.File]::WriteAllText((Join-Path $DataDir "heimnetz-adressen.txt"), ($ips -join "`n"))
}

function Set-ComposeFiles([bool]$WithNas = $true) {
    # Compose fuehrt beliebig viele Dateien zusammen; Trenner unter Windows ist ';'.
    $files = @("docker-compose.yml", "docker-compose.override.yml")
    if ($WithNas -and (Test-Path -LiteralPath $NasFile)) { $files += "data/nas-volumes.yml" }
    Set-EnvValue "COMPOSE_FILE" ($files -join ";")
    Set-EnvValue "COMPOSE_PATH_SEPARATOR" ";"
}

function Start-Verbund([string[]]$More = @()) {
    <#
    Hochfahren; laesst sich eine Freigabe nicht einbinden (NAS aus, Passwort
    falsch), dann ohne sie. Docker startet den Container sonst gar nicht
    (gemessen 31.12.2026), und ohne die Seite liesse sich auch das Passwort
    nicht berichtigen: PhotoVault waere nach einem Tippfehler fuer immer zu.
    #>
    Compose up -d @More | Out-Host
    if ($LASTEXITCODE -eq 0) { return $true }
    if (-not ((Test-Path -LiteralPath $NasFile) -and (Select-String -LiteralPath $NasFile -Pattern "type: cifs" -Quiet))) { return $false }
    Warn "So startet es nicht. Neuer Versuch ohne die Netzwerkfreigaben ..."
    Set-ComposeFiles $false
    Compose up -d @More | Out-Host
    if ($LASTEXITCODE -eq 0) {
        Warn "Die Netzwerkfreigabe laesst sich nicht einbinden, PhotoVault laeuft ohne sie."
        Say "NAS an und im selben Netz? Dann start.bat noch einmal. Adresse, Benutzer oder"
        Say "Passwort falsch: im Browser unter /setup neu eintragen. Fotos und Namen bleiben."
        return $true
    }
    Set-ComposeFiles
    return $false
}

# --- Laufwerke und gewaehlte Ordner -----------------------------------------
[void][System.IO.Directory]::CreateDirectory($DataDir)
if ($script:LanPort) { Write-LanAddress }
Set-ComposeFiles
# Ollama darf die Karte auch mit aelterem Treiber nutzen; die API nur mit CUDA 13.
# @(): bei genau einem Ordner gibt PowerShell ein einzelnes Objekt zurueck, und das
# hat in 5.1 kein `.Count` -- das Skript meldete "keine Ordner" und band nichts ein.
$chosen = @(Write-Override $wantGpu $useGpu)
$drives = Get-FixedDrives
Ok ("Laufwerke lesend: " + (($drives | ForEach-Object { "$($_):" }) -join " "))
if ($chosen.Count) { Ok ("Beschreibbar: " + (($chosen | ForEach-Object { $_.Host }) -join ", ")) }

# --- Hochfahren -------------------------------------------------------------
if ($Action -eq "restart") { Compose down }
# Erst holen, sonst bauen -- und zwar *vor* `up`: mit `image:` und `build:`
# zugleich versucht `compose up` ein fehlendes Image zu ziehen und bricht
# ab, wenn die Registry "denied" sagt (gemessen beim ersten Fremden, als
# das Paket auf GHCR noch nicht oeffentlich war). Ist das Image nach dem Bau
# lokal da, zieht `up` nichts mehr.
# Die Ausgabe bleibt sichtbar: beim ersten Mal ist das 1 GB (mit NVIDIA-Karte 4 GB),
# und bis 25.12.2026 stand dabei minutenlang nur eine Zeile da.
function Update-Image {
    $image = Compose config --images api 2>$null | Where-Object { $_ -match 'photovault' } | Select-Object -First 1
    $before = & docker image inspect -f '{{.Id}}' $image 2>$null
    if ($before) {
        & docker tag $image "$($ImageRepo):zuletzt"
        Say "Suche nach einer neuen Fassung ..."
    } else { Say ("Lade PhotoVault herunter, rund " + $(if ($useGpu) { "4 GB" } else { "1 GB" }) + ". Das dauert ein paar Minuten ...") }
    Compose pull api | Out-Host
    # Beim ersten Mal nicht am ersten Aussetzer aufgeben: Geladenes behaelt Docker, und
    # der Ausweg waere ein Bau, der noch viel mehr laedt.
    for ($n = 1; $n -le 2 -and $LASTEXITCODE -ne 0 -and -not $before; $n++) {
        Say "Download unterbrochen, neuer Versuch ..."
        Start-Sleep -Seconds 3
        Compose pull api | Out-Host
    }
    if ($LASTEXITCODE -ne 0 -and $before) {
        Warn "Keine Verbindung zum Download -- PhotoVault startet mit der vorhandenen Fassung."
    } elseif ($LASTEXITCODE -ne 0) {
        Say "Kein fertiges Image erreichbar -- baue selbst. Beim ersten Mal 5-15 Minuten, je nach Leitung."
        Compose build api | Out-Host
        if ($LASTEXITCODE -ne 0) { Bad "Bau fehlgeschlagen. Die Meldung oben sagt meist, warum."; exit 1 }
    }
    if (-not $before) { return }
    # Die abgeloeste Fassung aufheben, damit `start.bat zurueck` sie findet.
    $after = & docker image inspect -f '{{.Id}}' $image 2>$null
    if ($after -ne $before) {
        & docker tag "$($ImageRepo):zuletzt" "$($ImageRepo):vorher"
        Ok "Neue Fassung geladen. Klemmt etwas: start.bat zurueck"
    }
    & docker rmi "$($ImageRepo):zuletzt" *> $null
}
if ($pinned) { Warn "Vorige Fassung, ohne Updates. Wieder die neueste: start.bat aktuell" } else { Update-Image }
# Wechselt die Qdrant-Fassung, zieht Qdrant seinen Speicher beim Start um --
# ohne Weg zurueck. Deshalb vorher das Volume kopieren; klappt das nicht,
# bleibt die alte Fassung, statt ohne Sicherung umzuziehen.
function Save-Qdrant {
    $cid = Compose ps -aq qdrant 2>$null | Select-Object -First 1
    if (-not $cid) { return }
    $have = & docker inspect -f '{{.Config.Image}}' $cid 2>$null
    $want = Compose config --images qdrant 2>$null | Where-Object { $_ -match 'qdrant' } | Select-Object -First 1
    if (-not $have -or -not $want -or $have -eq $want) { return }
    Say "Neue Fassung der Datenbank -- sichere den Index vorher ..."
    Compose stop api qdrant *> $null
    & docker run --rm --entrypoint sh -v photovault_qdrant_data:/von:ro -v photovault_qdrant_sicherung:/nach $have -c 'rm -rf /nach/..?* /nach/* && cp -a /von/. /nach/' *> $null
    if ($LASTEXITCODE -eq 0) {
        Ok "Gesichert (Docker-Volume photovault_qdrant_sicherung)"
    } else {
        Bad "Sicherung fehlgeschlagen (Platte voll?) -- die Datenbank bleibt auf der alten Fassung."
        Say "Platz schaffen und noch einmal starten; die neue PhotoVault-Fassung passt womoeglich nicht zur alten Datenbank."
        $env:QDRANT_IMAGE = $have
    }
}
Save-Qdrant
Say "Starte ..."
if (-not (Start-Verbund @("--no-build"))) {
    Bad "Start fehlgeschlagen. Die Meldung oben sagt meist, warum."
    Say "Brach ein Download ab? start.bat noch einmal: Geladenes bleibt, es geht dort weiter."
    exit 1
}
Write-Host -NoNewline "  Warte, bis PhotoVault bereit ist "
if (-not (Wait-Api $poll 900 "Der erste Start dauert etwas laenger.")) {
    Bad "PhotoVault antwortet nicht auf $url. Protokoll: docker compose logs api"
    exit 1
}
Ok "Laeuft: $url"
$page = $url
if ($script:LanPort) {
    Ok "Heimnetz: an, Port $($script:LanPort), nur mit Passwort. Adresse und QR-Code fuers Handy: $url/heimnetz"
    if ($Action -eq "lan") { $page = "$url/heimnetz" }
} else {
    Say "Nur an diesem Rechner erreichbar. Auch vom Handy im Heimnetz, mit Passwort: start.bat lan"
}
Start-Process $page | Out-Null

# --- Zweite Phase: nach der Ordnerwahl beschreibbar einbinden --------------
$step = Get-SetupStep $poll
if ($step -in @("sources-done", "done")) {
    Say "Eingerichtet. Dieses Fenster kann zu."
    exit 0
}
Write-Host ""
Say "Im Browser geht es weiter: Ordner waehlen. Dieses Fenster wartet darauf"
Say "und bindet die gewaehlten Ordner dann beschreibbar ein -- bitte offen lassen."
$t0 = Get-Date
while (((Get-Date) - $t0).TotalMinutes -lt 120) {
    Start-Sleep -Seconds 3
    $step = Get-SetupStep $poll
    if ($step -in @("sources-done", "done")) { break }
    if ($step -eq "nas-added") {
        # Eine Freigabe wurde eingetragen: die Volume-Datei des Servers
        # aufnehmen und den Container neu erstellen. Die Seite setzt den
        # Schritt danach zurueck; solange er steht, nicht noch einmal starten.
        Ok "Freigabe einbinden ..."
        Set-ComposeFiles
        if (-not (Start-Verbund)) { Bad "Start fehlgeschlagen. Die Meldung oben sagt meist, warum."; exit 1 }
        Write-Host -NoNewline "  Warte, bis PhotoVault wieder da ist "
        if (-not (Wait-Api $poll 300 "")) { Bad "PhotoVault kommt nicht hoch. Protokoll: docker compose logs api"; exit 1 }
        $t1 = Get-Date
        while ((Get-SetupStep $poll) -eq "nas-added" -and ((Get-Date) - $t1).TotalMinutes -lt 5) { Start-Sleep -Seconds 2 }
    }
}
if ($step -notin @("sources-done", "done")) {
    Warn "Zwei Stunden ohne Ordnerwahl -- beim naechsten start.bat werden gewaehlte Ordner beschreibbar."
    exit 0
}
$chosen = @(Write-Override $wantGpu $useGpu)
Set-ComposeFiles
if ($chosen.Count) { Ok ("Beschreibbar einbinden: " + (($chosen | ForEach-Object { $_.Host }) -join ", ")) }
elseif (Test-Path -LiteralPath $NasFile) { Ok "Beschreibbar einbinden: gewaehlte Ordner auf Freigaben (data/nas-volumes.yml)" }
else {
    Warn "Keine Ordner in data/sources.txt gefunden, die auf ein Laufwerk oder eine Freigabe zeigen -- nichts einzubinden."
    exit 0
}
if (-not (Start-Verbund)) { Bad "Start fehlgeschlagen. Die Meldung oben sagt meist, warum."; exit 1 }
Write-Host -NoNewline "  Warte, bis PhotoVault wieder da ist "
if (-not (Wait-Api $poll 300 "")) {
    Bad "PhotoVault kommt nach dem Neustart nicht hoch. Protokoll: docker compose logs api"
    exit 1
}
Ok "Fertig -- weiter im Browser. Dieses Fenster kann zu."
exit 0
