param([string]$JsFile, [string]$Out)
# Run a JS async expression in the inventory tab via CDP and save its string result (read-only use).
$tabs = ConvertFrom-Json (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9222/json/list).Content
$t = $tabs | Where-Object { $_.type -eq "page" -and $_.url -like "https://jlcpcb.com/*" } | Select-Object -First 1
$ws = New-Object System.Net.WebSockets.ClientWebSocket
$ws.ConnectAsync([Uri][string]$t.webSocketDebuggerUrl,[Threading.CancellationToken]::None).Wait(5000) | Out-Null
$expr = [string](Get-Content $JsFile -Raw)
$j = ConvertTo-Json -Compress -Depth 6 @{ id=1; method='Runtime.evaluate'; params=@{ expression=$expr; awaitPromise=$true; returnByValue=$true } }
$ws.SendAsync([ArraySegment[byte]][Text.Encoding]::UTF8.GetBytes($j),'Text',$true,[Threading.CancellationToken]::None).Wait(5000) | Out-Null
$buf = New-Object byte[] 65536; $sb = New-Object Text.StringBuilder
do { $r = $ws.ReceiveAsync([ArraySegment[byte]]$buf,[Threading.CancellationToken]::None); if (-not $r.Wait(60000)) { "TIMEOUT"; break }; $sb.Append([Text.Encoding]::UTF8.GetString($buf,0,$r.Result.Count)) | Out-Null } while (-not $r.Result.EndOfMessage)
$m = $sb.ToString() | ConvertFrom-Json
if ($m.result.exceptionDetails) { $m.result.exceptionDetails.exception.description } elseif ($m.error) { $m.error.message } else { $v=[string]$m.result.result.value; Set-Content $Out $v -Encoding utf8; "saved $($v.Length) chars" }
$ws.Dispose()
