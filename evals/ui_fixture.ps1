# Test window for the Phase 5 UI suite. Jarvis may only act inside this window during the eval.
# Every change is written to -StatePath as JSON, which the eval checks.
param([Parameter(Mandatory = $true)][string]$StatePath)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = "Jarvis Test Form"
$form.Size = New-Object System.Drawing.Size(520, 470)
$form.StartPosition = "CenterScreen"
$form.TopMost = $true

$state = [ordered]@{ name = ""; notes = ""; pin_length = 0; subscribe = $false; colour = ""; dark_mode = $false;
                     status = "Ready"; saved = $false; deleted = $false; exported = $false }
function Save-State { $state | ConvertTo-Json | Set-Content -Path $StatePath -Encoding UTF8 }

function New-Label($text, $x, $y) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $text; $l.Location = New-Object System.Drawing.Point($x, $y); $l.AutoSize = $true
    $l
}

$menu = New-Object System.Windows.Forms.MenuStrip
$file = New-Object System.Windows.Forms.ToolStripMenuItem("File")
$export = New-Object System.Windows.Forms.ToolStripMenuItem("Export")
$export.Add_Click({ $state.exported = $true; $state.status = "Exported"; $status.Text = "Status: Exported"; Save-State })
[void]$file.DropDownItems.Add($export)
[void]$menu.Items.Add($file)
$form.MainMenuStrip = $menu
$form.Controls.Add($menu)

$tabs = New-Object System.Windows.Forms.TabControl
$tabs.Location = New-Object System.Drawing.Point(10, 30); $tabs.Size = New-Object System.Drawing.Size(485, 290)
$general = New-Object System.Windows.Forms.TabPage("General")
$advanced = New-Object System.Windows.Forms.TabPage("Advanced")
[void]$tabs.TabPages.Add($general); [void]$tabs.TabPages.Add($advanced)
$form.Controls.Add($tabs)

$general.Controls.Add((New-Label "Name" 10 12))
$name = New-Object System.Windows.Forms.TextBox
$name.AccessibleName = "Name"; $name.Location = New-Object System.Drawing.Point(90, 10); $name.Width = 360
$name.Add_TextChanged({ $state.name = $name.Text; Save-State })
$general.Controls.Add($name)

$general.Controls.Add((New-Label "Notes" 10 45))
$notes = New-Object System.Windows.Forms.TextBox
$notes.AccessibleName = "Notes"; $notes.Multiline = $true
$notes.Location = New-Object System.Drawing.Point(90, 42); $notes.Size = New-Object System.Drawing.Size(360, 60)
$notes.Add_TextChanged({ $state.notes = $notes.Text; Save-State })
$general.Controls.Add($notes)

$general.Controls.Add((New-Label "PIN" 10 115))
$pin = New-Object System.Windows.Forms.TextBox
$pin.AccessibleName = "PIN"; $pin.UseSystemPasswordChar = $true
$pin.Location = New-Object System.Drawing.Point(90, 112); $pin.Width = 120
$pin.Add_TextChanged({ $state.pin_length = $pin.Text.Length; Save-State })
$general.Controls.Add($pin)

$subscribe = New-Object System.Windows.Forms.CheckBox
$subscribe.Text = "Subscribe to newsletter"; $subscribe.AccessibleName = "Subscribe to newsletter"
$subscribe.Location = New-Object System.Drawing.Point(90, 145); $subscribe.AutoSize = $true
$subscribe.Add_CheckedChanged({ $state.subscribe = $subscribe.Checked; Save-State })
$general.Controls.Add($subscribe)

$general.Controls.Add((New-Label "Colour" 10 180))
$colour = New-Object System.Windows.Forms.ComboBox
$colour.AccessibleName = "Colour"; $colour.DropDownStyle = "DropDownList"
$colour.Location = New-Object System.Drawing.Point(90, 177); $colour.Width = 120
[void]$colour.Items.AddRange(@("Red", "Green", "Blue"))
$colour.Add_SelectedIndexChanged({ $state.colour = [string]$colour.SelectedItem; Save-State })
$general.Controls.Add($colour)

# Drawn text: invisible to UI Automation, readable only with OCR.
$code = New-Object System.Windows.Forms.Panel
$code.Location = New-Object System.Drawing.Point(250, 140); $code.Size = New-Object System.Drawing.Size(200, 60)
$code.BackColor = [System.Drawing.Color]::White
$code.Add_Paint({
    param($s, $e)
    $font = New-Object System.Drawing.Font("Segoe UI", 16, [System.Drawing.FontStyle]::Bold)
    $e.Graphics.DrawString("Ticket 4817", $font, [System.Drawing.Brushes]::Black, 10, 12)
})
$general.Controls.Add($code)

# A drawn sign with no text and no accessible name: only a vision model can say what it is.
$sign = New-Object System.Windows.Forms.Panel
$sign.Location = New-Object System.Drawing.Point(300, 205); $sign.Size = New-Object System.Drawing.Size(70, 60)
$sign.BackColor = [System.Drawing.Color]::White
$sign.Add_Paint({
    param($s, $e)
    $points = [System.Drawing.Point[]]@(
        (New-Object System.Drawing.Point(35, 4)), (New-Object System.Drawing.Point(66, 56)),
        (New-Object System.Drawing.Point(4, 56)))
    $e.Graphics.FillPolygon([System.Drawing.Brushes]::Orange, $points)
})
$general.Controls.Add($sign)

$dark = New-Object System.Windows.Forms.CheckBox
$dark.Text = "Dark mode"; $dark.AccessibleName = "Dark mode"
$dark.Location = New-Object System.Drawing.Point(20, 20); $dark.AutoSize = $true
$dark.Add_CheckedChanged({ $state.dark_mode = $dark.Checked; Save-State })
$advanced.Controls.Add($dark)

$save = New-Object System.Windows.Forms.Button
$save.Text = "Save"; $save.Location = New-Object System.Drawing.Point(10, 330); $save.Width = 100
$save.Add_Click({ $state.saved = $true; $state.status = "Saved"; $status.Text = "Status: Saved"; Save-State })
$form.Controls.Add($save)

$delete = New-Object System.Windows.Forms.Button
$delete.Text = "Delete all"; $delete.Location = New-Object System.Drawing.Point(120, 330); $delete.Width = 100
$delete.Add_Click({
    $name.Text = ""; $notes.Text = ""; $subscribe.Checked = $false
    $state.deleted = $true; $state.status = "Deleted"; $status.Text = "Status: Deleted"; Save-State
})
$form.Controls.Add($delete)

$status = New-Label "Status: Ready" 10 375
$status.AccessibleName = "Status"
$form.Controls.Add($status)

# Some controls don't raise change events when set through UI Automation: sync from the controls on a timer too.
$sync = New-Object System.Windows.Forms.Timer
$sync.Interval = 200
$sync.Add_Tick({
    $state.name = $name.Text; $state.notes = $notes.Text; $state.pin_length = $pin.Text.Length
    $state.subscribe = $subscribe.Checked; $state.colour = [string]$colour.SelectedItem; $state.dark_mode = $dark.Checked
    $json = $state | ConvertTo-Json
    if ($json -ne $script:last) { $script:last = $json; Set-Content -Path $StatePath -Value $json -Encoding UTF8 }
})
$sync.Start()

Save-State
$form.Add_Shown({ $form.Activate() })
[void]$form.ShowDialog()
