param(
    [ValidatePattern('^COM[0-9]+$')][string]$Port,
    [ValidateSet(0,1)][int]$Phy=1,
    [switch]$Replace,
    [switch]$CheckOnly
)
$ErrorActionPreference='Stop'
function Read-Z102Status([object]$Device, [int]$Attempts=6) {
    for ($i=0;$i -lt $Attempts;$i++) {
        $Device.WriteLine("")
        $Device.WriteLine("ZINFO")
        $end=[DateTime]::UtcNow.AddSeconds(1.8)
        while ([DateTime]::UtcNow -lt $end) {
            try { $line=$Device.ReadLine().Trim() } catch [TimeoutException] { continue }
            if ($line -match '^OMZ102 (\d+) configured=([01]) phy=([01]) tx=18 ip=([0-9.]+) wss=([01]) trial=([01]) dmx_frames=(\d+) clock=([01])\b') {
                return [pscustomobject]@{Version=[int]$Matches[1];Config=[int]$Matches[2];Phy=[int]$Matches[3];IP=$Matches[4];Link=[int]$Matches[5];Trial=[int]$Matches[6];Frames=$Matches[7];Clock=[int]$Matches[8]}
            }
        }
    }
    throw 'Плата OMZ102 не ответила. Проверьте порт, USB-кабель данных и закройте монитор порта.'
}
function Show-Z102Report([object]$Report) {
    Write-Host ("Z102 v{0}   IP {1}   PHY {2}   Настройки {3}   Часы {4}   WSS {5}   DMX {6}" -f $Report.Version,$Report.IP,$Report.Phy,$Report.Config,$Report.Clock,$Report.Link,$Report.Frames)
}
function Write-Z102Binding([object]$Device,[string]$Secret,[int]$Address) {
    if ($Secret -cnotmatch '^[a-f0-9]{64}$') { throw 'Проверьте файл device.txt из комплекта.' }
    $data=[ordered]@{host="show.omelchak.com";port=443;phy=$Address;ca="";token=$Secret}
    $Device.WriteLine('ZCFG '+($data|ConvertTo-Json -Compress))
    $end=[DateTime]::UtcNow.AddSeconds(15)
    while ([DateTime]::UtcNow -lt $end) {
        try { $answer=$Device.ReadLine().Trim() } catch [TimeoutException] {continue}
        if ($answer -ceq 'ZCFG OK') { return }
        if ($answer -ceq 'ZCFG REJECTED') {throw 'Настройки отклонены платой.'}
    }
    throw 'Нет подтверждения. Запустите проверку ещё раз и посмотрите состояние, прежде чем повторять запись.'
}
function Invoke-Z102Binding {
    $available=[IO.Ports.SerialPort]::GetPortNames()
    if (-not $available) {throw 'Нет доступных COM-портов. Проверьте USB и драйвер.'}
    Write-Host "Доступные порты: $($available -join ', ')"
    $choice=$Port
    if (-not $choice) {$choice=(Read-Host 'Введите порт платы, например COM3').Trim().ToUpperInvariant()}
    if ($choice -notmatch '^COM[0-9]+$' -or $choice -notin $available) {throw 'Нет такого порта.'}
    Write-Host 'При открытии USB возможен перезапуск платы. Согласуйте паузу света перед проверкой.'
    if ((Read-Host 'Для проверки введите OK') -ne 'OK') {return}
    $dev=[IO.Ports.SerialPort]::new($choice,115200,[IO.Ports.Parity]::None,8,[IO.Ports.StopBits]::One)
    $dev.DtrEnable=$false
    $dev.RtsEnable=$false
    $dev.ReadTimeout=450
    $dev.WriteTimeout=2500
    try {
        $dev.Open()
        Start-Sleep -Milliseconds 2400
        $dev.DiscardInBuffer()
        $report=Read-Z102Status $dev
        Show-Z102Report $report
        if ($CheckOnly) {return}
        if ($report.Version -lt 6 -or $report.Version -gt 11 -or $report.Trial) {throw 'Нужна штатная OMStudio v6–v11 вне пробного запуска.'}
        if ($report.Config -and -not $Replace) {
            if ($report.Link) {Write-Host 'Есть связь с сервером. Проверьте московскую точку в пульте.'}
            else {Write-Host 'Сервер уже задан. Проверьте Ethernet, DHCP, DNS и NTP. Для замены сервера нужна отдельная команда.'}
            return
        }
        Write-Host "Москва. Сервер show.omelchak.com, порт 443, PHY $Phy."
        Write-Host 'Z102 перезапустится. Питание V+ включится, возобновится DMX. При отсутствии сохранённых настроек яркость составит 180/255.'
        if ($report.Config) {Write-Host 'Предыдущие параметры сервера будут заменены.'}
        if ((Read-Host 'Для записи введите Z102') -ne 'Z102') {return}
        $code=(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'device.txt') -Raw -Encoding ASCII).Trim()
        Write-Z102Binding $dev $code $Phy
        Write-Host 'Параметры сохранены. Ожидаем перезапуск и соединение…'
        Start-Sleep -Seconds 5
        $end=[DateTime]::UtcNow.AddSeconds(75)
        while ([DateTime]::UtcNow -lt $end) {
            $report=Read-Z102Status $dev
            Show-Z102Report $report
            if ($report.Config -and $report.Link -and $report.Phy -eq $Phy) {Write-Host 'Готово. WSS подключён. Сообщите оператору.';return}
            Start-Sleep -Seconds 4
        }
        throw 'Связь не подтверждена. Сверьте IP, часы и WSS с инструкцией. Повторно прошивать не нужно.'
    } finally { $dev.Dispose() }
}
try {Invoke-Z102Binding} catch {Write-Host $_.Exception.Message -ForegroundColor Red;exit 1}
