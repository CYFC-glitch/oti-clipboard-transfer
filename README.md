# oti-clipboard-transfer

Zero-GUI PC-to-PC file transfer CLI over a **UGREEN OTi 7300 USB data-link cable** — automated via Windows clipboard sync (`FileDrop` -> `FileGroupDescriptor` / `FileContents`) + headless Windows Shell Paste, with SHA-256 verification and atomic same-volume staging.

零界面、无前台抢焦点的双机 USB 对拷线传文件 CLI（基于绿联 OTi 7300 官方剪贴板同步 + Windows Shell 后台粘贴），支持 SHA-256 校验与同卷原子落盘，彻底替代笨重的 `GO!Bridge.exe` 鼠标拖拽。

---

## Why This Exists / 为什么要写这个工具

When using a UGREEN OTi 7300 USB bridge cable, launching `GO!Bridge.exe` or manually dragging files across screens steals foreground focus and breaks scripted/background workflows. Meanwhile, the official background driver (`SmartData.exe` + `LinkEngKM.exe`) already synchronizes Windows clipboard files across both PCs.

This single-file Python CLI automates that native Windows clipboard + Shell Paste pipeline headlessly:
- **Zero GUI / Zero focus stealing**: No `GO!Bridge.exe` window, no simulated mouse/keyboard events.
- **Pre-flight diagnostics (`probe` / `status`)**: Checks running `SmartData`/`LinkEngKM` processes, `OTI_*` named pipes, and clipboard formats.
- **Integrity & atomic delivery**: Computes exact byte size and SHA-256 on the sender, stages into an isolated sibling directory on the target volume, verifies size + SHA-256, and performs atomic `os.replace` into `--final-dir`.
- **Safe process guard**: Optional `--check-no-process` regex aborts before touching the target if a blocking app is running.

> **Disclaimer / 声明**: This project contains **only** original Python + Windows PowerShell/Shell automation code. It does **not** bundle, modify, or redistribute any UGREEN proprietary binaries or drivers. You must own a compatible USB bridge cable and have the official `SmartData` / `LinkEngKM` driver running on both Windows PCs.

---

## Prerequisites / 环境要求

- **OS**: Windows 10 / 11 on both PCs (uses PowerShell `-STA` + `System.Windows.Forms` + `Shell.Application`)
- **Python**: Python 3.10+ (standard library only, zero `pip` dependencies)
- **Hardware & Driver**: Connected UGREEN OTi 7300 USB link cable with the official `SmartData.exe` & `LinkEngKM.exe` background services running

---

## Usage / 使用方法

### 1. Check readiness on either PC / 检查驱动与剪贴板状态

```powershell
python -B -X utf8 oti_clipboard_transfer.py probe
python -B -X utf8 oti_clipboard_transfer.py status
```

### 2. Put a file onto the clipboard on PC-A / 发送端复制文件并获取校验信息

```powershell
python -B -X utf8 oti_clipboard_transfer.py copy "D:\path\to\archive.zip"
```

Example JSON output / 输出示例:

```json
{
  "ok": true,
  "action": "copy",
  "path": "D:\\path\\to\\archive.zip",
  "filename": "archive.zip",
  "size": 104857600,
  "sha256": "e3b0c44298fc1c149afbf4c8996fb924..."
}
```

### 3. Headlessly paste & verify on PC-B / 接收端后台粘贴、校验并原子移入目标目录

```powershell
python -B -X utf8 oti_clipboard_transfer.py paste `
  --filename "archive.zip" `
  --final-dir "D:\inbox" `
  --expected-size 104857600 `
  --expected-sha256 "e3b0c44298fc1c149afbf4c8996fb924..."
```

Optional flags:
- `--dest-dir <dir>`: Paste directly into a specific directory (or custom staging directory when combined with `--final-dir`).
- `--timeout <sec>`: Max wait seconds for transfer completion (default `180`).
- `--appear-timeout <sec>`: Max wait seconds for the pasted file to first appear (default `25`).
- `--check-no-process "<regex>"`: Abort before pasting if matching processes are running.
- `--skip-link-check`: Skip the pre-paste `SmartData`/`LinkEngKM` process check.

---

## License

[MIT](LICENSE)
