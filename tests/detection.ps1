. (Join-Path $PSScriptRoot '..\setup.ps1')
function Get-CimInstance { param($ClassName) $script:mockCards }
function Read-Host {param($Prompt) '2'}
foreach ($case in @(@('6600 XT','hip2'),@('6900 XT','hip2'),@('7600','hip'),@('7800 XT','hip'),@('7900 XTX','hip'),@('9060 XT','hip4'),@('9070','hip4'))){
    $script:mockCards=@([pscustomobject]@{PNPDeviceID='PCI\VEN_1002&...';Name=('AMD Radeon RX '+$case[0])})
    if ((Select-Backend) -ne $case[1]) {throw "Wrong package for $case"}
}
$script:mockCards+=[pscustomobject]@{PNPDeviceID='PCI\VEN_10DE&...';Name='GTX 1650'}
if ((Select-Backend) -ne 'hip4') {throw 'AMD selection failed'}
$script:mockCards=@($script:mockCards[1])
if ((Select-Backend) -ne 'cuda') {throw 'CUDA selection failed'}
$script:mockCards=@([pscustomobject]@{PNPDeviceID='PCI\VEN_1002&...';Name='AMD Radeon RX 580'})
try {Select-Backend; throw 'Unexpected Polaris support'} catch {if ($_ -notmatch 'No supported discrete Radeon'){throw}}
Write-Host 'PASS Windows vendor and architecture selection'
