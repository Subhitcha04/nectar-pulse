# Demo helper: sends 3 impossible readings (a NEGATIVE supply temperature on chiller CH-B1-01, valid range 2 to 20 degC).
# The server stores them as quality "bad", keeps them out of the health score, and about a minute later raises one
# out_of_range alert (warning). Needs the stack running (docker compose up -d). Run:  .\scripts\demo-bad-reading.ps1
$api = 'http://localhost:8000'
$login = Invoke-RestMethod -Method Post -Uri "$api/auth/login" -ContentType 'application/json' `
  -Body (@{ email = 'manager@nectardemo.com'; password = 'Manager#12345' } | ConvertTo-Json)
$headers = @{ Authorization = "Bearer $($login.access_token)" }
$now = (Get-Date).ToUniversalTime()
$rows = @(0, 1, 2) | ForEach-Object {
  @{ asset_ref = 'CH-B1-01'; raw_tag = 'supply_temp'; ts = $now.AddSeconds(-10 * $_).ToString('yyyy-MM-ddTHH:mm:ss') + 'Z'; value = -4.0 }
}
$payload = @{ source = 'api'; readings = $rows } | ConvertTo-Json -Depth 5
Write-Host 'Sending 3 readings: CH-B1-01 supply_temp = -4 degC ...' -ForegroundColor Cyan
Invoke-RestMethod -Method Post -Uri "$api/ingest/readings" -Headers $headers -ContentType 'application/json' -Body $payload | ConvertTo-Json -Depth 5
Write-Host 'Accepted. Open Problems in about a minute: the out-of-range alert appears.' -ForegroundColor Green