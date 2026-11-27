param([Parameter(Mandatory=$true)][string]$ImageTag)
$ErrorActionPreference='Stop'
$containerName='api-manager-smoke-'+[Guid]::NewGuid().ToString('N').Substring(0,10)
try {
    & docker run --rm -d --name $containerName --read-only --tmpfs '/tmp:rw,nosuid,size=32m,mode=1777' --tmpfs '/data:rw,nosuid,size=32m,uid=10001,gid=10001' -p '127.0.0.1::8004' -e AUTH_USERNAME=smoke-user -e AUTH_PASSWORD=fixture-smoke-only $ImageTag '-addr=0.0.0.0:8004' '-data-dir=/data' '-static-dir=/app/frontend' '-automatic=false' | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Candidate container did not start'}
    $info=(& docker inspect $containerName | ConvertFrom-Json)[0]
    $port=$info.NetworkSettings.Ports.'8004/tcp'[0].HostPort
    $base="http://127.0.0.1:$port"
    $ready=$false
    for($attempt=0;$attempt -lt 15;$attempt++){
        try { $index=Invoke-WebRequest "$base/" -TimeoutSec 3; $ready=$true; break } catch { Start-Sleep -Milliseconds 500 }
    }
    if(-not $ready){throw 'Candidate failed readiness'}
    if([string]$index.Headers.'Cache-Control' -ne 'no-store'){throw 'HTML cache policy missing'}
    $unauth=Invoke-WebRequest "$base/api/sites" -SkipHttpErrorCheck -TimeoutSec 5
    if([int]$unauth.StatusCode -ne 401){throw 'Unauthenticated API access was not rejected'}
    $login=Invoke-RestMethod "$base/api/login" -Method Post -ContentType 'application/json' -Body '{"username":"smoke-user","password":"fixture-smoke-only"}' -TimeoutSec 5
    if(-not $login.token){throw 'Candidate login failed'}
    $headers=@{Authorization='Bearer '+$login.token}
    $auth=Invoke-RestMethod "$base/api/check-auth" -Headers $headers -TimeoutSec 5
    if($auth.authenticated -ne $true){throw 'Candidate session failed'}
    $sites=Invoke-RestMethod "$base/api/sites" -Headers $headers -TimeoutSec 5
    if($sites.success -eq $false){throw 'Candidate config read failed'}
    $repoRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $assetDir=Join-Path $repoRoot '.container-build/frontend/assets'
    $count=0
    foreach($file in Get-ChildItem -LiteralPath $assetDir -File){
        $asset=Invoke-WebRequest "$base/assets/$($file.Name)" -Method Head -TimeoutSec 5
        if($asset.StatusCode -ne 200 -or [string]$asset.Headers.'Cache-Control' -ne 'public, max-age=31536000, immutable'){throw "Candidate asset unavailable: $($file.Name)"}
        $count++
    }
    $missing=Invoke-WebRequest "$base/assets/missing-release.js" -SkipHttpErrorCheck -TimeoutSec 5
    if($missing.StatusCode -ne 404 -or [string]$missing.Headers.'Cache-Control' -ne 'no-store'){throw 'Missing asset response invalid'}
    [pscustomobject]@{image=$ImageTag;passed=$true;assets=$count;production_data_used=$false;automatic=$false} | ConvertTo-Json
} finally {
    & docker stop $containerName 2>$null | Out-Null
}
