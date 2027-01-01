function New-Secret($n) {
  $b = New-Object byte[] $n
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  -join ($b | ForEach-Object { $_.ToString('x2') })
}
$pw = New-Secret 8
@("DB_PASSWORD=$(New-Secret 16)", "SECRET_KEY=$(New-Secret 32)", "DASHBOARD_PASSWORD=$pw", "ANTHROPIC_API_KEY=") | Set-Content -Encoding ascii .env
Write-Host "Your dashboard password is: $pw"
Write-Host "It is saved in the .env file in this folder. Never share that file."
Read-Host "Press Enter to continue"
