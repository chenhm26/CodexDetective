# Package the approved transparent artwork as PNG and multi-resolution Windows ICO.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$assets = Join-Path $PSScriptRoot '..\assets'
$art = [System.Drawing.Image]::FromFile((Join-Path $assets 'detective.png'))
$sizes = 16,20,24,32,40,48,64,96,128,256
$images = @{}
try {
    foreach ($size in $sizes) {
        $icon = [System.Drawing.Bitmap]::new($size,$size)
        $gfx = [System.Drawing.Graphics]::FromImage($icon)
        $buffer = [IO.MemoryStream]::new()
        try {
            $gfx.InterpolationMode = 'HighQualityBicubic'
            $gfx.PixelOffsetMode = 'HighQuality'
            $gfx.DrawImage($art,0,0,$size,$size)
            $icon.Save($buffer,[System.Drawing.Imaging.ImageFormat]::Png)
            $images[$size] = $buffer.ToArray()
        } finally {
            $buffer.Dispose()
            $gfx.Dispose()
            $icon.Dispose()
        }
    }
} finally { $art.Dispose() }
[IO.File]::WriteAllBytes((Join-Path $PSScriptRoot '..\preview\public\detective.png'),$images[128])
$writer = [IO.BinaryWriter]::new([IO.File]::Create((Join-Path $assets 'detective.ico')))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    foreach ($size in $sizes) {
        $writer.Write([byte]($size % 256))
        $writer.Write([byte]($size % 256))
        $writer.Write([uint16]0)
        $writer.Write([uint16]1)
        $writer.Write([uint16]32)
        $writer.Write([int]$images[$size].Length)
        $writer.Write([int]$offset)
        $offset += $images[$size].Length
    }
    foreach ($size in $sizes) { $writer.Write([byte[]]$images[$size]) }
} finally { $writer.Dispose() }
