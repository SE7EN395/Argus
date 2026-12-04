# Used by install_secure.ps1. The new copy is built and checked in <Dest>\next, then swapped into place.
# The previous copy waits in <Dest>\old until both folders have moved; if one cannot, everything goes back.
# <Dest>\swapping exists only while folders are being moved, so an interrupted run can be undone by the next one.

function Move-ArgusDir([string]$from, [string]$to) {
    # A rename on one drive: it happens completely or not at all. A virus scanner may hold a new file for a moment.
    for ($try = 1; ; $try++) {
        try { [IO.Directory]::Move($from, $to); return }
        catch { if ($try -ge 5) { throw }; Start-Sleep -Milliseconds 600 }
    }
}

function Remove-ArgusDir([string]$path) {
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}

function Undo-ArgusSwap([string]$Dest) {
    $marker = Join-Path $Dest 'swapping'
    if (-not (Test-Path -LiteralPath $marker)) { return }
    foreach ($part in 'app', 'python') {
        $kept = Join-Path $Dest "old\$part"
        $live = Join-Path $Dest $part
        if (-not (Test-Path -LiteralPath $kept)) { continue }          # this one was never moved
        if (Test-Path -LiteralPath $live) {
            $back = Join-Path $Dest "next\$part"
            Remove-ArgusDir $back
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $back) | Out-Null
            Move-ArgusDir $live $back
        }
        Move-ArgusDir $kept $live
    }
    Remove-Item -LiteralPath $marker -Force
}

function Invoke-ArgusSwap([string]$Dest) {
    foreach ($part in 'app', 'python') {
        if (-not (Test-Path -LiteralPath (Join-Path $Dest "next\$part"))) { throw "There is no new copy of '$part' to install." }
    }
    Undo-ArgusSwap $Dest
    Remove-ArgusDir (Join-Path $Dest 'old')
    New-Item -ItemType Directory -Force -Path (Join-Path $Dest 'old') | Out-Null
    $marker = Join-Path $Dest 'swapping'
    New-Item -ItemType File -Force -Path $marker | Out-Null
    try {
        foreach ($part in 'app', 'python') {
            $live = Join-Path $Dest $part
            if (Test-Path -LiteralPath $live) { Move-ArgusDir $live (Join-Path $Dest "old\$part") }
            Move-ArgusDir (Join-Path $Dest "next\$part") $live
        }
    } catch {
        $why = $_.Exception.Message
        try { Undo-ArgusSwap $Dest }
        catch { throw "Could not put the new copy in place ($why), and putting the previous one back failed too: $($_.Exception.Message). Do not start Argus; close whatever uses $Dest and run update.ps1 again." }
        throw "Could not put the new copy in place ($why). The previous copy is back; close whatever uses $Dest and try again."
    }
    Remove-Item -LiteralPath $marker -Force
    foreach ($leftover in 'old', 'next') {
        try { Remove-ArgusDir (Join-Path $Dest $leftover) }
        catch { Write-Warning "Could not remove $(Join-Path $Dest $leftover); the next update removes it." }
    }
}
