# Start the Ultron tool server, wait until it is listening, then launch the voice app.
$ErrorActionPreference = "Stop"

# Always ensure working directory is the project root where 'ultron' lives
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ($scriptDir) {
    Set-Location $scriptDir
}

Write-Host "Project directory: $(Get-Location)"
$mcpPort = if ($env:ULTRON_MCP_PORT) { [int]$env:ULTRON_MCP_PORT } else { 8765 }
$env:ULTRON_MCP_PORT = "$mcpPort"
$env:MCP_URL = "http://127.0.0.1:$mcpPort/mcp/"
Write-Host "Starting Ultron tool server..."
$server = Start-Process -FilePath "uv" `
    -ArgumentList "run", "python", "-m", "ultron.mcp_server" `
    -WorkingDirectory (Get-Location) `
    -PassThru -WindowStyle Hidden

try {
    $deadline = (Get-Date).AddSeconds(30)
    do {
        Start-Sleep -Milliseconds 300
        if ($server.HasExited) { throw "Tool server exited before opening port $mcpPort." }
        $up = Test-NetConnection 127.0.0.1 -Port $mcpPort -InformationLevel Quiet -WarningAction SilentlyContinue
    } until ($up -or (Get-Date) -gt $deadline)

    if (-not $up) { throw "Tool server did not open port $mcpPort within 30s." }

    Write-Host "Tool server is up. Launching voice app (hold SPACE to talk or say 'Hey Ultron')..."
    uv run python -m ultron.main
}
finally {
    Write-Host "Shutting down tool server..."
    if ($server -and -not $server.HasExited) {
        Stop-Process -Id $server.Id -Force
    }
}
