$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework

# A visible owner gives the Windows common dialog the foreground on the interactive runner.
# Its full-screen background also keeps the system tray out of the approved screenshot.
$owner = New-Object System.Windows.Window
$owner.Title = 'XCAGI desktop export fixture'
$owner.WindowStyle = 'None'
$owner.ResizeMode = 'NoResize'
$owner.Width = [System.Windows.SystemParameters]::PrimaryScreenWidth
$owner.Height = [System.Windows.SystemParameters]::PrimaryScreenHeight
$owner.WindowStartupLocation = 'Manual'
$owner.Left = 0
$owner.Top = 0
$owner.Topmost = $true
$owner.Show()
try {
    [void]$owner.Activate()
    $dialog = New-Object Microsoft.Win32.SaveFileDialog
    $dialog.Title = $env:XCAGI_SAVE_DIALOG_TITLE
    $dialog.InitialDirectory = $env:XCAGI_SAVE_DIALOG_INITIAL
    $dialog.DefaultExt = '.txt'
    $dialog.Filter = 'Text documents (*.txt)|*.txt'
    [IO.File]::WriteAllText($env:XCAGI_SAVE_DIALOG_READY, [string]$PID)
    if (-not $dialog.ShowDialog($owner)) { throw 'Save As was cancelled' }

    # The fixture only writes the host-issued filename in its own temporary Computer Use store.
    $destination = [IO.Path]::GetFullPath($dialog.FileName)
    $outputRoot = [IO.Path]::Combine($env:XCAGI_SAVE_DIALOG_ROOT, 'computer-use')
    if (-not $destination.StartsWith(($outputRoot + '\'), [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetFileName([IO.Path]::GetDirectoryName($destination)) -ne 'save-as' -or
        [IO.Path]::GetFileName($destination) -notmatch '^[a-f0-9]{64}\.txt$') {
        throw 'Unexpected Save As output location'
    }
    $stream = [IO.File]::Open($destination, [IO.FileMode]::CreateNew)
    try {
        $bytes = [Text.Encoding]::ASCII.GetBytes("native dialog export`n")
        $stream.Write($bytes, 0, $bytes.Length)
    } finally {
        $stream.Dispose()
    }
} finally {
    $owner.Close()
}
