#!/usr/bin/env python3
"""Zero-GUI PC-to-PC file transfer over UGREEN OTi 7300 USB cable.

Uses SmartData.exe / LinkEngKM.exe cross-PC clipboard sync (FileDrop ->
FileGroupDescriptor + FileContents) plus headless Windows Shell Paste
(Shell.Application), avoiding GO!Bridge.exe and any mouse/keyboard/foreground
interaction on either PC.

Subcommands:
  status  Check local SmartData/LinkEngKM processes and clipboard formats.
  probe   Read-only diagnostic check for OTi processes, named pipes, and transfer readiness.
  copy    Place a local file onto the clipboard for SmartData USB sync.
  paste   Headlessly paste the synced file into a staging folder, verify
          byte size & SHA-256, and optionally atomically move to --final-dir.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def run_ps_sta(script: str, extra_env: dict[str, str] | None = None, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


PS_STATUS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^(SmartData|LinkEngKM|LEWD)$' } | Select-Object -ExpandProperty ProcessName)
$formats = @()
$do = [System.Windows.Forms.Clipboard]::GetDataObject()
if ($do) {
    $formats = @($do.GetFormats())
}
$obj = [ordered]@{
    smartdata_running = ($procs -contains 'SmartData')
    linkeng_running   = ($procs -contains 'LinkEngKM')
    lewd_running      = ($procs -contains 'LEWD')
    clipboard_formats = $formats
    has_remote_file   = (($formats -contains 'FileContents') -and (($formats -contains 'FileGroupDescriptor') -or ($formats -contains 'FileGroupDescriptorW')))
    has_local_file_drop = ($formats -contains 'FileDrop')
}
$obj | ConvertTo-Json -Compress -Depth 4
"""

PS_COPY = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$path = $env:OTI_FILE_PATH
$waitMs = [int]([double]$env:OTI_WAIT_SYNC * 1000)
if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
    throw "Source file not found: $path"
}
$files = New-Object System.Collections.Specialized.StringCollection
[void]$files.Add($path)
$data = New-Object System.Windows.Forms.DataObject
$data.SetFileDropList($files)
$ms = New-Object System.IO.MemoryStream
$ms.Write([byte[]]@(1, 0, 0, 0), 0, 4)
$ms.Position = 0
$data.SetData('Preferred DropEffect', $ms)
[System.Windows.Forms.Clipboard]::SetDataObject($data, $true)
if ($waitMs -gt 0) {
    Start-Sleep -Milliseconds $waitMs
}
Write-Output 'COPIED_OK'
"""

PS_CHECK_NO_PROC = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pat = $env:OTI_NO_PROC_REGEX
$hits = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match $pat } | Select-Object -ExpandProperty ProcessName -Unique)
$hits | ConvertTo-Json -Compress
"""

PS_PASTE = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms

$stageDir = $env:OTI_STAGE_DIR
$filename = $env:OTI_FILENAME
$expectedSize = [int64]$env:OTI_EXPECTED_SIZE
$timeoutSec = [double]$env:OTI_TIMEOUT
$appearTimeoutSec = if ($env:OTI_APPEAR_TIMEOUT) { [double]$env:OTI_APPEAR_TIMEOUT } else { 25.0 }
$stableNeed = [int]$env:OTI_STABLE_CHECKS
$pollMs = [int]$env:OTI_POLL_MS

New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
$target = Join-Path $stageDir $filename

$hasFile = $false
for ($w = 0; $w -lt 10; $w++) {
    $do = [System.Windows.Forms.Clipboard]::GetDataObject()
    if ($do) {
        $fmts = @($do.GetFormats())
        if ((($fmts -contains 'FileContents') -and (($fmts -contains 'FileGroupDescriptor') -or ($fmts -contains 'FileGroupDescriptorW'))) -or ($fmts -contains 'FileDrop')) {
            $hasFile = $true
            break
        }
    }
    Start-Sleep -Milliseconds 500
}
if (-not $hasFile) {
    @{ ok = $false; error = 'NO_FILE_ON_CLIPBOARD' } | ConvertTo-Json -Compress
    exit 2
}

$shell = New-Object -ComObject Shell.Application
$ns = $shell.NameSpace($stageDir)
if (-not $ns) {
    @{ ok = $false; error = 'SHELL_NAMESPACE_FAILED'; stage_dir = $stageDir } | ConvertTo-Json -Compress
    exit 2
}
$item = $ns.Self
$t0 = Get-Date
$usedVerb = 'paste'
$invokeErr = $null
try {
    $item.InvokeVerb('paste')
} catch {
    $invokeErr = $_.Exception.Message
}

$appeared = $false
for ($i = 0; $i -lt 6; $i++) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 500
    if (Test-Path -LiteralPath $target -PathType Leaf) {
        $appeared = $true
        break
    }
}

if (-not $appeared) {
    $pv = $item.Verbs() | Where-Object { $_.Name -match 'Paste|粘贴' } | Select-Object -First 1
    if ($pv) {
        $usedVerb = $pv.Name
        try {
            $pv.DoIt()
        } catch {
            @{ ok = $false; error = 'PASTE_COM_ERROR'; detail = $_.Exception.Message; verb = $usedVerb; stage_dir = $stageDir } | ConvertTo-Json -Compress
            exit 2
        }
    }
    while (((Get-Date) - $t0).TotalSeconds -lt $appearTimeoutSec) {
        [System.Windows.Forms.Application]::DoEvents()
        Start-Sleep -Milliseconds 500
        if (Test-Path -LiteralPath $target -PathType Leaf) {
            $appeared = $true
            break
        }
    }
}

if (-not $appeared) {
    $errObj = @{ ok = $false; error = 'FILE_DID_NOT_APPEAR'; verb = $usedVerb; stage_dir = $stageDir; appear_timeout_s = $appearTimeoutSec }
    if ($invokeErr) { $errObj.detail = $invokeErr }
    $errObj | ConvertTo-Json -Compress
    exit 2
}

$stable = 0
$lastLen = [int64]-1
$zeroStart = $null

while (((Get-Date) - $t0).TotalSeconds -lt $timeoutSec) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds $pollMs
    $fi = Get-Item -LiteralPath $target -ErrorAction SilentlyContinue
    if (-not $fi) { continue }
    $len = [int64]$fi.Length
    if ($len -eq 0) {
        if (-not $zeroStart) { $zeroStart = Get-Date }
        if (((Get-Date) - $zeroStart).TotalSeconds -gt 20) {
            @{ ok = $false; error = 'STUCK_AT_ZERO'; elapsed_s = [math]::Round(((Get-Date) - $t0).TotalSeconds, 2) } | ConvertTo-Json -Compress
            exit 2
        }
        $lastLen = $len
        $stable = 0
        continue
    } else {
        $zeroStart = $null
    }

    $sizeReady = ($expectedSize -ge 0 -and $len -eq $expectedSize) -or ($expectedSize -lt 0 -and $len -gt 0 -and $len -eq $lastLen)
    if ($sizeReady -and $len -eq $lastLen) {
        $readable = $false
        try {
            $fs = [System.IO.File]::Open($target, 'Open', 'Read', 'Read')
            $fs.Close()
            $readable = $true
        } catch {}
        if ($readable) {
            $stable++
            if ($stable -ge $stableNeed) {
                $dt = [math]::Round(((Get-Date) - $t0).TotalSeconds, 2)
                @{ ok = $true; verb = $usedVerb; size = $len; elapsed_s = $dt; staged_path = $target } | ConvertTo-Json -Compress
                exit 0
            }
        } else {
            $stable = 0
        }
    } else {
        $stable = 0
    }
    $lastLen = $len
}

@{ ok = $false; error = 'TIMEOUT'; last_size = $lastLen; expected_size = $expectedSize; elapsed_s = [math]::Round(((Get-Date) - $t0).TotalSeconds, 2) } | ConvertTo-Json -Compress
exit 2
"""


def emit(obj: dict[str, Any], code: int = 0) -> int:
    print(json.dumps(obj, ensure_ascii=False))
    return code


EXPECTED_OTI_PIPES = (
    "OTI_ClipboardAgent",
    "OTI_KMInterCopy",
    "OTI_KMLoader",
    "OTI_LinkEngineWatchDog",
)


def _list_oti_pipes() -> list[str]:
    try:
        names = os.listdir(r"\\.\pipe\\")
    except OSError:
        return []
    return sorted(n for n in names if n.lower().startswith("oti_"))


def _get_status_dict() -> tuple[dict[str, Any] | None, str | None]:
    cp = run_ps_sta(PS_STATUS, timeout=30.0)
    if cp.returncode != 0:
        return None, cp.stderr.strip()
    raw = cp.stdout.strip().splitlines()[-1] if cp.stdout.strip() else "{}"
    data = json.loads(raw)
    data["ok"] = True
    return data, None


def cmd_status(_args: argparse.Namespace) -> int:
    data, err = _get_status_dict()
    if data is None:
        return emit({"ok": False, "error": "POWERSHELL_ERROR", "stderr": err or ""}, 2)
    return emit(data, 0)


def cmd_probe(_args: argparse.Namespace) -> int:
    data, err = _get_status_dict()
    if data is None:
        return emit({"ok": False, "error": "POWERSHELL_ERROR", "stderr": err or ""}, 2)
    pipes = _list_oti_pipes()
    pipe_set_low = {p.lower() for p in pipes}
    missing = [p for p in EXPECTED_OTI_PIPES if p.lower() not in pipe_set_low]
    data["oti_pipes"] = pipes
    data["missing_expected_pipes"] = missing
    data["ready_for_transfer"] = bool(data.get("smartdata_running") and data.get("linkeng_running") and pipes)
    return emit(data, 0)


def cmd_copy(args: argparse.Namespace) -> int:
    path = os.path.abspath(args.file)
    if not os.path.isfile(path):
        return emit({"ok": False, "error": "SOURCE_NOT_FOUND", "path": path}, 2)
    size = os.path.getsize(path)
    digest = sha256_file(path)
    cp = run_ps_sta(
        PS_COPY,
        extra_env={"OTI_FILE_PATH": path, "OTI_WAIT_SYNC": str(args.wait_sync)},
        timeout=max(30.0, args.wait_sync + 20.0),
    )
    if cp.returncode != 0 or "COPIED_OK" not in cp.stdout:
        return emit({"ok": False, "error": "COPY_FAILED", "stderr": cp.stderr.strip(), "stdout": cp.stdout.strip()}, 2)
    return emit(
        {
            "ok": True,
            "action": "copy",
            "path": path,
            "filename": os.path.basename(path),
            "size": size,
            "sha256": digest,
        },
        0,
    )


def cmd_paste(args: argparse.Namespace) -> int:
    if not args.dest_dir and not args.final_dir:
        return emit({"ok": False, "action": "paste", "error": "MISSING_DESTINATION", "message": "Specify --dest-dir or --final-dir"}, 2)

    if args.check_no_process:
        cp_proc = run_ps_sta(PS_CHECK_NO_PROC, extra_env={"OTI_NO_PROC_REGEX": args.check_no_process}, timeout=20.0)
        if cp_proc.returncode != 0:
            return emit({"ok": False, "action": "paste", "error": "PROCESS_CHECK_FAILED", "stderr": cp_proc.stderr.strip()}, 2)
        out = cp_proc.stdout.strip()
        if out and out != "null":
            hits = json.loads(out)
            if isinstance(hits, str):
                hits = [hits]
            if hits:
                return emit({"ok": False, "action": "paste", "error": "BLOCKING_PROCESS_RUNNING", "processes": hits}, 2)

    if not getattr(args, "skip_link_check", False):
        st, st_err = _get_status_dict()
        if st is None:
            return emit({"ok": False, "action": "paste", "error": "STATUS_CHECK_FAILED", "stderr": st_err or ""}, 2)
        if not (st.get("smartdata_running") and st.get("linkeng_running")):
            return emit(
                {
                    "ok": False,
                    "action": "paste",
                    "error": "OTI_LINK_OFFLINE",
                    "smartdata_running": bool(st.get("smartdata_running")),
                    "linkeng_running": bool(st.get("linkeng_running")),
                    "hint": "LinkEngKM 或 SmartData 未运行，请等待 LEWD 重启或确认 USB 对拷线在线",
                },
                2,
            )

    created_temp_stage = False
    if args.dest_dir:
        stage_dir = os.path.abspath(args.dest_dir)
    else:
        final_abs = os.path.abspath(args.final_dir)
        parent = os.path.dirname(final_abs)
        stage_dir = os.path.join(parent, f"_oti_usb_stage_{os.getpid()}")
        created_temp_stage = True

    appear_timeout = float(getattr(args, "appear_timeout", 25.0))
    payload: dict[str, Any] = {"ok": False, "action": "paste", "error": "UNKNOWN"}
    exit_code = 2
    stage_cleaned = False
    t_start = time.monotonic()

    try:
        try:
            cp = run_ps_sta(
                PS_PASTE,
                extra_env={
                    "OTI_STAGE_DIR": stage_dir,
                    "OTI_FILENAME": args.filename,
                    "OTI_EXPECTED_SIZE": str(args.expected_size if args.expected_size is not None else -1),
                    "OTI_TIMEOUT": str(args.timeout),
                    "OTI_APPEAR_TIMEOUT": str(appear_timeout),
                    "OTI_STABLE_CHECKS": str(args.stable_checks),
                    "OTI_POLL_MS": str(int(args.poll_interval * 1000)),
                },
                timeout=args.timeout + 30.0,
            )
        except subprocess.TimeoutExpired:
            elapsed_total = round(time.monotonic() - t_start, 2)
            payload = {
                "ok": False,
                "action": "paste",
                "error": "POWERSHELL_TIMEOUT",
                "elapsed_s": elapsed_total,
                "hint": "Shell Paste 阻塞超时，可能是 LinkEngKM 假死",
            }
            exit_code = 2
        else:
            elapsed_total = round(time.monotonic() - t_start, 2)
            ps_result: dict[str, Any] = {}
            if cp.stdout.strip():
                try:
                    ps_result = json.loads(cp.stdout.strip().splitlines()[-1])
                except json.JSONDecodeError:
                    ps_result = {"raw_stdout": cp.stdout.strip()}

            if cp.returncode != 0 or not ps_result.get("ok"):
                payload = {
                    "ok": False,
                    "action": "paste",
                    "error": ps_result.get("error", "PASTE_FAILED"),
                    "detail": ps_result,
                    "stderr": cp.stderr.strip(),
                    "elapsed_s": elapsed_total,
                }
                exit_code = 2
            else:
                staged_path = os.path.join(stage_dir, args.filename)
                if not os.path.isfile(staged_path):
                    payload = {"ok": False, "action": "paste", "error": "STAGED_FILE_MISSING", "staged_path": staged_path}
                    exit_code = 2
                else:
                    actual_size = os.path.getsize(staged_path)
                    actual_sha = sha256_file(staged_path)
                    expected_sha = args.expected_sha256.lower() if args.expected_sha256 else None
                    if args.expected_size is not None and actual_size != args.expected_size:
                        payload = {
                            "ok": False,
                            "action": "paste",
                            "error": "SIZE_MISMATCH",
                            "staged_path": staged_path,
                            "expected_size": args.expected_size,
                            "actual_size": actual_size,
                        }
                        exit_code = 2
                    elif expected_sha and actual_sha != expected_sha:
                        payload = {
                            "ok": False,
                            "action": "paste",
                            "error": "SHA256_MISMATCH",
                            "staged_path": staged_path,
                            "expected_sha256": expected_sha,
                            "actual_sha256": actual_sha,
                        }
                        exit_code = 2
                    else:
                        final_path = staged_path
                        if args.final_dir:
                            final_dir = os.path.abspath(args.final_dir)
                            os.makedirs(final_dir, exist_ok=True)
                            final_path = os.path.join(final_dir, args.filename)
                            os.replace(staged_path, final_path)
                            post_size = os.path.getsize(final_path)
                            post_sha = sha256_file(final_path)
                            if post_size != actual_size or post_sha != actual_sha:
                                payload = {
                                    "ok": False,
                                    "action": "paste",
                                    "error": "POST_MOVE_VERIFY_FAILED",
                                    "final_path": final_path,
                                    "post_size": post_size,
                                    "post_sha256": post_sha,
                                }
                                exit_code = 2
                            else:
                                elapsed_s = float(ps_result.get("elapsed_s", elapsed_total)) or 0.01
                                throughput_mb_s = round((actual_size / (1024 * 1024)) / elapsed_s, 2)
                                payload = {
                                    "ok": True,
                                    "action": "paste",
                                    "final_path": final_path,
                                    "size": actual_size,
                                    "sha256": actual_sha,
                                    "verified": True,
                                    "elapsed_s": elapsed_s,
                                    "throughput_mb_s": throughput_mb_s,
                                }
                                exit_code = 0
                        else:
                            elapsed_s = float(ps_result.get("elapsed_s", elapsed_total)) or 0.01
                            throughput_mb_s = round((actual_size / (1024 * 1024)) / elapsed_s, 2)
                            payload = {
                                "ok": True,
                                "action": "paste",
                                "final_path": final_path,
                                "size": actual_size,
                                "sha256": actual_sha,
                                "verified": True,
                                "elapsed_s": elapsed_s,
                                "throughput_mb_s": throughput_mb_s,
                            }
                            exit_code = 0
    finally:
        if created_temp_stage and os.path.isdir(stage_dir):
            try:
                os.rmdir(stage_dir)
                stage_cleaned = True
            except OSError:
                stage_cleaned = False

    if created_temp_stage:
        payload["stage_cleaned"] = stage_cleaned
    return emit(payload, exit_code)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="oti_clipboard_transfer.py",
        description="Zero-GUI PC-to-PC file transfer via UGREEN SmartData clipboard + Shell Paste.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("status", help="Check local SmartData/LinkEngKM processes and clipboard formats.")
    p_st.set_defaults(func=cmd_status)

    p_pr = sub.add_parser("probe", help="Read-only diagnostic check for SmartData/LinkEngKM, OTi named pipes, and clipboard readiness.")
    p_pr.set_defaults(func=cmd_probe)

    p_cp = sub.add_parser("copy", help="Put a local file onto Windows clipboard for SmartData USB sync.")
    p_cp.add_argument("file", help="Path to the source file to copy.")
    p_cp.add_argument("--wait-sync", type=float, default=2.0, help="Seconds to wait for SmartData clipboard capture (default: 2.0).")
    p_cp.set_defaults(func=cmd_copy)

    p_ps = sub.add_parser("paste", help="Headlessly paste synced file via Windows Shell, verify SHA-256, and optionally move atomically.")
    p_ps.add_argument("--filename", required=True, help="Expected filename of the pasted file.")
    p_ps.add_argument("--dest-dir", help="Directory to paste into directly (or custom staging dir when paired with --final-dir).")
    p_ps.add_argument("--final-dir", help="Final destination directory; uses an isolated sibling staging dir on the same volume and atomic os.replace.")
    p_ps.add_argument("--expected-size", type=int, help="Exact expected byte size.")
    p_ps.add_argument("--expected-sha256", help="Exact expected SHA-256 hex digest.")
    p_ps.add_argument("--timeout", type=float, default=180.0, help="Max wait seconds for transfer completion (default: 180).")
    p_ps.add_argument("--appear-timeout", type=float, default=25.0, help="Max wait seconds for pasted file to appear after Shell Paste (default: 25).")
    p_ps.add_argument("--stable-checks", type=int, default=2, help="Consecutive stable readable checks required (default: 2).")
    p_ps.add_argument("--poll-interval", type=float, default=1.5, help="Poll interval in seconds (default: 1.5).")
    p_ps.add_argument("--check-no-process", help="Abort before moving if any process name matches this regex (e.g. 'MyApp|Updater').")
    p_ps.add_argument("--skip-link-check", action="store_true", help="Skip pre-paste SmartData/LinkEngKM running check.")
    p_ps.set_defaults(func=cmd_paste)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
