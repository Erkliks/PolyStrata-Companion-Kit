# Windows PowerShell 5.1. The driver-only child never starts Python or the agent.
$ErrorActionPreference = 'Stop'
function Find-CompatiblePython {
    $paths = @()
    foreach ($v in '3.12','3.11','3.10') {
        $short = $v.Replace('.','')
        foreach ($scope in 'HKCU','HKLM') {
            $key = "$scope" + ":\Software\Python\PythonCore\$v\InstallPath"
            if (Test-Path -LiteralPath $key) {
                $folder=(Get-Item -LiteralPath $key).GetValue('')
                if ($folder) { $paths += Join-Path $folder 'python.exe' }
            }
        }
        $paths += "$env:LOCALAPPDATA\Programs\Python\Python$short\python.exe"
        $paths += "$env:ProgramFiles\Python$short\python.exe"
    }
    $paths += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notmatch '\\WindowsApps\\python.exe$' } | Select-Object -ExpandProperty Source)
    $probe = 'import sys,struct,venv,pip; sys.exit(0 if struct.calcsize(chr(80))==8 and (3,10)<=sys.version_info[:2]<=(3,12) else 1)'
    foreach ($p in ($paths | Select-Object -Unique)) {
        if (Test-Path -LiteralPath $p -PathType Leaf) {
            try {
                & $p -I -B -c $probe 2>$null
                if ($LASTEXITCODE -eq 0) { return $p }
            } catch {}
        }
    }
    $py=Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($py) {
        try {
            $listed = @(& $py.Source -0p 2>$null)
            foreach ($line in $listed) {
                if ($line -match '([A-Za-z]:\\.+\\python\.exe)\s*$') {
                    $p=$Matches[1]
                    & $p -I -B -c $probe 2>$null
                    if ($LASTEXITCODE -eq 0) {return $p}
                }
            }
        } catch {}
    }
}
function Install-UserPython {
    $target = Join-Path ([IO.Path]::GetTempPath()) ("PolyStrata-Python-"+[guid]::NewGuid()+'.exe')
    try {
        Write-Host "Downloading Python 3.12.10 x64 from python.org..."
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference='SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $target
        $sig = Get-AuthenticodeSignature -LiteralPath $target
        if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'CN=Python Software Foundation(,|$)') {
            throw 'Python installer signature check failed. Installer was not run.'
        }
        $proc=Start-Process -FilePath $target -ArgumentList '/passive /norestart InstallAllUsers=0 Include_launcher=0 Include_test=0 Include_pip=1 PrependPath=0' -Wait -PassThru -WindowStyle Hidden
        if ($proc.ExitCode -eq 3010) {throw 'Python needs a restart. Restart Windows and run the same BAT again.'}
        if ($proc.ExitCode -ne 0) {throw "Python installer returned $($proc.ExitCode)."}
    } finally {
        if (Test-Path -LiteralPath $target) {Remove-Item -LiteralPath $target -Force}
    }
}
function Get-DriverNumber([string]$text) {
    if ($text -match '(?<!\d)\d+\.\d+\.\d(\d)\.(\d{4})(?!\d)') {return [int]($Matches[1]+$Matches[2])}
    if ($text.Trim() -match '^(\d{3})\.(\d{2})$') {return [int]($Matches[1]+$Matches[2])}
    return 0
}
function Find-NvidiaDriver {
    foreach ($path in @("$env:SystemRoot\System32\nvidia-smi.exe","$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe")) {
        if (Test-Path -LiteralPath $path) {
            try {
                $lines=@(& $path '--query-gpu=driver_version' '--format=csv,noheader' 2>$null)
                if ($LASTEXITCODE -eq 0 -and $lines.Count -gt 0) {
                    $val=Get-DriverNumber $lines[0]
                    if ($val -gt 0) {
                        $env:COMPANION_SMI=$path
                        return $val
                    }
                }
            } catch {}
        }
    }
    try {
        $drivers=Get-CimInstance Win32_PnPSignedDriver -Filter "DeviceClass='DISPLAY'" | Where-Object { $_.DeviceID -like 'PCI\VEN_10DE*' }
        foreach ($d in $drivers) {
            $num=Get-DriverNumber $d.DriverVersion
            if ($num -gt 0) {return $num}
        }
    } catch {}
    return 0
}
function Select-DisplayUpdate($updates,[int]$current) {
    $best=$null
    $highest=[Math]::Max(57999,$current)
    foreach ($u in $updates) {
        if ($u.DriverClass -ne 'Display' -or $u.DriverManufacturer -notmatch '^NVIDIA\b' -or
            $u.DriverHardwareID -notlike 'PCI\VEN_10DE*') {continue}
        $v=Get-DriverNumber $u.Title
        if ($v -gt $highest) { $highest=$v; $best=$u }
    }
    return $best
}
function Install-DisplayUpdate {
    $current=Find-NvidiaDriver
    if ($current -ge 58000) {return 0}
    Write-Host "Checking Windows Update for an applicable NVIDIA display driver..."
    $session=New-Object -ComObject Microsoft.Update.Session
    $searcher=$session.CreateUpdateSearcher()
    $search=$searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Driver'")
    $item=Select-DisplayUpdate $search.Updates $current
    if (-not $item) {throw "Windows Update did not offer a matching R580+ display driver."}
    Write-Host $item.Title
    if (-not $item.EulaAccepted) {
        Write-Host $item.EulaText
        if ((Read-Host 'Accept these driver license terms? [y/N]') -ne 'y') {return 2}
        $item.AcceptEula()
    }
    $list=New-Object -ComObject Microsoft.Update.UpdateColl
    [void]$list.Add($item)
    $download=$session.CreateUpdateDownloader()
    $download.Updates=$list
    [void]$download.Download()
    if (-not $item.IsDownloaded) {throw 'Driver download failed.'}
    $install=$session.CreateUpdateInstaller()
    if ($install.RebootRequiredBeforeInstallation) {return 3010}
    $install.Updates=$list
    $result=$install.Install()
    if ($result.RebootRequired) {return 3010}
    if ($result.GetUpdateResult(0).ResultCode -ne 2) {throw 'Driver installation did not complete.'}
    return 0
}
function Request-Driver {
    $hostExe = Join-Path $PSHOME 'powershell.exe'
    $job=Start-Process -FilePath $hostExe -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File "'+$PSCommandPath+'" DriverOnly') -WorkingDirectory "$env:SystemRoot\System32" -Verb RunAs -Wait -PassThru
    return $job.ExitCode
}
function Select-Backend {
    $cards=@(Get-CimInstance Win32_VideoController)
    $nv=@($cards | Where-Object { $_.PNPDeviceID -like 'PCI\VEN_10DE*' })
    $amd=@($cards | Where-Object { $_.PNPDeviceID -like 'PCI\VEN_1002*' -and $_.Name -match '\bRX\s*(6[6-9]|7[6-9]|90)\d\d' })
    if ($amd.Count -and $nv.Count) {
        if ((Read-Host 'Choose NVIDIA (1) or AMD (2) [1]') -ne '2') {return 'cuda'}
    }
    if ($amd.Count) {
        $index=0
        if ($amd.Count -gt 1) {
            for ($i=0;$i -lt $amd.Count;$i++) {Write-Host "$($i+1). $($amd[$i].Name)"}
            $choice=Read-Host 'AMD GPU [1]'
            if ($choice) {$index=[int]$choice-1}
            if ($index -lt 0 -or $index -ge $amd.Count) {throw 'Invalid GPU selection.'}
        }
        $env:COMPANION_AMD_NAME=$amd[$index].Name
        switch -Regex ($env:COMPANION_AMD_NAME) {
            'RX\s*6' {return 'hip2'}
            'RX\s*7' {return 'hip'}
            'RX\s*9' {return 'hip4'}
        }
    }
    if ($nv.Count) {return 'cuda'}
    if ($cards.PNPDeviceID -like 'PCI\VEN_1002*') {
        throw 'No supported discrete Radeon detected. Check the driver and supported architectures in START_HERE.txt.'
    }
    throw 'No supported display adapter detected. Install your GPU driver and retry.'
}
function Start-Companion($profileName,$parameters) {
    $env:COMPANION_BACKEND=Select-Backend
    $amd=$env:COMPANION_BACKEND -like 'hip*'
    if ($amd) {
        $gpu=Get-CimInstance Win32_VideoController | Where-Object { $_.PNPDeviceID -like 'PCI\VEN_1002*' -and $_.Name -eq $env:COMPANION_AMD_NAME } | Select-Object -First 1
        if ($gpu.ConfigManagerErrorCode -ne 0 -or -not $gpu.DriverVersion) {
            throw 'Install AMD Software Adrenalin Edition from https://www.amd.com/en/support/download/drivers.html then restart and rerun.'
        }
        Write-Host "$($gpu.Name) driver $($gpu.DriverVersion). HIP will verify the card after runtime setup."
    } else {
        $driver=Find-NvidiaDriver
        if ($driver -gt 0) {Write-Host ('NVIDIA driver {0:0.00}' -f ($driver/100.0))}
        else {Write-Host 'No working NVIDIA driver detected.'}
    }
    $python=Find-CompatiblePython
    if ($python) {Write-Host "Compatible Python found at $python"}
    if ($parameters -contains '--check-only') {
        if (-not $python) {Write-Host 'Missing compatible x64 Python with pip and venv.'}
        if (-not $amd -and $driver -lt 58000) {Write-Host 'Missing compatible NVIDIA R580+ driver.';return 1}
        if (-not $python) {return 1}
        return 0
    }
    if (-not $amd -and $driver -lt 58000) {
        Write-Host 'NVIDIA R580 or newer is required. Save work first. The screen may flicker.'
        if ((Read-Host 'Install a matching NVIDIA display driver through Windows Update? Requires admin [y/N]') -ne 'y') {return 2}
        $rc=Request-Driver
        if ($rc -eq 3010) {Write-Host 'Restart Windows, then run this BAT again.'; return 3010}
        if ($rc -eq 2) {return 2}
        $driver=Find-NvidiaDriver
        if ($driver -lt 58000) {
            Write-Host 'No verified R580+ driver yet. Install the matching display driver, restart, then rerun this BAT.'
            Write-Host 'https://www.nvidia.com/en-us/drivers/'
            if ((Read-Host 'Open the official NVIDIA driver page? [y/N]') -eq 'y') {
                Start-Process 'https://www.nvidia.com/en-us/drivers/'
            }
            return 1
        }
    }
    if (-not $python) {
        if ((Read-Host 'Install signed Python 3.12.10 x64 for this user from python.org? [y/N]') -ne 'y') {return 2}
        Install-UserPython
        $python=Find-CompatiblePython
        if (-not $python) {throw 'Python not detected. Verify x64 Python 3.10-3.12 with pip and venv, then retry.'}
    }
    $script:SelectedPython=$python
    return 0
}
if ($MyInvocation.InvocationName -eq '.') {return}
try {
    # Extract All creates the kit folder. Refuse flattened installs in shared locations.
    $actual = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
    $downloads = (Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -Name '{374DE290-123F-4565-9164-39C4925E467B}' -ErrorAction SilentlyContinue).'{374DE290-123F-4565-9164-39C4925E467B}'
    $shared = @($HOME, "$HOME\Downloads", [Environment]::GetFolderPath('DesktopDirectory'), [Environment]::GetFolderPath('MyDocuments'), [IO.Path]::GetPathRoot($actual), $env:TEMP)
    if ($downloads) { $shared += [Environment]::ExpandEnvironmentVariables($downloads) }
    foreach ($folder in $shared) {
        if ($folder -and $actual -eq $folder.TrimEnd('\')) {
            throw 'Extract the whole ZIP including the PolyStrata-Companion-Kit folder. Setup will not install directly into a shared folder.'
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $actual 'KIT-VERSION.txt') -PathType Leaf)) { throw 'Incomplete installation. Extract the entire release ZIP.' }
    if ($args[0] -eq 'DriverOnly') {exit (Install-DisplayUpdate)}
    $profileName=$args[0]
    $parameters=@($args | Select-Object -Skip 1)
    $rc=Start-Companion $profileName $parameters
    if ($rc -ne 0 -or $parameters -contains '--check-only') {exit $rc}
    if ($parameters -notcontains '--config-only' -and -not (Test-Path -LiteralPath (Join-Path $actual '.git'))) {
        & $script:SelectedPython -I -B -u (Join-Path $PSScriptRoot 'updater.py') --startup
        if ($LASTEXITCODE -eq 10) {
            Write-Host 'Press Enter to close this window.'
            [void][Console]::ReadLine()
            exit 0
        }
        if ($LASTEXITCODE -ne 0) {exit 1}
    }
    & $script:SelectedPython -B -u (Join-Path $PSScriptRoot 'companion.py') $profileName @parameters
    exit $LASTEXITCODE
} catch {
    Write-Host "Setup error: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
