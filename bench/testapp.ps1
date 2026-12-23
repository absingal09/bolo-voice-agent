# A window with known controls. It logs what it receives, on the same clock Python uses.
param([string]$Log, [int]$MoveEveryMs = 0, [switch]$Background)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Name Dpi -Namespace Win -MemberDefinition '[DllImport("shcore.dll")] public static extern int SetProcessDpiAwareness(int v);'
[void][Win.Dpi]::SetProcessDpiAwareness(2)
Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition 'public class QuietForm : System.Windows.Forms.Form { protected override bool ShowWithoutActivation { get { return true; } } }'
$writer = New-Object IO.StreamWriter((New-Object IO.FileStream($Log, 'Create', 'Write', 'ReadWrite')))
$writer.AutoFlush = $true
function Write-Event($kind, $name) {
    $seconds = [Diagnostics.Stopwatch]::GetTimestamp() / [Diagnostics.Stopwatch]::Frequency
    $writer.WriteLine(('{0:F6}' -f $seconds) + "`t$kind`t$name")
}
$form = New-Object $(if ($Background) { 'QuietForm' } else { 'Windows.Forms.Form' }) -Property @{ Text = 'Agent Test Window'; Width = 1100; Height = 720; TopMost = (-not $Background); StartPosition = 'CenterScreen' }
$font = New-Object Drawing.Font('Segoe UI', 11)
$controls = @()
foreach ($name in 'Back', 'Next', 'Refresh', 'Downloads', 'Settings', 'Save', 'Save As', 'Print', 'Share', 'Help', 'Copy', 'Delete') {
    $button = New-Object Windows.Forms.Button -Property @{ Text = $name; Width = 170; Height = 50; Font = $font }
    $button.Add_MouseDown({ Write-Event 'click' $this.Text })
    $controls += $button
}
$check = New-Object Windows.Forms.CheckBox -Property @{ Text = 'Dark mode'; Width = 170; Height = 50; Font = $font }
$check.Add_MouseDown({ Write-Event 'click' $this.Text })
$controls += $check
$box = New-Object Windows.Forms.TextBox -Property @{ Width = 170; Font = $font; AccessibleName = 'Search' }
$box.Add_TextChanged({ $script:typedAt = [DateTime]::Now; if ($this.Text) { Write-Event 'text' $this.Text } })
$controls += $box
$form.Controls.AddRange($controls)
$random = New-Object Random(7)
function Set-Layout {
    $cells = 0..19 | Sort-Object { $random.Next() }
    for ($i = 0; $i -lt $controls.Count; $i++) {
        $controls[$i].Location = New-Object Drawing.Point((40 + ($cells[$i] % 5) * 205), (40 + [Math]::Floor($cells[$i] / 5) * 150))
    }
    Write-Event 'moved' ''
}
Set-Layout
# Empty the box again shortly after typing, so each command starts from the same state.
$cleaner = New-Object Windows.Forms.Timer -Property @{ Interval = 100 }
$cleaner.Add_Tick({ if ($box.Text -and ([DateTime]::Now - $script:typedAt).TotalMilliseconds -gt 700) { $box.Clear(); [void]$controls[0].Focus() } })
$cleaner.Start()
if ($MoveEveryMs) {
    $timer = New-Object Windows.Forms.Timer -Property @{ Interval = $MoveEveryMs }
    $timer.Add_Tick({ Set-Layout })
    $timer.Start()
}
$form.Add_Shown({ if (-not $Background) { $this.Activate() }; Write-Event 'ready' $this.Handle })
[Windows.Forms.Application]::Run($form)
$writer.Close()
