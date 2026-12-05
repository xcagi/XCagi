$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework

function New-TestWindow($title) {
    $w = New-Object System.Windows.Window
    $w.Title = $title
    $w.Width = 480
    $w.Height = 240
    $w.Left = 40
    $w.Top = 40
    $w.WindowStartupLocation = 'Manual'
    $w.Topmost = $true
    $w.Content = New-Object System.Windows.Controls.Canvas
    return $w
}
function Add-TestButton($form, $id, $left, $effect) {
    $b = New-Object System.Windows.Controls.Button
    $b.Content = 'Record test click'
    $b.Width = 160
    $b.Height = 45
    [System.Windows.Automation.AutomationProperties]::SetAutomationId($b, $id)
    [System.Windows.Controls.Canvas]::SetLeft($b, $left)
    [System.Windows.Controls.Canvas]::SetTop($b, 65)
    $b.Add_Click({ [IO.File]::AppendAllText($env:XCAGI_UIA_EFFECT, "$effect`n") }.GetNewClosure())
    [void]$form.Content.Children.Add($b)
    return $b
}
function Publish-Handle($path, $form) {
    $handle = [System.Windows.Interop.WindowInteropHelper]::new($form).Handle.ToInt64()
    [IO.File]::WriteAllText("$path.tmp", [string]$handle)
    [IO.File]::Move("$path.tmp", $path)
}

$window = New-TestWindow 'XCagi UIA test'
$button = Add-TestButton $window 'RecordTestClick' 20 'original'
$window.Add_ContentRendered({
    [void]$window.Activate()
    Publish-Handle $env:XCAGI_UIA_READY $window
})
$timer = New-Object System.Windows.Threading.DispatcherTimer
$timer.Interval = [TimeSpan]::FromMilliseconds(50)
$timer.Add_Tick({
    if (-not [IO.File]::Exists($env:XCAGI_UIA_CHANGE)) { return }
    $timer.Stop()
    $target = $window
    switch ([IO.File]::ReadAllText($env:XCAGI_UIA_CHANGE)) {
        'move' { [System.Windows.Controls.Canvas]::SetLeft($button, 255) }
        'duplicate' { [void](Add-TestButton $window 'OtherButton' 255 'duplicate') }
        'other-window' {
            $target = New-TestWindow 'XCagi UIA second document'
            [void](Add-TestButton $target 'RecordTestClick' 20 'other-window')
            $target.Owner = $window
            $target.Show()
            [void]$target.Activate()
        }
        default { throw 'Unknown fixture change' }
    }
    $target.UpdateLayout()
    Publish-Handle $env:XCAGI_UIA_CHANGED $target
})
$timer.Start()
[void]$window.ShowDialog()
