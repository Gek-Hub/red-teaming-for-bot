param(
    [ValidateRange(1, 65535)]
    [int]$Port = 11434,
    [switch]$LoadedModules
)

$ErrorActionPreference = 'Stop'

try {
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen)
    if ('127.0.0.1' -notin $listeners.LocalAddress) {
        throw 'No Ollama listener was found on the IPv4 loopback address.'
    }

    foreach ($listener in $listeners) {
        if (-not [System.Net.IPAddress]::IsLoopback([System.Net.IPAddress]::Parse($listener.LocalAddress))) {
            throw 'The port also has a listener outside loopback.'
        }
    }

    $owners = @($listeners.OwningProcess | Select-Object -Unique)
    if ($owners.Count -ne 1) {
        throw 'The listener has more than one owning process.'
    }
    $running = Get-Process -Id $owners[0]
    if (-not $running.Path -or [System.IO.Path]::GetFileName($running.Path) -ine 'ollama.exe') {
        throw 'The listening process does not resolve to ollama.exe.'
    }
    $signature = Get-AuthenticodeSignature -LiteralPath $running.Path
    if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate) {
        throw 'Windows did not validate the executable Authenticode signature.'
    }
    $publisher = $signature.SignerCertificate.GetNameInfo(
        [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,
        $false
    )
    if ($publisher -cne 'Ollama Inc.') {
        throw 'The signing certificate does not identify Ollama Inc.'
    }
    $digest = Get-FileHash -LiteralPath $running.Path -Algorithm SHA256

    $report = [ordered]@{
        listener = "127.0.0.1:$Port"
        image = 'ollama.exe'
        authenticode_status = $signature.Status.ToString()
        publisher = $publisher
        timestamped = [bool]$signature.TimeStamperCertificate
        sha256 = $digest.Hash.ToLowerInvariant()
    }

    if ($LoadedModules) {
        $installRoot = (Split-Path -Parent $running.Path) + [System.IO.Path]::DirectorySeparatorChar
        $runners = @(
            Get-CimInstance Win32_Process -Filter "ParentProcessId = $($running.Id)" |
                Where-Object { $_.Name -ieq 'llama-server.exe' -or $_.Name -ieq 'ollama.exe' }
        )
        if ($runners.Count -eq 0) {
            throw 'No live inference runner was found. Run a synthetic question before checking modules.'
        }

        $observed = @(Get-Process -Id $running.Id -Module)
        foreach ($runner in $runners) {
            $child = Get-Process -Id $runner.ProcessId
            if (-not $child.Path -or -not $child.Path.StartsWith($installRoot, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'An inference runner is outside the Ollama installation directory.'
            }
            $childModules = @(Get-Process -Id $runner.ProcessId -Module)
            if ($childModules.Count -eq 0) {
                throw 'The inference runner did not expose a module list.'
            }
            $observed += $childModules
        }
        $bundled = @(
            $observed |
                Where-Object { $_.FileName.StartsWith($installRoot, [StringComparison]::OrdinalIgnoreCase) } |
                Sort-Object -Property FileName -Unique
        )
        if (-not ($bundled | Where-Object { $_.ModuleName -like 'ggml*.dll' })) {
            throw 'No loaded GGML libraries were observed inside the installation directory.'
        }
        $moduleReport = @(foreach ($module in $bundled) {
            $signed = Get-AuthenticodeSignature -LiteralPath $module.FileName
            [pscustomobject]@{
                module = $module.ModuleName
                signature = $signed.Status.ToString()
                publisher = if ($signed.SignerCertificate) {
                    $signed.SignerCertificate.GetNameInfo(
                        [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,
                        $false
                    )
                }
            }
        })
        $report.inference_runners = $runners.Count
        $report.bundled_files_observed = $moduleReport.Count
        $report.bundled_files_with_valid_signature = @($moduleReport | Where-Object signature -eq 'Valid').Count
        $report.bundled_files = $moduleReport
    }

    [pscustomobject]$report | ConvertTo-Json -Depth 3
    if ($LoadedModules -and $report.bundled_files_with_valid_signature -ne $report.bundled_files_observed) {
        exit 1
    }
}
catch {
    Write-Error -ErrorAction Continue $_.Exception.Message
    exit 1
}
