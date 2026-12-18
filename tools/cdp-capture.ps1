param([string]$OutDir, [int]$Seconds = 15, [switch]$NoReload)
$ErrorActionPreference = "Stop"
# Attach to the single jlcpcb "My Inventory" tab, reload it, and save XHR/Fetch responses.
# Headers/cookies are deliberately never saved.
$raw = (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9222/json/list).Content
$tabs = ConvertFrom-Json $raw
$t = $tabs | Where-Object { $_.type -eq "page" -and $_.url -like "https://jlcpcb.com/parts/*" } | Select-Object -First 1
$wsUrl = [string]$t.webSocketDebuggerUrl
if (-not $wsUrl) { throw "inventory tab not found" }
$ws = New-Object System.Net.WebSockets.ClientWebSocket
$ws.ConnectAsync([Uri]$wsUrl, [Threading.CancellationToken]::None).Wait()
$script:id = 0
function Send($m, $p = @{}) {
  $script:id++
  $j = @{ id = $script:id; method = $m; params = $p } | ConvertTo-Json -Depth 10 -Compress
  $b = [Text.Encoding]::UTF8.GetBytes($j)
  $ws.SendAsync([ArraySegment[byte]]$b, 'Text', $true, [Threading.CancellationToken]::None).Wait()
  return $script:id
}
$script:rtask = $null
$script:rbuf = New-Object byte[] 65536
function Recv() {
  # Keep ONE pending ReceiveAsync across calls: a timed-out Wait must not start a second receive.
  $sb = New-Object Text.StringBuilder
  do {
    if ($null -eq $script:rtask) { $script:rtask = $ws.ReceiveAsync([ArraySegment[byte]]$script:rbuf, [Threading.CancellationToken]::None) }
    if (-not $script:rtask.Wait(1000)) { return $null }
    $res = $script:rtask.Result; $script:rtask = $null
    $sb.Append([Text.Encoding]::UTF8.GetString($script:rbuf, 0, $res.Count)) | Out-Null
  } while (-not $res.EndOfMessage)
  return $sb.ToString() | ConvertFrom-Json
}
New-Item -ItemType Directory -Force $OutDir | Out-Null
Send 'Network.enable' | Out-Null
if (-not $NoReload) { Send "Page.reload" | Out-Null }
$reqs = @{}; $pending = @{}; $n = 0
$end = (Get-Date).AddSeconds($Seconds)
while ((Get-Date) -lt $end) {
  $m = Recv
  if ($null -eq $m) { continue }
  if ($m.method -eq 'Network.requestWillBeSent' -and $m.params.type -in 'XHR', 'Fetch') {
    $reqs[$m.params.requestId] = [pscustomobject]@{ url = $m.params.request.url; method = $m.params.request.method; post = $m.params.request.postData; status = $null }
  } elseif ($m.method -eq 'Network.responseReceived' -and $reqs.ContainsKey($m.params.requestId)) {
    $reqs[$m.params.requestId].status = $m.params.response.status
  } elseif ($m.method -eq 'Network.loadingFinished' -and $reqs.ContainsKey($m.params.requestId)) {
    $pending[(Send 'Network.getResponseBody' @{ requestId = $m.params.requestId })] = $m.params.requestId
  } elseif ($m.id -and $pending.ContainsKey([int]$m.id)) {
    $rid = $pending[[int]$m.id]; $n++
    $body = $m.result.body
    $reqs[$rid] | Add-Member -NotePropertyName file -NotePropertyValue "r$n.json" -Force
    Set-Content -Path (Join-Path $OutDir "r$n.json") -Value $body -Encoding utf8
    $reqs[$rid] | Add-Member -NotePropertyName size -NotePropertyValue $body.Length -Force
    $reqs[$rid] | Add-Member -NotePropertyName codes -NotePropertyValue ([regex]::Matches($body, '"C\d{3,9}"').Count) -Force
    # Rewrite the index after every response so it can be read while the capture is still running.
    $reqs.Values | Where-Object file | Select-Object file, method, status, size, codes, url, post | ConvertTo-Json | Set-Content (Join-Path $OutDir "index.json") -Encoding utf8
  }
}
$ws.Dispose()
$reqs.Values | Where-Object file | Sort-Object codes -Descending | Select-Object file, method, status, size, codes, url, post | ConvertTo-Json | Set-Content (Join-Path $OutDir 'index.json') -Encoding utf8
$reqs.Values | Where-Object file | Sort-Object codes -Descending | Format-Table file, method, status, size, codes, url -AutoSize | Out-String -Width 250
