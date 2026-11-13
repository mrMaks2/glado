[CmdletBinding()]
param(
    [string]$Source = "",
    [string]$Output = "",
    [string]$StageUrl = "https://stg.glado.systems",
    [string]$S3Bucket = "glado-stage-media",
    [string]$S3Profile = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

if ([string]::IsNullOrWhiteSpace($Source)) {
    $Source = Join-Path $PSScriptRoot "..\dev.env"
}
if ([string]::IsNullOrWhiteSpace($Output)) {
    $Output = Join-Path $PSScriptRoot "..\APP_STG.env"
}

function Read-DotEnv {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Source env file was not found: $Path"
    }

    $result = @{}
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        if ($line -notmatch '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            continue
        }

        $name = $matches[1]
        $value = $matches[2].Trim()
        if (
            $value.Length -ge 2 -and
            (($value.StartsWith("'") -and $value.EndsWith("'")) -or
             ($value.StartsWith('"') -and $value.EndsWith('"')))
        ) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $result[$name] = $value
    }
    return $result
}

function Get-RequiredValue {
    param(
        [hashtable]$Values,
        [string]$Name
    )

    if (-not $Values.ContainsKey($Name) -or [string]::IsNullOrWhiteSpace($Values[$Name])) {
        throw "Required value $Name is missing in the source env file"
    }
    return [string]$Values[$Name]
}

function Get-ValueOrPlaceholder {
    param(
        [hashtable]$Values,
        [string]$Name,
        [string]$Placeholder
    )

    if ($Values.ContainsKey($Name) -and -not [string]::IsNullOrWhiteSpace($Values[$Name])) {
        return [string]$Values[$Name]
    }
    return $Placeholder
}

function Format-DotEnvValue {
    param([string]$Value)

    if ($Value -match "[\r\n]") {
        throw "Multiline values cannot be written to Docker env file"
    }
    return "'" + $Value.Replace("'", "\'") + "'"
}

$sourceValues = Read-DotEnv -Path $Source

try {
    $stageUri = [Uri]$StageUrl
} catch {
    throw "StageUrl must be a valid absolute URL, for example https://stg.glado.systems"
}
if ($stageUri.Scheme -notin @("http", "https") -or [string]::IsNullOrWhiteSpace($stageUri.Host)) {
    throw "StageUrl must be an absolute HTTP or HTTPS URL"
}

$s3AccessKey = if ($sourceValues.ContainsKey("S3_ACCESS_KEY_ID")) {
    [string]$sourceValues["S3_ACCESS_KEY_ID"]
} else {
    ""
}
$s3SecretKey = if ($sourceValues.ContainsKey("S3_SECRET_ACCESS_KEY")) {
    [string]$sourceValues["S3_SECRET_ACCESS_KEY"]
} else {
    ""
}

if (-not [string]::IsNullOrWhiteSpace($S3Profile)) {
    if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
        throw "AWS CLI is required when S3Profile is specified"
    }
    $s3AccessKey = (& aws configure get aws_access_key_id --profile $S3Profile).Trim()
    $s3SecretKey = (& aws configure get aws_secret_access_key --profile $S3Profile).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($s3AccessKey) -or [string]::IsNullOrWhiteSpace($s3SecretKey)) {
        throw "Could not read the static access key from AWS profile $S3Profile"
    }
}

if ([string]::IsNullOrWhiteSpace($s3AccessKey)) {
    $s3AccessKey = "REPLACE_WITH_YANDEX_S3_ACCESS_KEY_ID"
}
if ([string]::IsNullOrWhiteSpace($s3SecretKey)) {
    $s3SecretKey = "REPLACE_WITH_YANDEX_S3_SECRET_ACCESS_KEY"
}

$secureValue = if ($stageUri.Scheme -eq "https") { "True" } else { "False" }
$stageBaseUrl = $StageUrl.TrimEnd("/")
$metricsToken = if (
    $sourceValues.ContainsKey("METRICS_TOKEN") -and
    -not [string]::IsNullOrWhiteSpace($sourceValues["METRICS_TOKEN"])
) {
    [string]$sourceValues["METRICS_TOKEN"]
} else {
    $randomBytes = New-Object byte[] 32
    $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $random.GetBytes($randomBytes)
    } finally {
        $random.Dispose()
    }
    -join ($randomBytes | ForEach-Object { $_.ToString("x2") })
}

$sections = @(
    [ordered]@{
        SECRET_KEY = Get-RequiredValue $sourceValues "SECRET_KEY"
        DEBUG = "False"
        DJANGO_SETTINGS_MODULE = "glado_project.settings"
    },
    [ordered]@{
        ALLOWED_HOSTS = "$($stageUri.Host),localhost,127.0.0.1"
        CSRF_TRUSTED_ORIGINS = $stageBaseUrl
        FRONTEND_URL = $stageBaseUrl
        DOMAIN_NAME = $stageBaseUrl
    },
    [ordered]@{
        EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
        EMAIL_HOST = Get-ValueOrPlaceholder $sourceValues "EMAIL_HOST" "REPLACE_WITH_SMTP_HOST"
        EMAIL_PORT = if ($sourceValues.ContainsKey("EMAIL_PORT")) { [string]$sourceValues["EMAIL_PORT"] } else { "587" }
        EMAIL_HOST_USER = Get-ValueOrPlaceholder $sourceValues "EMAIL_HOST_USER" "REPLACE_WITH_SMTP_USER"
        EMAIL_HOST_PASSWORD = Get-ValueOrPlaceholder $sourceValues "EMAIL_HOST_PASSWORD" "REPLACE_WITH_SMTP_PASSWORD"
        EMAIL_USE_TLS = if ($sourceValues.ContainsKey("EMAIL_USE_TLS")) { [string]$sourceValues["EMAIL_USE_TLS"] } else { "True" }
        EMAIL_USE_SSL = if ($sourceValues.ContainsKey("EMAIL_USE_SSL")) { [string]$sourceValues["EMAIL_USE_SSL"] } else { "False" }
        EMAIL_TIMEOUT = if ($sourceValues.ContainsKey("EMAIL_TIMEOUT")) { [string]$sourceValues["EMAIL_TIMEOUT"] } else { "20" }
        DEFAULT_FROM_EMAIL = Get-ValueOrPlaceholder $sourceValues "DEFAULT_FROM_EMAIL" "REPLACE_WITH_FROM_EMAIL"
        PASSWORD_RESET_TIMEOUT = if ($sourceValues.ContainsKey("PASSWORD_RESET_TIMEOUT")) { [string]$sourceValues["PASSWORD_RESET_TIMEOUT"] } else { "86400" }
        AUTH_EMAIL_RATE_LIMIT_SECONDS = if ($sourceValues.ContainsKey("AUTH_EMAIL_RATE_LIMIT_SECONDS")) { [string]$sourceValues["AUTH_EMAIL_RATE_LIMIT_SECONDS"] } else { "60" }
        AUTH_EMAIL_IP_LIMIT = if ($sourceValues.ContainsKey("AUTH_EMAIL_IP_LIMIT")) { [string]$sourceValues["AUTH_EMAIL_IP_LIMIT"] } else { "10" }
    },
    [ordered]@{
        DB_NAME = Get-RequiredValue $sourceValues "DB_NAME"
        DB_USER = Get-RequiredValue $sourceValues "DB_USER"
        DB_PASSWORD = Get-RequiredValue $sourceValues "DB_PASSWORD"
        DB_HOST = "db"
        DB_PORT = "5432"
        POSTGRES_DB = Get-RequiredValue $sourceValues "POSTGRES_DB"
        POSTGRES_USER = Get-RequiredValue $sourceValues "POSTGRES_USER"
        POSTGRES_PASSWORD = Get-RequiredValue $sourceValues "POSTGRES_PASSWORD"
    },
    [ordered]@{
        REDIS_HOST = "redis"
        REDIS_PORT = "6379"
        REDIS_DB = "0"
        REDIS_URL = "redis://redis:6379/0"
        CACHE_REDIS_URL = "redis://redis:6379/1"
        CELERY_WORKER_CONCURRENCY = "2"
    },
    [ordered]@{
        FIELD_ENCRYPTION_KEY = Get-RequiredValue $sourceValues "FIELD_ENCRYPTION_KEY"
        TBANK_TERMINAL_KEY = Get-ValueOrPlaceholder $sourceValues "TBANK_TERMINAL_KEY" "REPLACE_WITH_TBANK_TERMINAL_KEY"
        TBANK_PASSWORD = Get-ValueOrPlaceholder $sourceValues "TBANK_PASSWORD" "REPLACE_WITH_TBANK_PASSWORD"
    },
    [ordered]@{
        S3_ENABLED = "True"
        S3_BUCKET_NAME = $S3Bucket
        S3_ENDPOINT_URL = "https://storage.yandexcloud.net"
        S3_REGION_NAME = "ru-central1"
        S3_ACCESS_KEY_ID = $s3AccessKey
        S3_SECRET_ACCESS_KEY = $s3SecretKey
        S3_QUERYSTRING_AUTH = "True"
        S3_QUERYSTRING_EXPIRE = "3600"
        S3_CACHE_CONTROL = "max-age=86400"
    },
    [ordered]@{
        SECURE_SSL_REDIRECT = $secureValue
        SESSION_COOKIE_SECURE = $secureValue
        CSRF_COOKIE_SECURE = $secureValue
        JWT_ACCESS_MINUTES = if ($sourceValues.ContainsKey("JWT_ACCESS_MINUTES")) { [string]$sourceValues["JWT_ACCESS_MINUTES"] } else { "30" }
        JWT_REFRESH_DAYS = if ($sourceValues.ContainsKey("JWT_REFRESH_DAYS")) { [string]$sourceValues["JWT_REFRESH_DAYS"] } else { "7" }
        METRICS_TOKEN = $metricsToken
        SENTRY_DSN = if ($sourceValues.ContainsKey("SENTRY_DSN")) { [string]$sourceValues["SENTRY_DSN"] } else { "" }
    }
)

$lines = [System.Collections.Generic.List[string]]::new()
foreach ($section in $sections) {
    foreach ($item in $section.GetEnumerator()) {
        $lines.Add("$($item.Key)=$(Format-DotEnvValue ([string]$item.Value))")
    }
    $lines.Add("")
}

$resolvedOutput = [IO.Path]::GetFullPath($Output)
[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($resolvedOutput)) | Out-Null
[IO.File]::WriteAllLines(
    $resolvedOutput,
    $lines,
    [Text.UTF8Encoding]::new($false)
)

Write-Host "APP_STG value was prepared in: $resolvedOutput"
$placeholderNames = foreach ($section in $sections) {
    foreach ($item in $section.GetEnumerator()) {
        if ([string]$item.Value -like "REPLACE_WITH_*") {
            [string]$item.Key
        }
    }
}
if ($placeholderNames.Count -gt 0) {
    Write-Warning "Replace placeholders for: $($placeholderNames -join ', ')"
}
