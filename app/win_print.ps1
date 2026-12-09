# Prints one picture on a normal Windows printer (inkjet/laser), receipt width about 80 mm, centered.
# Used by the Windows test copy only. Called with fixed arguments by app/printer.py.
param([Parameter(Mandatory=$true)][string]$Printer, [Parameter(Mandatory=$true)][string]$Image, [switch]$Fit)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile($Image)
try {
    $pd = New-Object System.Drawing.Printing.PrintDocument
    $pd.PrinterSettings.PrinterName = $Printer
    if (-not $pd.PrinterSettings.IsValid) { throw "Printer '$Printer' was not found in Windows." }
    $pd.DocumentName = "RNF receipt"
    $pd.add_PrintPage({
        param($sender, $e)
        $pageW = $e.PageBounds.Width; $pageH = $e.PageBounds.Height     # 1/100 inch
        if ($Fit) {                                                      # photo paper: the picture is already page-shaped
            $w = [double]$pageW; $h = $w * $img.Height / $img.Width
            if ($h -gt $pageH) { $h = [double]$pageH; $w = $h * $img.Width / $img.Height }
            $x = ($pageW - $w) / 2.0; $y = ($pageH - $h) / 2.0
            $e.Graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $e.Graphics.DrawImage($img, [single]$x, [single]$y, [single]$w, [single]$h)
            $e.HasMorePages = $false
            return
        }
        $w = 315.0                                                       # 80 mm
        $h = $w * $img.Height / $img.Width
        $maxH = $pageH - 120
        if ($h -gt $maxH) { $w = $w * $maxH / $h; $h = $maxH }
        $x = ($pageW - $w) / 2.0
        $e.Graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $e.Graphics.DrawImage($img, [single]$x, [single]60, [single]$w, [single]$h)
        $e.HasMorePages = $false
    }.GetNewClosure())
    $pd.Print()
} finally {
    $img.Dispose()
}
