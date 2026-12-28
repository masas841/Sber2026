$ErrorActionPreference='Stop'
$scriptFile=(Resolve-Path "$PSScriptRoot/../tools/Connect-Z102.ps1").Path
$errors=$null
$tokens=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile($scriptFile,[ref]$tokens,[ref]$errors)
if($errors.Count){throw $errors[0].Message}
$functions=$ast.FindAll({param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst]},$false)
foreach($f in $functions) { . ([ScriptBlock]::Create($f.Extent.Text)) }
class TestZ102Serial {
    [string]$command
    [string]$result='OK'
    [void] WriteLine([string]$line){$this.command=$line}
    [string] ReadLine(){
        if($this.command -eq 'ZINFO'){
            return 'OMZ102 6 configured=0 phy=1 tx=18 ip=0.0.0.0 wss=0 trial=0 dmx_frames=18934 clock=0 mode=all cooldown=1500'
        }
        return 'ZCFG '+$this.result
    }
}
$fake=[TestZ102Serial]::new()
$report=Read-Z102Status $fake
if ($report.Version -ne 6 -or $report.Config -ne 0 -or $report.Trial -ne 0 -or $report.Frames -ne '18934'){throw 'unable to parse v6'}
foreach($addr in 0,1){
    Write-Z102Binding $fake ('b'*64) $addr
    $packet=$fake.command.Substring(5) | ConvertFrom-Json
    if (-not $fake.command.StartsWith('ZCFG ') -or $packet.host -ne 'show.omelchak.com' -or $packet.port -ne 443 -or $packet.phy -ne $addr -or $packet.ca -ne '' -or $packet.token -cne ('b'*64)){throw 'bad config'}
}
$fake.result='REJECTED'
$caught=$false
try {Write-Z102Binding $fake ('a'*64) 1} catch {$caught=$true}
if(-not $caught){throw 'rejection not detected'}
Write-Output "PASS Windows serial simulator v6, PHY 0/1, ZCFG OK and REJECTED"
