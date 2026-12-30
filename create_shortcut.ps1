# Creates "iPhone Music Transfer.lnk" (with the apple icon) in this folder.
$dir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$lnk  = Join-Path $dir "iPhone Music Transfer.lnk"
$sh   = New-Object -ComObject WScript.Shell
$s    = $sh.CreateShortcut($lnk)
$s.TargetPath       = Join-Path $env:WINDIR "System32\wscript.exe"
$s.Arguments        = '"' + (Join-Path $dir "launch_hidden.vbs") + '"'
$s.WorkingDirectory = $dir
$s.IconLocation     = (Join-Path $dir "apple_transfer.ico") + ",0"
$s.Description      = "Transfer songs to iPhone via Apple Music"
$s.Save()
Write-Host "Created $lnk"
