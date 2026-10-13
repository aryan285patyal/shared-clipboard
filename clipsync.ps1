# Text clipboard sync: Windows (Deskflow server) <-> Linux (aryan-lab).
# Connects to clipsync.py running on the Linux machine and keeps both clipboards in sync.
# Run:  powershell -ExecutionPolicy Bypass -File clipsync.ps1
#
# Wire format: 4-byte big-endian length + payload.
#   first frame: "AUTH <key>"; then both ways: "T" + UTF-8 text (LF line endings)

$LinuxHost = "192.168.0.241"   # IP of the Linux machine (or try "aryan-lab.local")
$Port      = 24802
$KeyFile   = Join-Path $PSScriptRoot "clipsync.key"   # same contents as ~/clipsync/.key on Linux
$PollMs    = 400
$MaxFrame  = 10MB

$utf8 = New-Object System.Text.UTF8Encoding($false)

if (-not (Test-Path $KeyFile)) { Write-Host "missing key file: $KeyFile"; exit 1 }
$Key = (Get-Content -Raw $KeyFile).Trim()

function Log($msg) { Write-Host ("{0} {1}" -f (Get-Date -Format "HH:mm:ss"), $msg) }

function Read-Clip {
    try {
        $t = Get-Clipboard -Raw -ErrorAction Stop
        if ($null -eq $t) { return $null }   # empty or not text
        return ($t -replace "`r`n", "`n")
    } catch { return $null }                 # clipboard briefly locked by another app
}

function Write-Clip($text) {
    for ($i = 0; $i -lt 5; $i++) {
        try { Set-Clipboard -Value ($text -replace "`n", "`r`n") -ErrorAction Stop; return }
        catch { Start-Sleep -Milliseconds 100 }
    }
    Log "failed to set clipboard"
}

function Send-Frame($stream, [byte[]]$payload) {
    $len = [BitConverter]::GetBytes([int]$payload.Length)
    [Array]::Reverse($len)
    $stream.Write($len, 0, 4)
    $stream.Write($payload, 0, $payload.Length)
    $stream.Flush()
}

$client = $null
$stream = $null
$buf    = New-Object System.Collections.Generic.List[byte]
$last   = Read-Clip   # don't push whatever is already on the clipboard at startup
$chunk  = New-Object byte[] 65536

function Disconnect($reason) {
    Log "disconnected: $reason"
    if ($script:client) { $script:client.Close() }
    $script:client = $null; $script:stream = $null; $script:buf.Clear()
    Start-Sleep -Seconds 3   # don't hammer the Linux side (e.g. when the key is wrong)
}

Log "clipsync starting; target $LinuxHost`:$Port"

while ($true) {
    if (-not $client) {
        try {
            $c = New-Object System.Net.Sockets.TcpClient
            if (-not $c.ConnectAsync($LinuxHost, $Port).Wait(3000)) { throw "timed out" }
            $client = $c
            $client.Client.SetSocketOption([System.Net.Sockets.SocketOptionLevel]::Socket,
                [System.Net.Sockets.SocketOptionName]::KeepAlive, $true)
            $stream = $client.GetStream()
            Send-Frame $stream $utf8.GetBytes("AUTH $Key")
            Log "connected"
        } catch {
            if ($c) { $c.Close() }
            $client = $null
            Start-Sleep -Seconds 3
            continue
        }
    }

    try {
        # Incoming data, or a closed connection (readable with nothing to read)
        if ($client.Client.Poll(0, [System.Net.Sockets.SelectMode]::SelectRead)) {
            if ($client.Available -eq 0) { Disconnect "closed by peer"; continue }
            while ($client.Available -gt 0) {
                $n = $stream.Read($chunk, 0, $chunk.Length)
                if ($n -le 0) { break }
                $buf.AddRange([System.ArraySegment[byte]]::new($chunk, 0, $n))
            }
            while ($buf.Count -ge 4) {
                $hdr = $buf.GetRange(0, 4).ToArray()
                [Array]::Reverse($hdr)
                $len = [BitConverter]::ToInt32($hdr, 0)
                if ($len -lt 0 -or $len -gt $MaxFrame) { throw "bad frame length $len" }
                if ($buf.Count -lt 4 + $len) { break }
                $frame = $buf.GetRange(4, $len).ToArray()
                $buf.RemoveRange(0, 4 + $len)
                if ($len -ge 1 -and $frame[0] -eq [byte][char]'T') {
                    $text = $utf8.GetString($frame, 1, $len - 1)
                    if ($text -cne $last) {
                        Write-Clip $text
                        $last = $text
                        Log "received $($text.Length) chars from Linux"
                    }
                }
            }
        }

        $cur = Read-Clip
        if ($null -ne $cur -and $cur -cne $last) {
            $last = $cur
            Send-Frame $stream ([byte[]](,[byte][char]'T' + $utf8.GetBytes($cur)))
            Log "sent $($cur.Length) chars to Linux"
        }
    } catch {
        Disconnect $_.Exception.Message
        continue
    }

    Start-Sleep -Milliseconds $PollMs
}
