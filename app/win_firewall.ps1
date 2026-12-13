# Lets phones on the same Wi-Fi reach the booth's share port (digital copy, Video Guestbook) through Windows Firewall.
# Used by the Windows test copy only. Called by app/winfirewall.py with one argument: a request file it wrote.
#   -Check   read only (no admin rights needed): prints a JSON line with what is allowed and what is blocked
#   (none)   fix (needs admin rights): one inbound allow rule for TCP <port> on every network type, replacing the
#            booth's old rule, and turns off (does not delete) inbound block rules for the booth's own Python.
#            A block rule wins over every allow rule, and Windows makes one for python.exe when its first
#            "allow access?" question is closed, or answered for the other network type (Private or Public).
#   -Remove  removes the booth's rules (uninstall; no request file needed); block rules stay as they are
# The request file holds: {"port": 8080, "programs": ["C:\\...\\python.exe", ...], "result": "C:\\...\\result.json"}
# UNVERIFIED on real Windows.
param([string]$Request = "", [switch]$Check, [switch]$Remove)
$ErrorActionPreference = "Stop"
$Group = "RNF Booth"
$Name = "RNF Booth share port (phones get the digital copy)"
$out = [ordered]@{ ok = $false; port = 0; rule_ports = @(); blocked = 0; unblocked = 0; firewall_on = @(); error = "" }
$resultPath = ""

function Same-Path([string]$a, [string]$b) {
    try {
        $x = [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($a))
        $y = [System.IO.Path]::GetFullPath($b)
        return [string]::Equals($x, $y, [System.StringComparison]::OrdinalIgnoreCase)
    } catch { return $false }
}

function Block-Rules([string[]]$progs) {
    # inbound block rules that are on and point at one of the booth's Python programs
    if (-not $progs -or $progs.Count -eq 0) { return @() }
    $filters = @(Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue | Where-Object {
        $p = $_.Program
        if (-not $p -or $p -eq "Any") { return $false }
        foreach ($q in $progs) { if (Same-Path $p $q) { return $true } }
        return $false
    })
    if ($filters.Count -eq 0) { return @() }
    return @($filters | Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object {
        $_.Enabled -eq "True" -and $_.Direction -eq "Inbound" -and $_.Action -eq "Block" })
}

function Rule-Ports() {
    $ports = @()
    $rules = @(Get-NetFirewallRule -Group $Group -ErrorAction SilentlyContinue | Where-Object {
        $_.Enabled -eq "True" -and $_.Direction -eq "Inbound" -and $_.Action -eq "Allow" })
    foreach ($r in $rules) {
        $pf = $r | Get-NetFirewallPortFilter
        if ($pf.Protocol -eq "TCP") { foreach ($lp in @($pf.LocalPort)) { $ports += [string]$lp } }
    }
    return ,$ports
}

try {
    if (-not $Request) {
        if (-not $Remove) { throw "No request file." }
        $req = [pscustomobject]@{ port = 0; programs = @(); result = "" }
    } else {
        $req = Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    $port = [int]$req.port
    if (-not $Remove -and ($port -lt 1024 -or $port -gt 65535)) { throw "The share port must be 1024 to 65535." }
    $out.port = $port
    $resultPath = [string]$req.result
    # only the booth's own Python programs, never anything else
    $progs = @()
    foreach ($p in @($req.programs)) {
        $s = [string]$p
        if (-not $s -or -not [System.IO.Path]::IsPathRooted($s)) { continue }
        $leaf = [System.IO.Path]::GetFileName($s).ToLowerInvariant()
        if ($leaf -ne "python.exe" -and $leaf -ne "pythonw.exe") { continue }
        if (Test-Path -LiteralPath $s -PathType Leaf) { $progs += $s }
    }

    if ($Check) {
        $out.rule_ports = Rule-Ports
        $out.blocked = @(Block-Rules $progs).Count
    } elseif ($Remove) {
        Get-NetFirewallRule -Group $Group -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    } else {
        Get-NetFirewallRule -Group $Group -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        New-NetFirewallRule -DisplayName $Name -Group $Group -Direction Inbound -Action Allow -Protocol TCP `
            -LocalPort $port -Profile Any -Description "Phones on the same Wi-Fi open the photo link on this port." | Out-Null
        foreach ($r in @(Block-Rules $progs)) { Disable-NetFirewallRule -Name $r.Name; $out.unblocked++ }
        $out.rule_ports = Rule-Ports
        $out.blocked = @(Block-Rules $progs).Count
    }
    $out.firewall_on = @(Get-NetFirewallProfile -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq "True" } | ForEach-Object { [string]$_.Name })
    $out.ok = $true
} catch {
    $out.error = [string]$_.Exception.Message
}

$json = $out | ConvertTo-Json -Compress
if ($resultPath -and -not $Check) { Set-Content -LiteralPath $resultPath -Value $json -Encoding UTF8 }
Write-Output $json
if ($out.ok) { exit 0 } else { exit 1 }
