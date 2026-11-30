# Store an AI API key in invoice-agent\.env without it appearing on screen or in shell history.
# Run:  powershell -ExecutionPolicy Bypass -File scripts\set_api_key.ps1
#   Gemini (free tier, no card): key from https://aistudio.google.com/apikey  (starts with "AIza")
#   Claude (paid credits):       key from https://platform.claude.com         (starts with "sk-ant-")
$envPath = Join-Path (Split-Path $PSScriptRoot -Parent) ".env"
$choice = Read-Host "Which provider? Type G for Gemini (free) or C for Claude"
switch -Regex ($choice.Trim()) {
    '^[Gg]' { $provider = "gemini"; $var = "GEMINI_API_KEY"; $prefix = "AIza" }
    '^[Cc]' { $provider = "claude"; $var = "ANTHROPIC_API_KEY"; $prefix = "sk-ant-" }
    default { Write-Host "Please type G or C. Nothing was changed." -ForegroundColor Red; exit 1 }
}

$secure = Read-Host "Paste your $provider API key (input is hidden - nothing will appear), then press Enter" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }

$key = ($key -replace '\s', '').Trim('"', "'")
if ($key.Length -lt 20) { Write-Host "That's too short to be an API key ($($key.Length) characters). Copy the full key and try again. Nothing was changed." -ForegroundColor Red; exit 1 }
if (-not $key.StartsWith($prefix)) { Write-Host "Note: key doesn't start with $prefix (Google/Anthropic formats change) - checking it with the provider instead..." -ForegroundColor Yellow }

# Verify the key with the provider before saving (key sent in a header, never in the URL).
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try {
    if ($provider -eq "gemini") {
        $null = Invoke-RestMethod -Uri "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1" -Headers @{ "x-goog-api-key" = $key } -TimeoutSec 20
    } else {
        $null = Invoke-RestMethod -Uri "https://api.anthropic.com/v1/models?limit=1" -Headers @{ "x-api-key" = $key; "anthropic-version" = "2023-06-01" } -TimeoutSec 20
    }
    Write-Host "Key verified with $provider." -ForegroundColor Green
} catch {
    $code = $null
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    if ($code -in 400, 401, 403) {
        Write-Host "$provider rejected this key (HTTP $code). Copy the key again from the provider's page (use its copy button) and retry. Nothing was changed." -ForegroundColor Red
        exit 1
    }
    Write-Host "Couldn't reach $provider to verify (HTTP $code / $($_.Exception.Message)). Saving anyway - the app will report it if the key is wrong." -ForegroundColor Yellow
}

$lines = if (Test-Path $envPath) { [IO.File]::ReadAllLines($envPath) } else { @() }
$foundKey = $false; $foundExt = $false
$lines = $lines | ForEach-Object {
    if ($_ -match "^\s*$var\s*=") { $foundKey = $true; "$var=$key" }
    elseif ($_ -match '^\s*EXTRACTOR\s*=') { $foundExt = $true; "EXTRACTOR=$provider" }
    else { $_ }
}
if (-not $foundKey) { $lines += "$var=$key" }
if (-not $foundExt) { $lines += "EXTRACTOR=$provider" }
[IO.File]::WriteAllLines($envPath, $lines, (New-Object Text.UTF8Encoding $false))
$key = $null
Write-Host "Saved. $provider key stored in $envPath (git-ignored); EXTRACTOR=$provider." -ForegroundColor Green
