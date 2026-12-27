param(
    [ValidateRange(1, 65535)][int]$ControlPort = 8770,
    [ValidateRange(1, 65535)][int]$HttpsPort = 8443,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
if (-not (Get-Command tailscale -ErrorAction SilentlyContinue)) {
    throw 'Install Tailscale and sign in on this PC and your remote device first.'
}
$ultronTailStatus = (& tailscale status --json | ConvertFrom-Json)
if ($LASTEXITCODE -ne 0 -or $ultronTailStatus.BackendState -ne 'Running') {
    throw 'Sign in and connect Tailscale on this PC, then rerun this script.'
}
$ultronServeConfig = (& tailscale serve status --json | ConvertFrom-Json)
if ($LASTEXITCODE -ne 0) { throw 'Could not read existing Tailscale Serve configuration.' }
$ultronTarget = "http://127.0.0.1:$ControlPort"
$ultronExisting = @()
if ($ultronServeConfig.Web) {
    $ultronExisting = @($ultronServeConfig.Web.PSObject.Properties | Where-Object { $_.Name.EndsWith(":$HttpsPort") })
}
$ultronTcp = @()
if ($ultronServeConfig.TCP) {
    $ultronTcp = @($ultronServeConfig.TCP.PSObject.Properties | Where-Object { $_.Name -eq "$HttpsPort" })
}
if ($ultronTcp.Count -and (-not $ultronExisting.Count -or -not $ultronTcp[0].Value.HTTPS)) {
    throw "Port $HttpsPort already has another TCP service. Choose a different -HttpsPort."
}
$ultronPublic = @()
if ($ultronServeConfig.AllowFunnel) {
    $ultronPublic = @($ultronServeConfig.AllowFunnel.PSObject.Properties | Where-Object { $_.Name.EndsWith(":$HttpsPort") -and $_.Value })
}
if ($ultronPublic.Count) { throw "Port $HttpsPort has public Funnel access. Choose a separate private HTTPS port." }
foreach ($ultronEntry in $ultronExisting) {
    $ultronHandlers = @($ultronEntry.Value.Handlers.PSObject.Properties)
    if ($ultronHandlers.Count -ne 1 -or $ultronHandlers[0].Name -ne '/' -or $ultronHandlers[0].Value.Proxy -ne $ultronTarget) {
        throw "Port $HttpsPort already serves another application. Choose a different -HttpsPort."
    }
}
if ($Remove) {
    if (-not $ultronExisting.Count) { Write-Output 'No matching Ultron private route exists.'; return }
    & tailscale serve "--https=$HttpsPort" off
} else {
    & tailscale serve --bg "--https=$HttpsPort" $ultronTarget
}
if ($LASTEXITCODE -ne 0) { throw 'Tailscale Serve setup failed. Follow its setup link or run in an Administrator terminal.' }
if (-not $Remove) {
    $ultronDnsName = $ultronTailStatus.Self.DNSName.TrimEnd('.')
    Write-Output "Private Ultron dashboard: https://${ultronDnsName}:$HttpsPort/"
    Write-Output 'Start run_ultron_agent_host.bat and use its control token to log in.'
}
