# Press a button of the real DotVoice main window through UI Automation, for checks on the
# installed app (e.g. the nav items '设置 Ctrl 5', '设备 Ctrl 3'). Usage:
#   pwsh -File tools\ui_nav.ps1 -Item '设置 Ctrl 5'
param([string]$Item)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$main = $A::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Children,
    (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, '点声 DotVoice')))
if (-not $main) { throw 'main window not found' }
$found = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, $Item)))
$target = $null
foreach ($e in $found) {
    $type = $e.Current.ControlType.ProgrammaticName
    if ($type -match 'Button|ListItem|Hyperlink|TabItem|MenuItem') { $target = $e; break }
}
if (-not $target) { throw "no clickable '$Item' (found $($found.Count))" }
"invoking '$Item' ($($target.Current.ControlType.ProgrammaticName))"
$pattern = $null
if ($target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) { $pattern.Invoke() }
elseif ($target.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) { $pattern.Select() }
else { throw 'not invokable' }
