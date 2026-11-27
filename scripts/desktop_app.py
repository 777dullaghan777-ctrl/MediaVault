"""MediaVault Desktop Application Supervisor.

Launches the local FastAPI backend server and opens MediaVault in a dedicated
desktop application window (Chromium app mode without browser address bar or tabs).
When the desktop window is closed by the user, cleans up and terminates all
backend and helper processes, releasing port 8000 immediately.
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import winreg

# Configure paths
ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
DATA_DIR = ROOT_DIR / "data"
RUN_DIR = DATA_DIR / "run"
LOG_DIR = DATA_DIR / "logs"

VENV_DIR = BACKEND_DIR / ".venv"
PYTHON_EXE = VENV_DIR / "Scripts" / "python.exe"
PYTHONW_EXE = VENV_DIR / "Scripts" / "pythonw.exe"

BACKEND_PID_FILE = RUN_DIR / "backend.pid"
DESKTOP_PID_FILE = RUN_DIR / "desktop_app.pid"
BROWSER_PID_FILE = RUN_DIR / "browser.pid"

LOG_DIR.mkdir(parents=True, exist_ok=True)
RUN_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=LOG_DIR / "desktop_app.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("MediaVaultDesktop")

# Windows constants
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryLimit", ctypes.c_size_t),
        ("PeakJobMemoryLimit", ctypes.c_size_t),
    ]


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


def init_job_object():
    """Create a Windows Job Object configured to kill all processes on close."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            logger.warning("CreateJobObjectW failed")
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        res = kernel32.SetInformationJobObject(
            h_job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not res:
            logger.warning("SetInformationJobObject failed")
            kernel32.CloseHandle(h_job)
            return None
        logger.info("Windows Job Object initialized with KILL_ON_JOB_CLOSE.")
        return h_job
    except Exception as exc:
        logger.warning(f"Could not initialize Job Object: {exc}")
        return None


def assign_to_job(h_job, pid: int):
    """Assign a process by PID to the Windows Job Object."""
    if not h_job or sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        h_proc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if h_proc:
            kernel32.AssignProcessToJobObject(h_job, h_proc)
            kernel32.CloseHandle(h_proc)
            logger.info(f"Assigned PID {pid} to Job Object.")
    except Exception as exc:
        logger.warning(f"Failed to assign PID {pid} to Job Object: {exc}")


def is_pid_alive(pid: int) -> bool:
    """Check if process with pid is currently alive on Windows."""
    if not pid or pid <= 0 or pid == os.getpid():
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        kernel32 = ctypes.windll.kernel32
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h_proc:
            return False
        exit_code = wintypes.DWORD()
        res = kernel32.GetExitCodeProcess(h_proc, ctypes.byref(exit_code))
        kernel32.CloseHandle(h_proc)
        return bool(res and exit_code.value == 259)  # STILL_ACTIVE = 259
    except Exception:
        return False


def get_process_children(parent_pid: int) -> list[int]:
    """Return all direct child PIDs for a given parent PID using Win32 Toolhelp snapshot."""
    if sys.platform != "win32" or parent_pid <= 0:
        return []
    kernel32 = ctypes.windll.kernel32
    h_snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h_snap == -1 or not h_snap:
        return []

    children = []
    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
    try:
        if kernel32.Process32First(h_snap, ctypes.byref(pe)):
            while True:
                if pe.th32ParentProcessID == parent_pid and pe.th32ProcessID != parent_pid:
                    children.append(pe.th32ProcessID)
                if not kernel32.Process32Next(h_snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(h_snap)
    return children


def get_all_descendants(parent_pid: int) -> set[int]:
    """Recursively find all descendant PIDs for a parent PID."""
    if sys.platform != "win32" or parent_pid <= 0:
        return set()
    descendants = set()
    to_visit = [parent_pid]
    while to_visit:
        curr = to_visit.pop()
        for child in get_process_children(curr):
            if child not in descendants and child != os.getpid():
                descendants.add(child)
                to_visit.append(child)
    return descendants


def get_process_name(pid: int) -> str:
    """Get process image name for pid."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    h_snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h_snap == -1 or not h_snap:
        return ""
    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
    try:
        if kernel32.Process32First(h_snap, ctypes.byref(pe)):
            while True:
                if pe.th32ProcessID == pid:
                    return pe.szExeFile.decode("latin-1", errors="ignore")
                if not kernel32.Process32Next(h_snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(h_snap)
    return ""


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


def get_process_cmdline(pid: int) -> str:
    """Return command line for pid using NtQueryInformationProcess (ProcessCommandLineInformation = 60)."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        ntdll = ctypes.windll.ntdll
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ""
        try:
            buf = (ctypes.c_byte * 4096)()
            ret_len = wintypes.ULONG()
            status = ntdll.NtQueryInformationProcess(
                h, 60, ctypes.byref(buf), ctypes.sizeof(buf), ctypes.byref(ret_len)
            )
            if status == 0:
                us = UNICODE_STRING.from_buffer_copy(buf)
                if us.Buffer and us.Length > 0:
                    return ctypes.wstring_at(us.Buffer, us.Length // 2)
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


def is_mediavault_supervisor_pid(pid: int) -> bool:
    """Verify if a process PID is genuinely a MediaVault desktop supervisor."""
    if not pid or pid == os.getpid() or not is_pid_alive(pid):
        return False
    proc_name = get_process_name(pid).lower()
    if proc_name not in ("python.exe", "pythonw.exe"):
        return False
    cmd = get_process_cmdline(pid).lower()
    if not cmd:
        return False
    if "desktop_app.py" in cmd:
        return True
    return False


def is_mediavault_browser_pid(pid: int) -> bool:
    """Verify if a process PID is genuinely a MediaVault browser window."""
    if not pid or pid == os.getpid() or not is_pid_alive(pid):
        return False
    proc_name = get_process_name(pid).lower()
    if proc_name not in ("msedge.exe", "chrome.exe", "brave.exe"):
        return False
    cmd = get_process_cmdline(pid).lower()
    if not cmd:
        return False
    if "--app=" in cmd and ("desktop_profile" in cmd or "mediavault" in cmd or "127.0.0.1" in cmd or "localhost" in cmd):
        return True
    if "--app-id=mediavault" in cmd:
        return True
    return False


def is_mediavault_backend_pid(pid: int) -> bool:
    """Verify if a process PID is genuinely a MediaVault backend instance."""
    if not pid or pid == os.getpid() or not is_pid_alive(pid):
        return False
    proc_name = get_process_name(pid).lower()
    if proc_name not in ("python.exe", "pythonw.exe"):
        return False
    cmd = get_process_cmdline(pid).lower()
    if not cmd:
        return False
    if "app.main:app" in cmd or ("uvicorn" in cmd and ("app.main" in cmd or "mediavault" in cmd)):
        return True
    return False


def kill_process_tree(pid: int, timeout: float = 2.0):
    """Terminate a process and all of its descendants immediately using Win32 API."""
    if not pid or pid == os.getpid() or not is_pid_alive(pid):
        return

    # 1. Recursively terminate all child processes first
    children = get_process_children(pid)
    for cpid in children:
        kill_process_tree(cpid, timeout=timeout)

    # 2. Terminate the process itself
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            h_proc = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
            if h_proc:
                kernel32.TerminateProcess(h_proc, 0)
                kernel32.CloseHandle(h_proc)
        except Exception:
            pass

    # 3. Verify termination quickly
    t0 = time.time()
    while time.time() - t0 < 0.3:
        if not is_pid_alive(pid):
            return
        time.sleep(0.05)

    # 4. Fallback to taskkill /F only if still alive
    if is_pid_alive(pid):
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
                timeout=timeout,
            )
        except Exception:
            pass


def find_browser() -> Path | None:
    """Find a Chromium-based browser supporting --app mode (Edge, Chrome, Brave)."""
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe")),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")),
        Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for c in candidates:
        if c.is_file():
            return c

    for root_key in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for name in ["msedge.exe", "chrome.exe", "brave.exe"]:
            try:
                with winreg.OpenKey(
                    root_key,
                    rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}",
                ) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    p = Path(val)
                    if p.is_file():
                        return p
            except OSError:
                pass
    return None


def is_port_in_use(host: str, port: int) -> bool:
    """Check if a TCP port is in use on host."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            exclusive_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", -5)
            try:
                s.setsockopt(socket.SOL_SOCKET, exclusive_opt, 1)
            except OSError:
                pass
            s.bind((host, port))
            return False
    except OSError:
        return True


def get_pids_on_port(port: int) -> list[tuple[int, str]]:
    """Return list of (pid, process_name) listening on the given TCP port."""
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
            text=True,
            errors="replace",
        )
        results = []
        seen_pids = set()
        port_suffix = f":{port}"
        for line in out.splitlines():
            line_str = line.strip()
            if "LISTENING" in line_str:
                parts = line_str.split()
                if len(parts) >= 5 and parts[1].endswith(port_suffix):
                    pid_str = parts[-1]
                    if pid_str.isdigit() and int(pid_str) > 0:
                        pid = int(pid_str)
                        if pid not in seen_pids and pid != os.getpid():
                            seen_pids.add(pid)
                            proc_name = get_process_name(pid)
                            results.append((pid, proc_name))
        return results
    except Exception as exc:
        logger.warning(f"Error checking port {port}: {exc}")
        return []


def is_backend_healthy(host: str, port: int, proc: subprocess.Popen | None = None) -> bool:
    """Check if MediaVault backend is responding 200 OK on /api/v1/health."""
    url = f"http://{host}:{port}/api/v1/health"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MediaVault-Desktop"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as err:
        return err.code == 200
    except OSError as err:
        if getattr(err, "winerror", None) == 10013 or "10013" in str(err):
            if proc is not None and proc.poll() is None:
                return True
        return False
    except Exception:
        return False


def safe_unlink(path: Path, max_retries: int = 5, delay: float = 0.1) -> bool:
    """Safely unlink a file on Windows, retrying if temporarily locked (WinError 32)."""
    if not path.is_file():
        return True
    for i in range(max_retries):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            if i < max_retries - 1:
                time.sleep(delay)
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as exc:
        logger.warning(f"Could not unlink {path}: {exc}")
        return False


def clean_profile_locks(profile_dir: Path):
    """Remove stale lock files in user data dir to prevent browser singleton issues."""
    for lock_name in ["SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"]:
        lock_file = profile_dir / lock_name
        safe_unlink(lock_file)


def find_browser_windows(browser_pid: int) -> list[int]:
    """Find all top-level visible application window HWNDs for browser_pid or its descendants."""
    if sys.platform != "win32" or browser_pid <= 0:
        return []
    pids = {browser_pid}
    pids.update(get_all_descendants(browser_pid))
    user32 = ctypes.windll.user32
    hwnds = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buf, 256)
                cls_name = cls_buf.value
                # Main desktop window: Chrome_WidgetWin_1 or non-message window with real dimensions
                if cls_name == "Chrome_WidgetWin_1":
                    hwnds.append(hwnd)
                elif cls_name not in (
                    "Base_PowerMessageWindow",
                    "MSCTFIME UI",
                    "IME",
                    "CiceroUIWndFrame",
                    "CicLoaderWndClass",
                    "Touch Tooltip Window",
                    "UAC_InputIndicatorOverlayWnd",
                    "UAC Input Indicator",
                ):
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    if w > 100 and h > 100:
                        hwnds.append(hwnd)
        return True

    user32.EnumWindows(enum_cb, 0)
    return hwnds


def show_error(title: str, message: str):
    """Log error and display a graphical Windows message box if not in automated tests."""
    logger.error(f"{title}: {message}")
    print(f"[{title}] {message}", file=sys.stderr or sys.stdout)
    if sys.platform == "win32" and not os.environ.get("MEDIAVAULT_CI"):
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)  # MB_ICONERROR
        except Exception:
            pass


def run_desktop_app(
    host: str = "127.0.0.1",
    port: int = 8000,
    browser_path: str | None = None,
    no_browser: bool = False,
) -> int:
    """Main desktop application lifecycle supervisor."""
    # Check if an existing supervisor is already running
    if DESKTOP_PID_FILE.is_file():
        try:
            existing_pid = int(DESKTOP_PID_FILE.read_text().strip())
            if existing_pid != os.getpid() and is_mediavault_supervisor_pid(existing_pid):
                logger.info(f"MediaVault is already running (PID {existing_pid}). Bringing window to foreground...")
                if BROWSER_PID_FILE.is_file():
                    try:
                        b_pid = int(BROWSER_PID_FILE.read_text().strip())
                        for hwnd in find_browser_windows(b_pid):
                            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                            ctypes.windll.user32.SetForegroundWindow(hwnd)
                    except Exception:
                        pass
                print("MediaVault is already running.")
                return 0
            elif not is_pid_alive(existing_pid) or existing_pid != os.getpid():
                safe_unlink(DESKTOP_PID_FILE)
        except Exception as exc:
            logger.warning(f"Error checking existing desktop PID: {exc}")

    # Prune stale backend and browser PID files if they point to dead processes
    if BACKEND_PID_FILE.is_file():
        try:
            old_bkpid = int(BACKEND_PID_FILE.read_text().strip())
            if not is_pid_alive(old_bkpid):
                safe_unlink(BACKEND_PID_FILE)
        except Exception:
            safe_unlink(BACKEND_PID_FILE)

    if BROWSER_PID_FILE.is_file():
        try:
            old_bpid = int(BROWSER_PID_FILE.read_text().strip())
            if not is_pid_alive(old_bpid):
                safe_unlink(BROWSER_PID_FILE)
        except Exception:
            safe_unlink(BROWSER_PID_FILE)

    DESKTOP_PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    logger.info(f"MediaVault Desktop supervisor started with PID {os.getpid()}")

    job_handle = init_job_object()
    backend_proc: subprocess.Popen | None = None
    browser_proc: subprocess.Popen | None = None
    _cleaned_up = False

    def cleanup_all():
        nonlocal backend_proc, browser_proc, job_handle, _cleaned_up
        if _cleaned_up:
            return
        _cleaned_up = True
        logger.info("Executing cleanup...")

        # 1. Clean up PID file for this desktop supervisor
        safe_unlink(DESKTOP_PID_FILE)

        # 2. Terminate browser process spawned by this instance
        target_browser_pids = set()
        if browser_proc and browser_proc.pid:
            target_browser_pids.add(browser_proc.pid)

        for bpid in target_browser_pids:
            kill_process_tree(bpid)
        browser_proc = None
        safe_unlink(BROWSER_PID_FILE)

        # 3. Terminate backend process spawned by this instance
        target_backend_pids = set()
        if backend_proc and backend_proc.pid:
            target_backend_pids.add(backend_proc.pid)

        for bkpid in target_backend_pids:
            kill_process_tree(bkpid)
        backend_proc = None
        safe_unlink(BACKEND_PID_FILE)

        # 4. Clean up any remaining MediaVault backend process on port if needed
        for pid_on_port, proc_name in get_pids_on_port(port):
            if is_mediavault_backend_pid(pid_on_port):
                logger.info(f"Terminating leftover MediaVault backend process {pid_on_port} on port {port}")
                kill_process_tree(pid_on_port)

        # 5. Close job object handle (terminates any remaining processes assigned to job)
        if job_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(job_handle)
            except Exception:
                pass
            job_handle = None

        logger.info("Cleanup completed. All MediaVault processes terminated.")

    atexit.register(cleanup_all)

    def handle_signal(sig, frame):
        logger.info(f"Received signal {sig}, exiting...")
        cleanup_all()
        sys.exit(0)

    signals_to_catch = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        signals_to_catch.append(signal.SIGBREAK)
    for sig in signals_to_catch:
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, AttributeError):
            pass

    # Step 1: Ensure backend is running
    if is_backend_healthy(host, port):
        logger.info(f"Backend already running and healthy at http://{host}:{port}/")
    else:
        if is_port_in_use(host, port):
            pids_on_port = get_pids_on_port(port)
            foreign_process = False
            if pids_on_port:
                for pid_on_port, proc_name in pids_on_port:
                    if is_mediavault_backend_pid(pid_on_port):
                        logger.warning(f"Terminating stale MediaVault backend process {pid_on_port} on port {port}")
                        kill_process_tree(pid_on_port)
                    else:
                        foreign_process = True
                        logger.error(f"Port {port} is occupied by foreign process {proc_name} (PID {pid_on_port})")
                        show_error(
                            "Port Conflict",
                            f"Port {port} is already in use by {proc_name} (PID {pid_on_port}).\n"
                            f"Please free port {port} or configure MEDIAVAULT_PORT to an available port.",
                        )
            else:
                foreign_process = True
                logger.error(f"Port {port} is occupied by an external service or system reservation.")
                show_error(
                    "Port Conflict",
                    f"Port {port} is already in use by another service or system reservation.\n"
                    f"Please free port {port} or configure MEDIAVAULT_PORT to an available port.",
                )
            if foreign_process:
                cleanup_all()
                return 1
            time.sleep(0.3)

        logger.info(f"Starting FastAPI backend on http://{host}:{port}/ ...")
        stdout_log = LOG_DIR / "backend.log"
        stderr_log = LOG_DIR / "backend.err.log"

        backend_cmd = [
            str(PYTHON_EXE),
            "-m",
            "uvicorn",
            "app.main:app",
            "--app-dir",
            str(BACKEND_DIR),
            "--host",
            host,
            "--port",
            str(port),
            "--log-level",
            "info",
        ]

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(BACKEND_DIR) + (os.pathsep + env["PYTHONPATH"] if "PYTHONPATH" in env else "")

        flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with stdout_log.open("ab") as out_f, stderr_log.open("ab") as err_f:
            backend_proc = subprocess.Popen(
                backend_cmd,
                cwd=str(ROOT_DIR),
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                creationflags=flags,
                env=env,
            )
        BACKEND_PID_FILE.write_text(str(backend_proc.pid), encoding="ascii")
        logger.info(f"Backend started with PID {backend_proc.pid}")
        assign_to_job(job_handle, backend_proc.pid)

        # Allow uvicorn and alembic migrations a moment to initialize
        time.sleep(1.0)

        # Wait for health endpoint or startup completion (max 30s)
        healthy = False
        t_wait_start = time.time()
        while time.time() - t_wait_start < 30.0:
            if backend_proc.poll() is not None:
                logger.error(f"Backend process died during startup with exit code {backend_proc.poll()}")
                show_error("Startup Error", f"Backend server exited unexpectedly with code {backend_proc.poll()}.")
                cleanup_all()
                return 1
            if is_backend_healthy(host, port, backend_proc):
                healthy = True
                break
            time.sleep(0.3)

        if not healthy:
            logger.error("Backend health endpoint did not respond within 30 seconds.")
            show_error("Startup Error", "MediaVault backend health endpoint did not respond within 30 seconds.")
            cleanup_all()
            return 1
        logger.info(f"Backend is healthy at http://{host}:{port}/api/v1/health")

    if no_browser:
        logger.info("Running in no-browser mode; waiting for interrupt...")
        try:
            while True:
                if backend_proc and backend_proc.poll() is not None:
                    break
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        cleanup_all()
        return 0

    # Step 2: Launch Dedicated Desktop Window
    browser_exe = Path(browser_path) if browser_path else find_browser()
    if not browser_exe or not browser_exe.is_file():
        show_error(
            "Browser Required",
            "Microsoft Edge or Google Chrome is required to display the MediaVault desktop window.",
        )
        cleanup_all()
        return 1

    profile_dir = DATA_DIR / "desktop_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    clean_profile_locks(profile_dir)

    app_url = f"http://{host}:{port}/"
    browser_cmd = [
        str(browser_exe),
        f"--app={app_url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=1280,850",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
        "--disable-sync",
        "--disable-extensions",
        "--disable-component-update",
        "--app-id=MediaVault",
    ]

    logger.info(f"Launching dedicated desktop window via {browser_exe.name}...")
    browser_proc = subprocess.Popen(
        browser_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    BROWSER_PID_FILE.write_text(str(browser_proc.pid), encoding="ascii")
    assign_to_job(job_handle, browser_proc.pid)
    logger.info(f"Desktop window process running with PID {browser_proc.pid}")

    # Step 3: Monitor application lifecycle until window closure
    try:
        window_detected = False
        consecutive_missing = 0
        while True:
            # Check if desktop window process exited
            if browser_proc.poll() is not None:
                logger.info(f"Desktop window process exited with code {browser_proc.poll()}.")
                break

            # Monitor top-level window visibility
            if not window_detected:
                hwnds = find_browser_windows(browser_proc.pid)
                if hwnds:
                    window_detected = True
                    consecutive_missing = 0
                    logger.info(f"Desktop window detected (HWNDs: {[hex(h) for h in hwnds]})")
            else:
                hwnds = find_browser_windows(browser_proc.pid)
                if not hwnds:
                    consecutive_missing += 1
                    # Require 2 consecutive cycles (0.4s) to confirm closure
                    if consecutive_missing >= 2:
                        logger.info("All desktop application windows closed by user.")
                        break
                else:
                    consecutive_missing = 0

            # Check if backend unexpectedly died
            if backend_proc and backend_proc.poll() is not None:
                logger.warning(f"Backend unexpectedly terminated with code {backend_proc.poll()}.")
                break

            time.sleep(0.2)
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received in supervisor loop.")

    # Step 4: Clean process shutdown
    cleanup_all()
    return 0


def stop_all_instances(port: int = 8000) -> int:
    """Cleanly terminate all running MediaVault processes and release port."""
    logger.info("stop_all_instances requested.")
    print("[MediaVault] Stopping MediaVault processes...")

    # 1. Stop desktop supervisor
    if DESKTOP_PID_FILE.is_file():
        try:
            dpid = int(DESKTOP_PID_FILE.read_text().strip())
            if is_mediavault_supervisor_pid(dpid):
                print(f"[MediaVault] Stopping desktop supervisor (PID {dpid})...")
                kill_process_tree(dpid)
            elif not is_pid_alive(dpid):
                logger.info(f"Removing stale desktop supervisor PID file (PID {dpid} dead)")
            else:
                logger.warning(f"PID {dpid} in desktop_app.pid is not MediaVault supervisor; ignoring")
        except Exception:
            pass
        safe_unlink(DESKTOP_PID_FILE)

    # 2. Stop browser
    if BROWSER_PID_FILE.is_file():
        try:
            bpid = int(BROWSER_PID_FILE.read_text().strip())
            if is_mediavault_browser_pid(bpid):
                print(f"[MediaVault] Stopping browser window (PID {bpid})...")
                kill_process_tree(bpid)
            elif not is_pid_alive(bpid):
                logger.info(f"Removing stale browser PID file (PID {bpid} dead)")
            else:
                logger.warning(f"PID {bpid} in browser.pid is not MediaVault browser; ignoring")
        except Exception:
            pass
        safe_unlink(BROWSER_PID_FILE)

    # 3. Stop backend
    if BACKEND_PID_FILE.is_file():
        try:
            bkpid = int(BACKEND_PID_FILE.read_text().strip())
            if is_mediavault_backend_pid(bkpid):
                print(f"[MediaVault] Stopping backend server (PID {bkpid})...")
                kill_process_tree(bkpid)
            elif not is_pid_alive(bkpid):
                logger.info(f"Removing stale backend PID file (PID {bkpid} dead)")
            else:
                logger.warning(f"PID {bkpid} in backend.pid is not MediaVault backend; ignoring")
        except Exception:
            pass
        safe_unlink(BACKEND_PID_FILE)

    # 4. Clean up any leftover MediaVault backend processes on port
    for pid_on_port, proc_name in get_pids_on_port(port):
        if is_mediavault_backend_pid(pid_on_port):
            print(f"[MediaVault] Stopping leftover MediaVault backend on port {port} (PID {pid_on_port})...")
            kill_process_tree(pid_on_port)

    print("[MediaVault] Stopped successfully.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MediaVault Desktop Application")
    parser.add_argument("--host", default="127.0.0.1", help="Backend host interface (default 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MEDIAVAULT_PORT", 8000)),
        help="Backend port (default 8000)",
    )
    parser.add_argument("--browser", default=None, help="Path to browser executable")
    parser.add_argument("--no-browser", action="store_true", help="Start backend without opening browser window")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug logging to console and log file")
    parser.add_argument("--stop", action="store_true", help="Stop running MediaVault instances and backend server")
    args = parser.parse_args(argv)

    if args.stop:
        return stop_all_instances(port=args.port)

    if args.debug:
        logger.setLevel(logging.DEBUG)
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.DEBUG)
        logger.addHandler(console_handler)

    if args.host not in {"127.0.0.1", "localhost"}:
        print("ERROR: MediaVault desktop only binds to loopback interface (127.0.0.1)", file=sys.stderr)
        return 1

    return run_desktop_app(
        host=args.host,
        port=args.port,
        browser_path=args.browser,
        no_browser=args.no_browser,
    )


if __name__ == "__main__":
    sys.exit(main())
