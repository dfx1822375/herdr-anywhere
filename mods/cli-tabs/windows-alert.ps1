param(
    [Parameter(Mandatory)][ValidateSet('blocked', 'done')][string]$Alert,
    [Parameter(Mandatory)][string]$AgentLabel,
    [string]$Terminal = '',
    [string]$ApprovalToken = '',
    [string]$ApprovalDetails = ''
)

$ErrorActionPreference = 'Stop'
$isApproval = $ApprovalToken.Length -gt 0
if ($isApproval) {
    if ($ApprovalToken -cnotmatch '\A[0-9a-f]{40}\z' -or $Terminal -cnotmatch '\Awsl/t[0-9a-z]{1,24}\z' -or $ApprovalDetails.Length -gt 192) {
        throw 'Invalid Herdr approval request'
    }
    $details = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ApprovalDetails)).Split([char]10)
    if ($details.Count -ne 2 -or $details[0] -notmatch '\A[ -~]{1,68}\z' -or $details[1] -notmatch '\A/[ -~]{0,53}\z') {
        throw 'Invalid Herdr approval details'
    }
}
[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotifier,Windows.UI.Notifications,ContentType=WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotification,Windows.UI.Notifications,ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime] | Out-Null

# Ensure per-user protocol handler so clicking the Windows toast (or Action Center entry)
# restores Herdr and jumps straight to the agent session with zero console flash.
$protoBase = 'HKCU:\Software\Classes\herdr-alert'
$protoCmdPath = Join-Path $protoBase 'shell\open\command'
$exePath = Join-Path $PSScriptRoot 'focus-alert.exe'
$vbsPath = Join-Path $PSScriptRoot 'focus-alert.vbs'
$wscriptPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
if ($isApproval -and !(Test-Path $exePath -PathType Leaf)) { throw 'Approval handler unavailable' }
$desiredCmd = if (Test-Path $exePath) {
    "`"$exePath`" `"%1`""
} else {
    "`"$wscriptPath`" //B //Nologo `"$vbsPath`" `"%1`""
}
try {
    $currentCmd = (Get-ItemProperty -Path $protoCmdPath -Name '(default)' -ErrorAction SilentlyContinue).'(default)'
    if ($currentCmd -ne $desiredCmd) {
        New-Item -Path $protoCmdPath -Force | Out-Null
        Set-ItemProperty -Path $protoBase -Name '(default)' -Value 'URL:Herdr Alert Protocol'
        Set-ItemProperty -Path $protoBase -Name 'URL Protocol' -Value ''
        Set-ItemProperty -Path $protoCmdPath -Name '(default)' -Value $desiredCmd
    }
} catch {
    if ($isApproval) { throw }
    # Still show non-interactive alerts even if registry write is blocked.
}

$launchUri = if (-not [string]::IsNullOrWhiteSpace($Terminal)) {
    'herdr-alert://focus?terminal=' + [Uri]::EscapeDataString($Terminal.Trim())
} else {
    'herdr-alert://focus'
}

$appId = Join-Path $env:LOCALAPPDATA 'Programs\herdr-app\herdr-app.exe'
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
if ($isApproval) {
    $launchUri = 'herdr-alert://approval/' + $ApprovalToken + '/review?terminal=' + [Uri]::EscapeDataString($Terminal)
    $xml.LoadXml('<toast activationType="protocol"><visual><binding template="ToastGeneric"><text/><text hint-maxLines="3"/><text hint-maxLines="2"/></binding></visual><actions><action content="仅允许本次" activationType="protocol"/><action content="拒绝" activationType="protocol"/><action content="查看会话" activationType="protocol"/></actions><audio silent="true"/></toast>')
    $actions = $xml.GetElementsByTagName('action')
    $actions.Item(0).SetAttribute('arguments', 'herdr-alert://approval/' + $ApprovalToken + '/allow')
    $actions.Item(1).SetAttribute('arguments', 'herdr-alert://approval/' + $ApprovalToken + '/deny')
    $actions.Item(2).SetAttribute('arguments', $launchUri)
    $text = $xml.GetElementsByTagName('text')
    $text.Item(0).AppendChild($xml.CreateTextNode("$AgentLabel · 权限确认")) | Out-Null
    $text.Item(1).AppendChild($xml.CreateTextNode($details[0])) | Out-Null
    $text.Item(2).AppendChild($xml.CreateTextNode('目录 ' + $details[1])) | Out-Null
} else {
    $xml.LoadXml('<toast activationType="protocol"><visual><binding template="ToastGeneric"><text/><text/></binding></visual><actions><action content="跳转到会话" activationType="protocol"/></actions><audio silent="true"/></toast>')
    $xml.GetElementsByTagName('action').Item(0).SetAttribute('arguments', $launchUri)
    $text = $xml.GetElementsByTagName('text')
    $message = if ($Alert -eq 'blocked') { '需要你确认' } else { '任务已完成' }
    $text.Item(0).AppendChild($xml.CreateTextNode($AgentLabel)) | Out-Null
    $text.Item(1).AppendChild($xml.CreateTextNode($message)) | Out-Null
}
$xml.DocumentElement.SetAttribute('launch', $launchUri)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$toast.Group = if ($isApproval) { 'herdr-permission' } else { 'herdr-agent' }
$toast.Tag = [Guid]::NewGuid().ToString('N').Substring(0, 16)
$toast.ExpirationTime = if ($isApproval) { [DateTimeOffset]::Now.AddSeconds(20) } else { [DateTimeOffset]::Now.AddMinutes(30) }
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)
if ($isApproval -and $notifier.Setting.ToString() -ne 'Enabled') { throw 'Windows notifications are disabled' }
$notifier.Show($toast)
if ($isApproval) {
    try {
        Start-Process -FilePath $appId -ArgumentList 'do', 'cli-alert-history.refresh-approvals' -WindowStyle Hidden
    } catch {
        # The pending request can still be answered from the Windows toast.
    }
}
