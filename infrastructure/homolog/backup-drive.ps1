# Copia as cópias de segurança do NAAP Monitor do servidor para uma pasta do OneDrive do PC.
# O OneDrive envia sozinho para a nuvem (Microsoft 365). Roda pela tarefa agendada que -Instalar cria (OPERACAO §5.3).
# Compatível com o Windows PowerShell 5.1, que é o que a tarefa agendada usa.
[CmdletBinding()]
param(
    [string]$Server = 'tinaap@192.168.15.5',
    [string]$Pasta,
    [ValidateRange(7, 3650)][int]$DiasGuardados = 90,
    [ValidateRange(1, 365)][int]$MinimoGuardados = 14,
    [switch]$Instalar
)

$ErrorActionPreference = 'Stop'
$taskName = 'NAAP Monitor - backup no OneDrive'
# Nome usado na primeira versão, que gravava no Google Drive: -Instalar remove essa tarefa se ela existir.
$oldTaskName = 'NAAP Monitor - backup no Google Drive'
if ($Server -cnotmatch '\A[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*\z') {
    throw 'Informe o servidor no formato usuario@host.'
}
if (-not $Pasta) {
    # OneDrive da empresa (Microsoft 365) primeiro; o pessoal só se não houver o da empresa.
    foreach ($root in @($env:OneDriveCommercial, $env:OneDrive)) {
        if ($root -and (Test-Path -LiteralPath $root)) { $Pasta = Join-Path $root 'NAAP-Monitor-Backups'; break }
    }
    if (-not $Pasta) {
        throw 'Não achei o OneDrive neste PC. Entre no OneDrive com a conta da NAAP ou informe -Pasta "C:\caminho\NAAP-Monitor-Backups".'
    }
}

$logDir = Join-Path $env:LOCALAPPDATA 'NAAP'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir 'backup-drive.log'
function Write-Log([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
    Write-Output $line
}

# Script que roda no servidor: lista as cópias de naap_auth.backup ou devolve uma delas em .json.gz (base64).
$remoteScript = @'
set -euo pipefail
compose="$HOME/naap-monitor-homolog/stack/compose.sh"
db() {
  "$compose" exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/secrets/postgres_password)" PGCLIENTENCODING=UTF8
    exec psql -w -X -q -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At -c "$1"' sh "$1" < /dev/null
}
case "${1:-}" in
  list)
    db "SELECT backup_id::text || ' ' || kind || ' ' || schema_version || ' '
               || to_char(created_at AT TIME ZONE 'America/Sao_Paulo', 'YYYYMMDD-HH24MI')
        FROM naap_auth.backup WHERE kind <> 'uploaded' ORDER BY created_at" ;;
  get)
    [[ "${2:-}" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]
    db "SELECT payload FROM naap_auth.backup WHERE backup_id = '$2'" | gzip -n | base64 -w0 ;;
  *) echo 'Uso: list | get <id>' >&2; exit 2 ;;
esac
'@
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remoteScript.Replace("`r", '') + "`n"))
$sshOptions = @('-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15',
    '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes', '-T')

function Invoke-Server([string[]]$Arguments) {
    # Sem aspas no comando remoto: o PowerShell 5.1 estraga aspas em argumentos de programas externos.
    $command = 'printf %s ' + $encoded + ' | base64 -d | bash -s -- ' + ($Arguments -join ' ')
    $output = & ssh @sshOptions $Server $command
    if ($LASTEXITCODE -ne 0) { throw "O servidor respondeu com erro (código $LASTEXITCODE)." }
    return $output
}

function Test-Backup([byte[]]$Bytes) {
    $memory = New-Object IO.MemoryStream (, $Bytes)
    $gzip = New-Object IO.Compression.GZipStream ($memory, [IO.Compression.CompressionMode]::Decompress)
    $reader = New-Object IO.StreamReader ($gzip, [Text.Encoding]::UTF8)
    try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
    if (-not $text.StartsWith('{') -or -not $text.TrimEnd().EndsWith('}') -or
        -not $text.Contains('"format": "naap-monitor-backup"')) {
        throw 'o arquivo veio incompleto ou fora do formato de backup'
    }
}

if ($Instalar) {
    try { Invoke-Server @('list') | Out-Null } catch {
        throw ("O PC não entrou no servidor sem senha. Configure a chave SSH (OPERACAO §5.3, passo 2) e rode de novo. " +
               "Detalhe: $($_.Exception.Message)")
    }
    $arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -Server {1} -Pasta "{2}" -DiasGuardados {3} -MinimoGuardados {4}' -f `
        $PSCommandPath, $Server, $Pasta, $DiasGuardados, $MinimoGuardados
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments
    # A cópia automática do servidor sai às 02:00; duas tentativas por dia, e se o PC estiver desligado a tarefa
    # roda assim que ele ligar.
    $triggers = @((New-ScheduledTaskTrigger -Daily -At '09:00'), (New-ScheduledTaskTrigger -Daily -At '15:00'))
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
    if (Get-ScheduledTask -TaskName $oldTaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $oldTaskName -Confirm:$false
        Write-Log "Tarefa antiga '$oldTaskName' removida."
    }
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings -Force `
        -Description 'Copia os backups do NAAP Monitor do servidor para a pasta do OneDrive.' | Out-Null
    Write-Log "Tarefa agendada '$taskName' criada (09:00 e 15:00). Pasta: $Pasta"
}

New-Item -ItemType Directory -Force -Path $Pasta | Out-Null
$copied = 0
$failed = 0
try {
    $lines = @(Invoke-Server @('list'))
} catch {
    Write-Log "Falha ao listar os backups do servidor: $($_.Exception.Message)"
    exit 1
}
foreach ($line in $lines) {
    if (-not $line) { continue }
    $parts = $line.Trim() -split ' '
    if ($parts.Count -ne 4 -or $parts[0] -notmatch '\A[0-9a-f-]{36}\z' -or $parts[1] -notmatch '\A[a-z]+\z' -or
        $parts[2] -notmatch '\A\d+\z' -or $parts[3] -notmatch '\A\d{8}-\d{4}\z') {
        Write-Log "Resposta inesperada do servidor: $line"
        exit 1
    }
    $name = 'naap-monitor-backup-{0}-v{1}-{2}-{3}.json.gz' -f $parts[3], $parts[2], $parts[1], $parts[0].Substring(0, 8)
    $target = Join-Path $Pasta $name
    if (Test-Path -LiteralPath $target) { continue }
    $temp = Join-Path $env:TEMP ('naap-backup-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $bytes = [Convert]::FromBase64String((@(Invoke-Server @('get', $parts[0])) -join ''))
        Test-Backup $bytes
        [IO.File]::WriteAllBytes($temp, $bytes)
        Move-Item -LiteralPath $temp -Destination $target
        $copied++
        Write-Log "Copiado: $name ($($bytes.Length) bytes)"
    } catch {
        $failed++
        Write-Log "Falha ao copiar $name ($($_.Exception.Message)); nova tentativa na próxima execução."
    } finally {
        if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    }
}

# Retenção: apaga da pasta os arquivos com mais de $DiasGuardados dias, mantendo sempre os $MinimoGuardados mais
# recentes. O nome começa pela data, então a ordem alfabética é a cronológica.
$removed = 0
$cutoff = (Get-Date).AddDays(-$DiasGuardados).ToString('yyyyMMdd')
$files = @(Get-ChildItem -LiteralPath $Pasta -File -Filter 'naap-monitor-backup-*.json.gz' | Sort-Object Name)
for ($i = 0; $i -lt $files.Count - $MinimoGuardados; $i++) {
    $day = $files[$i].Name.Substring(20, 8)
    if ($day -match '\A\d{8}\z' -and [string]::CompareOrdinal($day, $cutoff) -lt 0) {
        Remove-Item -LiteralPath $files[$i].FullName -Force
        $removed++
        Write-Log "Removido (mais de $DiasGuardados dias): $($files[$i].Name)"
    }
}
Write-Log ("Fim: copiados={0} falhas={1} removidos={2} na_pasta={3}" -f $copied, $failed, $removed, ($files.Count - $removed))
if ($failed -gt 0) { exit 1 }
