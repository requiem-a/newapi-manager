param(
    [string]$ImageTag = 'newapi-manager:go-20261107',
    [ValidateSet('amd64', 'arm64')][string]$Architecture = 'amd64',
    [switch]$SkipImage
)

$ErrorActionPreference = 'Stop'
$containerRepo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$containerOutput = Join-Path $containerRepo '.container-build'
$frontendRoot = Join-Path $containerRepo 'frontend'
if (-not (Test-Path -LiteralPath (Join-Path $frontendRoot 'node_modules/typescript/bin/tsc'))) {
    throw 'Install frontend dependencies with pnpm install --frozen-lockfile before building.'
}

function Assert-Exit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed with exit code $LASTEXITCODE" }
}

$savedGoEnvironment = @{}
foreach ($name in @('GOOS', 'GOARCH', 'CGO_ENABLED', 'GOTOOLCHAIN', 'GOPROXY', 'GOSUMDB')) {
    $savedGoEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

try {
    Push-Location $frontendRoot
    try {
        & node node_modules/typescript/bin/tsc -b
        Assert-Exit 'TypeScript'
        & node node_modules/vite/bin/vite.js build
        Assert-Exit 'Vite'
    } finally { Pop-Location }

    Push-Location $containerRepo
    try {
        foreach ($test in (Get-ChildItem -LiteralPath (Join-Path $containerRepo 'tests') -Filter 'test_*.mjs' | Sort-Object Name)) {
            & node $test.FullName
            Assert-Exit $test.Name
        }
    } finally { Pop-Location }

    New-Item -ItemType Directory -Path $containerOutput -Force | Out-Null
    $frontendOutput = Join-Path $containerOutput 'frontend'
    if (Test-Path -LiteralPath $frontendOutput) {
        $resolved = [IO.Path]::GetFullPath($frontendOutput)
        if ($resolved -ne [IO.Path]::GetFullPath((Join-Path $containerRepo '.container-build/frontend'))) {
            throw 'Refusing to clean an unexpected build path.'
        }
        if ((Get-Item -LiteralPath $frontendOutput).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Refusing to clean a linked build directory.'
        }
        Remove-Item -LiteralPath $frontendOutput -Recurse -Force
    }
    Copy-Item -LiteralPath (Join-Path $frontendRoot 'dist') -Destination $frontendOutput -Recurse

    $env:GOOS = 'linux'
    $env:GOARCH = $Architecture
    $env:CGO_ENABLED = '0'
    $env:GOTOOLCHAIN = 'local'
    $env:GOPROXY = 'off'
    $env:GOSUMDB = 'off'
    Push-Location (Join-Path $containerRepo 'go-backend')
    try {
        & go build -trimpath -buildvcs=false -ldflags='-s -w' -o (Join-Path $containerOutput 'newapi-manager') ./cmd/newapi-manager
        Assert-Exit 'Go manager build'
        & go build -trimpath -buildvcs=false -ldflags='-s -w' -o (Join-Path $containerOutput 'newapi-data') ./cmd/newapi-data
        Assert-Exit 'Go data tool build'
    } finally { Pop-Location }

    if (-not $SkipImage) {
        Push-Location $containerRepo
        try {
            & docker build --pull=false --platform "linux/$Architecture" --target production -t $ImageTag .
            Assert-Exit 'Docker image build'
        } finally { Pop-Location }
    }
} finally {
    foreach ($name in $savedGoEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedGoEnvironment[$name], 'Process')
    }
}
