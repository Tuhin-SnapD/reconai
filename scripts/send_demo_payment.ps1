$ErrorActionPreference = "Stop"

$baseUrl = "http://localhost:8000"
$secret = $env:RECONAI_WEBHOOK_SECRET
if (-not $secret) {
    $envFile = Join-Path $PSScriptRoot "..\.env"
    if (Test-Path $envFile) {
        $secretLine = Get-Content $envFile | Where-Object { $_ -match '^RECONAI_WEBHOOK_SECRET=' } | Select-Object -First 1
        if ($secretLine) {
            $secret = ($secretLine -split "=", 2)[1].Trim().Trim('"').Trim("'")
        }
    }
}
if (-not $secret) {
    $secret = "local-webhook-secret-change-me"
}

$accounts = @(Invoke-RestMethod -Uri "$baseUrl/v1/accounts" -Method Get)
if (-not ($accounts | Where-Object { $_.code -eq "1300" })) {
    Invoke-RestMethod -Uri "$baseUrl/v1/accounts" -Method Post -ContentType "application/json" -Body (@{
        code = "1300"
        name = "Gateway receivable"
        currency = "USD"
        account_type = "asset"
    } | ConvertTo-Json -Compress) | Out-Null
}
if (-not ($accounts | Where-Object { $_.code -eq "2100" })) {
    Invoke-RestMethod -Uri "$baseUrl/v1/accounts" -Method Post -ContentType "application/json" -Body (@{
        code = "2100"
        name = "Merchant payable"
        currency = "USD"
        account_type = "liability"
    } | ConvertTo-Json -Compress) | Out-Null
}

$paymentId = "demo-payment-$([Guid]::NewGuid().ToString('N'))"
$suffix = [Guid]::NewGuid().ToString("N")
$occurredAt = [DateTimeOffset]::UtcNow.ToString("o")
$events = @(
    @{
        event_id = "demo-auth-$suffix"
        event_type = "payment.authorized"
        payment_id = $paymentId
        amount = "42.50"
        payment_amount = "42.50"
        currency = "USD"
        occurred_at = $occurredAt
    },
    @{
        event_id = "demo-capture-$suffix"
        event_type = "payment.captured"
        payment_id = $paymentId
        amount = "42.50"
        payment_amount = "42.50"
        currency = "USD"
        occurred_at = $occurredAt
        operation_id = "capture-$suffix"
    }
)

$expectedEventIds = @()
foreach ($event in $events) {
    $body = $event | ConvertTo-Json -Compress
    $keyBytes = [System.Text.Encoding]::UTF8.GetBytes($secret)
    $bodyBytes = [System.Text.Encoding]::UTF8.GetBytes($body)
    $hmac = [System.Security.Cryptography.HMACSHA256]::new($keyBytes)
    try {
        $digest = [BitConverter]::ToString($hmac.ComputeHash($bodyBytes)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $hmac.Dispose()
    }

    Invoke-RestMethod `
        -Uri "$baseUrl/v1/webhooks/demo" `
        -Method Post `
        -ContentType "application/json" `
        -Headers @{ "X-ReconAI-Signature" = "sha256=$digest" } `
        -Body $bodyBytes | Out-Null
    $expectedEventIds += $event.event_id
}

$deadline = [DateTimeOffset]::UtcNow.AddSeconds(20)
$payment = $null
$processedEvents = @()
do {
    $payments = @(Invoke-RestMethod -Uri "$baseUrl/v1/payments?limit=100" -Method Get)
    $payment = $payments | Where-Object { $_.provider_payment_id -eq $paymentId } | Select-Object -First 1
    $allEvents = @(Invoke-RestMethod -Uri "$baseUrl/v1/payment-events?limit=100" -Method Get)
    $processedEvents = @($allEvents | Where-Object { $expectedEventIds -contains $_.event_id })
    if ($payment -and $processedEvents.Count -eq 2 -and @($processedEvents | Where-Object { $_.status -ne "processed" }).Count -eq 0) {
        break
    }
    Start-Sleep -Seconds 1
} while ([DateTimeOffset]::UtcNow -lt $deadline)

if (-not $payment -or $payment.status -ne "captured" -or $payment.captured_amount -ne "42.50000000") {
    throw "Demo payment was not captured. Check the payment-worker logs and configured account codes."
}

[pscustomobject]@{
    Payment = $payment.provider_payment_id
    Status = $payment.status
    Captured = "$($payment.currency) $($payment.captured_amount)"
    EventsProcessed = $processedEvents.Count
    Dashboard = "$baseUrl/"
} | Format-List
