# Gives the browser add-on its own key, worked out from .env. The key only lets it talk to RAVENHALL on this computer.
$line = Get-Content .env | Where-Object { $_ -like 'SECRET_KEY=*' } | Select-Object -First 1
$h = New-Object Security.Cryptography.HMACSHA256
$h.Key = [Text.Encoding]::UTF8.GetBytes($line.Substring(11).Trim())
$key = -join ($h.ComputeHash([Text.Encoding]::UTF8.GetBytes('browser-link')) | ForEach-Object { $_.ToString('x2') })
"const RAVENHALL_KEY = '$key';" | Set-Content -Encoding ascii extension\key.js
