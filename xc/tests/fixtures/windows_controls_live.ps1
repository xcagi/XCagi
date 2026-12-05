$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework

function New-TestWindow($title) {
    $w = New-Object System.Windows.Window
    $w.Title = $title
    # Cover the runner's full primary screen so the tray clock and system
    # notifications behind the fixture cannot invalidate its screenshot.
    $w.WindowStyle = 'None'
    $w.ResizeMode = 'NoResize'
    $w.Width = [System.Windows.SystemParameters]::PrimaryScreenWidth
    $w.Height = [System.Windows.SystemParameters]::PrimaryScreenHeight
    $w.Left = 0
    $w.Top = 0
    $w.WindowStartupLocation = 'Manual'
    $w.Topmost = $true
    $w.Content = New-Object System.Windows.Controls.Canvas
    $heading = New-Object System.Windows.Controls.TextBlock
    $heading.Text = $title
    [System.Windows.Controls.Canvas]::SetLeft($heading, 20)
    [System.Windows.Controls.Canvas]::SetTop($heading, 15)
    [void]$w.Content.Children.Add($heading)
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
