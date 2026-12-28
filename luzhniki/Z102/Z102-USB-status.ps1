& {
  Get-CimInstance Win32_SerialPort | Format-Table DeviceID,Name
  $port = (Read-Host 'Порт Z102, например COM3').Trim()
  if ($port -notmatch '^COM\d+$') {return}
  $p = [IO.Ports.SerialPort]::new($port,115200)
  $p.ReadTimeout = 3000
  $p.WriteTimeout = 1500
  try {
    $p.Open()
    Start-Sleep -Seconds 3
    $p.DiscardInBuffer()
    $p.WriteLine('')
    foreach ($i in 1..60) {
      $p.WriteLine('ZINFO')
      $line = $p.ReadLine()
      if ($line -match '^OMZ102 ') {
        ($line.Trim() -split ' ' -match '^(OMZ102$|\d+$|(?:dmx_frames|scene|dimmer|active|kind|triggers|radarOnline|occupied|targets|link|wireFrames|gaps)=)') -join ' '
      }
      Start-Sleep -Milliseconds 500
    }
  } finally { $p.Dispose() }
}
