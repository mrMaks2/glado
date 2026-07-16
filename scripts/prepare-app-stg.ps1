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
