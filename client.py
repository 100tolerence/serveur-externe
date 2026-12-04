#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sentinel — client agent, installed on each supervised PC (Windows focus).

Roles:
  * Sends a heartbeat every ~10 s to the Sentinel server (machine_id, name, user, OS).
  * Receives pending commands (system info, network, processes, process action).
  * Returns the results to the server, which shows them in the web panel.

Recommended install:
    pip install requests psutil
    set SENTINEL_SERVER=https://your-app.onrender.com
    python client.py

Without psutil the agent still works (tasklist / PowerShell fallbacks),
but process pause / resume / kill fall back to Windows APIs.
"""

import csv
import ctypes
import io
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
import uuid

try:
    import requests
except ImportError:
    print("Missing dependency: pip install requests")
    sys.exit(1)

try:
    import psutil
except ImportError:
    psutil = None

# ------------------------------------------------------------------ config
SERVER_URL = (os.environ.get("SENTINEL_SERVER") or "http://localhost:5000").rstrip("/")
HEARTBEAT_INTERVAL = int(os.environ.get("SENTINEL_HEARTBEAT_INTERVAL", "10"))
STARTED_AT = time.time()
IS_WINDOWS = os.name == "nt"


# ------------------------------------------------------------------ identity
def machine_id():
    """Stable machine id: stored file first, then Windows MachineGuid."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "Sentinel", "machine_id")
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                mid = f.read().strip()
                if re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
                    return mid
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mid = str(uuid.uuid4())
        with open(path, "w", encoding="utf-8") as f:
            f.write(mid)
        return mid
    except OSError:
        pass
    if IS_WINDOWS:
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
            mid, _ = winreg.QueryValueEx(k, "MachineGuid")
            return str(mid).strip().lower()
        except OSError:
            pass
    return str(uuid.uuid4())


def pc_name():
    return socket.gethostname() or platform.node() or "PC"


def os_user():
    try:
        return os.getlogin()
    except OSError:
        return os.environ.get("USERNAME") or os.environ.get("USER") or ""


def os_info():
    if IS_WINDOWS:
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
            name, _ = winreg.QueryValueEx(k, "ProductName")
            try:
                display, _ = winreg.QueryValueEx(k, "DisplayVersion")
            except OSError:
                display = ""
            build, _ = winreg.QueryValueEx(k, "CurrentBuildNumber")
            return ("%s %s (build %s)" % (name, display, build)).strip()[:120]
        except OSError:
            pass
    return platform.platform()[:120]


# ------------------------------------------------------------------ sysinfo
def windows_key():
    """Decodes the product key stored in DigitalProductId (best effort)."""
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
        k = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
        raw, _ = winreg.QueryValueEx(k, "DigitalProductId")
        data = bytes(raw)
        chars = "BCDFGHJKMPQRTVWXY2346789"
        out = []
        for i in range(24, -1, -1):
            acc = 0
            for j in range(14, -1, -1):
                acc = (acc * 256) ^ data[52 + j]
                for _ in range(24):
                    acc = (acc << 1) & 0xFFFF
            out.append(chars[acc % len(chars)])
        key = "".join(out)
        return "-".join(key[i:i + 5] for i in range(0, len(key), 5))
    except OSError:
        return ""
    except Exception:
        return ""


def cpu_name():
    if IS_WINDOWS:
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
            return " ".join(str(val).split())[:120]
        except OSError:
            pass
    return (platform.processor() or platform.machine() or "")[:120]


def gpu_name():
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
        subs, _ = winreg.QueryInfoKey(k)
        for i in range(subs):
            sub = winreg.EnumKey(k, i)
            if not re.fullmatch(r"0{4}", sub):
                continue
            try:
                sk = winreg.OpenKey(k, sub)
                val, _ = winreg.QueryValueEx(sk, "DriverDesc")
                return str(val)[:120]
            except OSError:
                continue
    except OSError:
        pass
    try:
        out = _run_powershell(
            "(Get-CimInstance Win32_VideoController | Select-Object -First 1).Name")
        return (out or "")[:120]
    except Exception:
        return ""


def disk_info():
    drive = os.environ.get("SystemDrive", "C:") if IS_WINDOWS else "/"
    try:
        total, used, free = shutil_disk(drive)
        if total > 0:
            return "%s %.1f GB free of %.1f GB" % (drive, free, total)
    except Exception:
        pass
    return ""


def shutil_disk(path):
    import shutil
    usage = shutil.disk_usage(path)
    return usage.total / 1e9, usage.used / 1e9, usage.free / 1e9


def mac_address():
    if psutil:
        try:
            for name, addrs in psutil.net_if_addrs().items():
                if name.lower().startswith("lo"):
                    continue
                for a in addrs:
                    if a.family == psutil.AF_LINK and a.address:
                        mac = a.address.replace("-", ":")
                        if mac and mac != "00:00:00:00:00:00":
                            return mac[:60]
        except Exception:
            pass
    node = uuid.getnode()
    if uuid.getnode() != node:  # random fallback, not a real hardware address
        return ""
    return ":".join(("%012x" % node)[i:i + 2] for i in range(0, 12, 2))[:60]


def collect_sysinfo():
    return {
        "pc_name": pc_name(),
        "mac": mac_address(),
        "win_key": windows_key(),
        "cpu": cpu_name(),
        "gpu": gpu_name(),
        "disk": disk_info(),
    }


# ------------------------------------------------------------------ network
_NET_PS1 = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = @()
Get-NetAdapter | ForEach-Object {
  $c = Get-NetIPConfiguration -InterfaceIndex $_.ifIndex
  $ip4 = $null
  if ($c.IPv4Address) { $ip4 = ($c.IPv4Address | Select-Object -First 1) }
  $ip6 = $null
  if ($c.IPv6Address) { $ip6 = ($c.IPv6Address | Select-Object -First 1) }
  $gw = ''
  if ($c.IPv4DefaultGateway) { $gw = ($c.IPv4DefaultGateway | Select-Object -First 1).NextHop }
  elseif ($c.IPv6DefaultGateway) { $gw = ($c.IPv6DefaultGateway | Select-Object -First 1).NextHop }
  $dns = ''
  if ($c.DNSServer) { $dns = (($c.DNSServer | ForEach-Object { $_.ServerAddresses }) -join ', ') }
  $out += [PSCustomObject]@{
    name   = $_.Name
    desc   = $_.InterfaceDescription
    status = [string]$_.Status
    mac    = [string]$_.MacAddress
    ipv4   = if ($ip4) { [string]$ip4.IPAddress } else { '' }
    prefix = if ($ip4) { [string]$ip4.PrefixLength } else { '' }
    ipv6   = if ($ip6) { [string]$ip6.IPAddress } else { '' }
    gateway= $gw
    dns    = $dns
  }
}
@($out) | ConvertTo-Json -Depth 3 -Compress
"""


def _run_powershell(script, timeout=15):
    if not IS_WINDOWS:
        return ""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
        return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _psutil_adapters():
    """Fallback without PowerShell: psutil addresses per interface."""
    if not psutil:
        return []
    out = []
    try:
        addrs_by_if = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except Exception:
        return []
    for name, addrs in addrs_by_if.items():
        if name.lower().startswith("lo"):
            continue
        item = {"name": name[:60], "desc": "", "status": "Up" if (stats.get(name) and stats[name].isup) else "Down",
                "mac": "", "ipv4": "", "prefix": "", "ipv6": "", "gateway": "", "dns": ""}
        for a in addrs:
            fam = str(a.family)
            if "AF_LINK" in fam:
                item["mac"] = a.address.replace("-", ":")[:40]
            elif "AF_INET" in fam and a.address and not a.address.startswith("169.254"):
                item["ipv4"] = a.address
                item["prefix"] = str(a.netmask) if a.netmask else ""
            elif "AF_INET6" in fam and a.address and not a.address.startswith("fe80"):
                item["ipv6"] = a.address.split("%")[0]
        out.append(item)
    return out


def collect_reseau():
    adapters = []
    if IS_WINDOWS:
        try:
            import tempfile
            fd, ps1 = tempfile.mkstemp(suffix=".ps1", prefix="sentinel_")
            with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
                f.write(_NET_PS1)
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", ps1],
                    capture_output=True, text=True, timeout=20,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                raw = proc.stdout.strip()
            finally:
                try:
                    os.remove(ps1)
                except OSError:
                    pass
            if raw:
                data = json.loads(raw)
                items = data if isinstance(data, list) else [data]
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    adapters.append({
                        "name": str(it.get("name") or "Adapter")[:60],
                        "desc": str(it.get("desc") or "")[:80],
                        "status": str(it.get("status") or "")[:30],
                        "mac": str(it.get("mac") or "").replace("-", ":")[:40],
                        "ipv4": str(it.get("ipv4") or ""),
                        "prefix": str(it.get("prefix") or ""),
                        "ipv6": str(it.get("ipv6") or ""),
                        "gateway": str(it.get("gateway") or ""),
                        "dns": str(it.get("dns") or "")[:120],
                    })
        except (OSError, ValueError, subprocess.SubprocessError):
            adapters = []
    if not adapters:
        adapters = _psutil_adapters()
    # Loopback excluded, adapters up first ("Disconnected" must not count as up).
    def _is_up(a):
        return str(a.get("status") or "").strip().lower() in ("up", "connected", "operational")
    adapters.sort(key=lambda a: 0 if _is_up(a) else 1)
    return {"host_name": pc_name(), "adapters": adapters[:40]}


# ------------------------------------------------------------------ processes
_PROC_STATUS = {
    psutil.STATUS_RUNNING: "running",
    psutil.STATUS_SLEEPING: "sleeping",
    psutil.STATUS_DISK_SLEEP: "disk-sleep",
    psutil.STATUS_STOPPED: "stopped",
    psutil.STATUS_TRACING_STOP: "tracing-stop",
    psutil.STATUS_ZOMBIE: "zombie",
    psutil.STATUS_DEAD: "dead",
    psutil.STATUS_IDLE: "idle",
    psutil.STATUS_LOCKED: "locked",
    psutil.STATUS_WAITING: "waiting",
} if psutil else {}


def _tasklist_processes():
    """Fallback without psutil: tasklist /v (localized Windows)."""
    if not IS_WINDOWS:
        return []
    try:
        proc = subprocess.run(
            ["tasklist", "/v", "/fo", "csv", "/nh"],
            capture_output=True, text=True, timeout=25,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        rows = list(csv.reader(io.StringIO(proc.stdout)))
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for row in rows:
        if len(row) < 10:
            continue
        name = row[0].strip()
        try:
            pid = int(row[1].strip().replace('"', ""))
        except ValueError:
            continue
        mem_raw = row[4].strip()
        mem_kb = re.sub(r"[^\d]", "", mem_raw)   # "1 024 K" / "1 024 Ko" => 1024 (KB)
        try:
            mem_mb = round(float(mem_kb) / 1024, 1) if mem_kb else None
        except ValueError:
            mem_mb = None
        status_raw = row[5].strip().lower()
        if status_raw in ("n/a", ""):
            status = ""
        elif "suspend" in status_raw or "arrêt" in status_raw:
            status = "stopped"
        elif "ne répond" in status_raw or "not respond" in status_raw:
            status = "stopped"
        elif "cours" in status_raw or "run" in status_raw:
            status = "running"
        else:
            status = ""
        user = row[6].strip()
        if user.lower() in ("n/a", ""):
            user = ""
        cpu_txt = row[7].strip()
        cpu = None
        m = re.match(r"(\d+):(\d+):(\d+)", cpu_txt)
        if m:
            cpu = None  # tasklist gives CPU time, not a percentage
        out.append({"pid": pid, "name": name[:120], "user": user[:80],
                    "cpu": cpu, "mem_mb": mem_mb, "status": status})
    return out


def collect_processus():
    procs = []
    if psutil:
        attrs = ["pid", "name", "username", "memory_info", "status"]
        plist = list(psutil.process_iter(attrs, ad_value=None))
        for p in plist:                      # first cpu_percent call primes the counter
            try:
                p.cpu_percent(None)
            except Exception:
                pass
        time.sleep(0.25)                     # short window for CPU percentages
        for p in plist:
            info = p.info
            try:
                cpu_raw = p.cpu_percent(None)
            except Exception:
                cpu_raw = None
            user = info.get("username") or ""
            if user and "\\" in user:
                user = user.split("\\")[-1]
            try:
                mem_mb = round((info.get("memory_info").rss or 0) / 1048576, 1) if info.get("memory_info") else None
            except Exception:
                mem_mb = None
            procs.append({
                "pid": info.get("pid"),
                "name": (info.get("name") or "?")[:120],
                "user": user[:80],
                "cpu": round(cpu_raw, 1) if cpu_raw is not None else None,
                "mem_mb": mem_mb,
                "status": _PROC_STATUS.get(info.get("status"), info.get("status") or ""),
            })
        return {"count": len(procs), "processes": procs[:400], "mode": "psutil"}
    procs = _tasklist_processes()
    return {"count": len(procs), "processes": procs[:400], "mode": "tasklist"}


# ------------------------------------------------------------------ process actions
def do_proc_action(pid, action):
    """pause = suspend, resume = resume, stop = kill (force)."""
    if psutil:
        try:
            p = psutil.Process(pid)
            if action == "pause":
                p.suspend()
            elif action == "resume":
                p.resume()
            elif action == "stop":
                try:
                    p.terminate()
                    p.wait(timeout=4)
                except psutil.TimeoutExpired:
                    p.kill()
            else:
                return False, "unknown action"
            return True, {"pid": pid, "name": p.name()[:120], "action": action}
        except psutil.NoSuchProcess:
            return False, "Process not found (it may have already exited)."
        except psutil.AccessDenied:
            return False, "Access denied — run the client as administrator to control this process."
        except Exception as exc:  # noqa: BLE001
            return False, "Action failed: %s" % exc

    # No psutil: Windows API fallback.
    if not IS_WINDOWS:
        return False, "Install psutil (pip install psutil) for process actions."
    try:
        ntdll = ctypes.WinDLL("ntdll")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_SUSPEND_RESUME = 0x0008
        PROCESS_TERMINATE = 0x0001
        rights = PROCESS_TERMINATE if action == "stop" else PROCESS_SUSPEND_RESUME
        h = k32.OpenProcess(rights, False, pid)
        if not h:
            return False, "Access denied — run the client as administrator."
        try:
            if action == "pause":
                err = ntdll.NtSuspendProcess(h)
            elif action == "resume":
                err = ntdll.NtResumeProcess(h)
            elif action == "stop":
                code = k32.TerminateProcess(h, 1)
                err = 0 if code else ctypes.get_last_error()
            else:
                return False, "unknown action"
            if err:
                return False, "Action failed (error %s)." % err
        finally:
            k32.CloseHandle(h)
        return True, {"pid": pid, "name": "", "action": action}
    except Exception as exc:  # noqa: BLE001
        return False, "Action failed: %s" % exc


# ------------------------------------------------------------------ server calls
def post(path, payload):
    return requests.post(
        SERVER_URL + path, json=payload, timeout=15,
        headers={"Content-Type": "application/json"},
    )


COMMAND_COLLECT = {
    "sysinfo": collect_sysinfo,
    "reseau": collect_reseau,
    "processus": collect_processus,
}


def run_command(cmd):
    """Runs one command from the server and returns (command_id, ok, result_or_error)."""
    cid = cmd.get("id")
    ctype = str(cmd.get("type") or "")
    try:
        if ctype in COMMAND_COLLECT:
            result = COMMAND_COLLECT[ctype]()
            return cid, True, result
        if ctype == "proc_action":
            params = cmd.get("params") or {}
            pid = int(params.get("pid") or 0)
            action = str(params.get("action") or "")
            ok, extra = do_proc_action(pid, action)
            if ok:
                return cid, True, extra if isinstance(extra, dict) else {"pid": pid, "action": action}
            return cid, False, extra
        return cid, False, "unknown command"
    except Exception as exc:  # noqa: BLE001
        return cid, False, "Error: %s" % exc


# ------------------------------------------------------------------ main loop
def main():
    mid = machine_id()
    print("Sentinel client")
    print("  Server  : %s" % SERVER_URL)
    print("  Machine : %s (%s)" % (pc_name(), mid[:8]))
    if not psutil:
        print("  Note    : pip install psutil for richer data and reliable process control.")
    print()

    while True:
        try:
            r = post("/api/heartbeat", {
                "machine_id": mid,
                "name": pc_name(),
                "os_user": os_user(),
                "os_info": os_info(),
                "started_at": STARTED_AT,
            })
            try:
                data = r.json() if r.status_code == 200 else {}
            except ValueError:
                data = {}
            for cmd in (data.get("commands") or [])[:5]:
                cid, ok, payload = run_command(cmd)
                try:
                    post("/api/command-result", {
                        "machine_id": mid,
                        "command_id": cid,
                        "ok": ok,
                        **({"result": payload} if ok else {"error": str(payload)[:600]}),
                    })
                except requests.RequestException:
                    pass
        except requests.RequestException:
            pass
        except Exception as exc:  # noqa: BLE001
            print("Heartbeat error: %s" % exc)
        time.sleep(HEARTBEAT_INTERVAL)


if __name__ == "__main__":
    main()
