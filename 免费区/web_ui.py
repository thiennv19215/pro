# -*- coding: utf-8 -*-
"""
Web UI quản lý giả lập song song, tạo môi trường Android 12 & Google AI Pro Trial
Chạy tại http://127.0.0.1:8765
"""

import base64
import hashlib
import hmac
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


HERE = os.path.dirname(os.path.abspath(__file__))


def _discover_mumu_dirs():
    """Tự động dò thư mục cài đặt MuMuPlayer trên mọi ổ đĩa & Registry cho mọi máy Windows."""
    dirs = []
    env_mumu = os.environ.get("MUMU_PATH", "").strip()
    if env_mumu:
        dirs.append(env_mumu if os.path.isdir(env_mumu) else os.path.dirname(env_mumu))

    # Dò từ Windows Registry (hỗ trợ trường hợp cài sang ổ D:, E:, thư mục tùy chỉnh)
    if os.name == "nt":
        try:
            import winreg
            reg_roots = [
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            ]
            for hive, subkey in reg_roots:
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        for i in range(winreg.QueryInfoKey(k)[0]):
                            try:
                                sk_name = winreg.EnumKey(k, i)
                                with winreg.OpenKey(k, sk_name) as sk:
                                    disp = ""
                                    try:
                                        disp = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                                    except OSError:
                                        pass
                                    if "mumu" not in sk_name.lower() and "mumu" not in disp.lower():
                                        continue
                                    for val_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                        try:
                                            raw_v = str(winreg.QueryValueEx(sk, val_name)[0]).strip('" ')
                                            if not raw_v:
                                                continue
                                            base = raw_v if os.path.isdir(raw_v) else os.path.dirname(raw_v)
                                            for cand in (base, os.path.join(base, "nx_main"), os.path.join(base, "shell"), os.path.dirname(base)):
                                                if cand and cand not in dirs:
                                                    dirs.append(cand)
                                        except OSError:
                                            pass
                            except OSError:
                                continue
                except OSError:
                    continue
        except Exception:
            pass

    rel_paths = (
        r"Program Files\Netease\MuMuPlayer\nx_main",
        r"Program Files\Netease\MuMuPlayerGlobal\nx_main",
        r"Program Files\Netease\MuMuPlayer-12.0\nx_main",
        r"Program Files\Netease\MuMuPlayer-12.0\shell",
        r"Program Files\Netease\MuMuPlayerGlobal-12.0\nx_main",
        r"Program Files\Netease\MuMuPlayerGlobal-12.0\shell",
        r"Program Files\Netease\MuMu Player 12\shell",
        r"Program Files (x86)\Netease\MuMuPlayer\nx_main",
    )
    for drv in ("C:", "D:", "E:", "F:"):
        for rel in rel_paths:
            p = os.path.join(drv + "\\", rel)
            if p not in dirs:
                dirs.append(p)
    return dirs


def find_mumu_mgr() -> str:
    for d in _discover_mumu_dirs():
        mgr = os.path.join(d, "MuMuManager.exe")
        if os.path.exists(mgr):
            return mgr
    return r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe"


MUMU_MGR = find_mumu_mgr()
MUMU_ADB = os.path.join(os.path.dirname(MUMU_MGR), "adb.exe")
COMMON_PORTS = (
    "16384", "16416", "16448", "16480", "16512", "16544", "16576", "16608",
    "7555", "62001", "21503",
)
PORT = 8765
MAX_MUMU_TABS = 2

LOGS = []
LOGS_LOCK = threading.Lock()
PRO_TRIAL_LOCK = threading.Lock()
MUMU_CREATE_LOCK = threading.Lock()
BUSY_LOCK = threading.Lock()
BUSY_SERIALS = set()
DEVICE_BUSY_ACTION = {}    # serial -> tên tác vụ đang chạy (chống bấm liên tục trùng quy trình)
MANUAL_HOLD_SERIALS = {}   # serial -> email đang dừng ở màn lỗi/xác minh (tuyệt đối không đẩy làm lại từ đầu)
PENDING_SERIAL_EMAIL = {}  # serial -> normalized email (giữ máy riêng cho đúng Gmail)
ACTIVE_EMAILS = set()      # các email đang chạy trong hàng đợi
UPDATE_BLOCKED_SERIALS = set()  # các serial đã khóa tự động update CH Play / GMS
LAST_API_CALL = {}         # key -> timestamp (debounce chống nháy đúp chuột)
AUTO_FLOW_STOP = threading.Event()
RUNNING_PROCS = set()
RUNNING_PROCS_LOCK = threading.Lock()
FINISHED_BROWSER_EVENTS = []
FINISHED_BROWSER_SEQ = 0


def add_log(msg: str, prefix: str = ""):
    ts = time.strftime("%H:%M:%S")
    tag = f"[{prefix}] " if prefix else ""
    with LOGS_LOCK:
        for line in str(msg).splitlines():
            clean_line = line.rstrip()
            if not clean_line:
                continue
            body = f"{tag}{clean_line}"
            # Chống lặp dòng y hệt liên tiếp
            if LOGS and LOGS[-1].split("] ", 1)[-1] == body:
                continue
            LOGS.append(f"[{ts}] {body}")
        if len(LOGS) > 600:
            del LOGS[:-600]


def _try_acquire_device(serial: str, action_name: str) -> bool:
    if not serial:
        return True
    with BUSY_LOCK:
        cur = DEVICE_BUSY_ACTION.get(serial)
        if cur:
            add_log(f"[!] Đang chạy '{cur}' — bỏ qua thao tác bấm trùng ('{action_name}').", serial)
            return False
        DEVICE_BUSY_ACTION[serial] = action_name
        return True


def _release_device(serial: str):
    if not serial:
        return
    with BUSY_LOCK:
        DEVICE_BUSY_ACTION.pop(serial, None)


def find_adb():
    candidates = [os.environ.get("ADB_PATH", ""), MUMU_ADB]
    for d in _discover_mumu_dirs():
        candidates.append(os.path.join(d, "adb.exe"))
    candidates += ["adb.exe", "adb"]
    for c in candidates:
        if not c:
            continue
        if c not in ("adb", "adb.exe") and not os.path.exists(c):
            continue
        try:
            subprocess.run([c, "version"], capture_output=True, timeout=5, check=True)
            return c
        except Exception:
            continue
    return "adb"


ADB_EXE = find_adb()


def run_adb(*args, serial=None, timeout=20):
    cmd = [ADB_EXE]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def run_mumu(*args, timeout=30):
    if not os.path.exists(MUMU_MGR):
        return None
    cmd = [MUMU_MGR, *args]
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def get_mumu_all_tabs():
    """Trả về list tất cả tab MuMu (cả đang chạy và đang tắt)."""
    res = run_mumu("info", "-v", "all", timeout=10)
    if not res or res.returncode != 0:
        return []
    try:
        data = json.loads(res.stdout)
    except Exception:
        return []
    out = []
    if isinstance(data, dict):
        if "index" in data and ("adb_port" in data or "name" in data):
            entries = [data]
        else:
            entries = [v for v in data.values() if isinstance(v, dict)]
        for v in entries:
            idx = str(v.get("index", "")).strip()
            if idx == "":
                continue
            ip = v.get("adb_host_ip") or "127.0.0.1"
            port = v.get("adb_port")
            if not port and idx.isdigit():
                port = 16384 + int(idx) * 32
            serial = f"{ip}:{port}" if port else f"tab:{idx}"
            out.append({
                "index": idx,
                "name": v.get("name", "") or f"MuMu-{idx}",
                "android": str(v.get("android_version", "") or "12"),
                "started": bool(v.get("is_android_started") or v.get("is_process_started")),
                "serial": serial,
                "port": str(port or ""),
            })
    out.sort(key=lambda x: int(x["index"]) if x["index"].isdigit() else 9999)
    return out


def get_mumu_info_map():
    """Trả về dict { '127.0.0.1:16384': {'index': '0', 'name': ..., 'android': ...}, ... }"""
    return {t["serial"]: t for t in get_mumu_all_tabs() if t.get("serial")}


def ensure_connected(serial: str):
    if serial and ":" in serial:
        run_adb("connect", serial, timeout=6)


def ensure_adb_root(serial: str) -> bool:
    ensure_connected(serial)
    st = run_adb("get-state", serial=serial, timeout=5).stdout.strip()
    if st != "device":
        return False
    uid = run_adb("shell", "id", serial=serial, timeout=8).stdout
    if "uid=0" not in uid:
        add_log("Bật lại adb root...", serial)
        run_adb("root", serial=serial, timeout=15)
        for _ in range(6):
            time.sleep(1.5)
            ensure_connected(serial)
            if run_adb("get-state", serial=serial, timeout=5).stdout.strip() == "device":
                return True
        return False
    return True


def generate_totp(secret: str):
    clean = re.sub(r"\s+", "", secret).upper()
    if not clean:
        return "", 0
    pad = (-len(clean)) % 8
    clean += "=" * pad
    key = base64.b32decode(clean)
    now = int(time.time())
    msg = struct.pack(">Q", now // 30)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 1000000
    rem = 30 - (now % 30)
    return f"{code:06d}", rem


def dump_ui_nodes(serial: str):
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", serial or "default")
    remote = f"/sdcard/ui_{safe}.xml"
    local = os.path.join(tempfile.gettempdir(), f"pro_trial_ui_{safe}.xml")
    run_adb("shell", "uiautomator", "dump", remote, serial=serial, timeout=15)
    run_adb("pull", remote, local, serial=serial, timeout=15)
    if not os.path.exists(local):
        return []
    try:
        tree = ET.parse(local)
        return list(tree.getroot().iter("node"))
    except Exception:
        return []


def center_of(bounds: str):
    m = re.findall(r"\d+", bounds or "")
    if len(m) != 4:
        return None
    x1, y1, x2, y2 = map(int, m)
    return (x1 + x2) // 2, (y1 + y2) // 2


def tap_text(serial: str, text_match: str, exact=False):
    for n in dump_ui_nodes(serial):
        for attr in ("text", "content-desc"):
            t = n.attrib.get(attr, "")
            if not t:
                continue
            if (exact and t == text_match) or (not exact and text_match.lower() in t.lower()):
                pt = center_of(n.attrib.get("bounds", ""))
                if pt:
                    run_adb("shell", "input", "tap", str(pt[0]), str(pt[1]), serial=serial)
                    return True
    return False


def _port_priority(serial: str) -> int:
    if serial.startswith("127.0.0.1:16"):
        return 0
    if serial.startswith("127.0.0.1:"):
        return 1
    return 2


def list_devices_and_accounts():
    tabs = get_mumu_all_tabs()
    mumu_map = {t["serial"]: t for t in tabs if t.get("serial")}
    ports_to_try = set(COMMON_PORTS)
    for t in tabs:
        if t.get("port"):
            ports_to_try.add(str(t["port"]))

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(lambda p: run_adb("connect", f"127.0.0.1:{p}", timeout=3), ports_to_try))

    res = run_adb("devices", timeout=10)
    raw_devs = [
        line.split("\t")[0].strip()
        for line in res.stdout.splitlines()[1:]
        if "\tdevice" in line
    ]
    # Lọc bỏ port phụ (7555, emulator-555x) nếu đã có port chính 16xxx của MuMu
    has_mumu_16x = any(s.startswith("127.0.0.1:16") for s in raw_devs)
    if has_mumu_16x:
        raw_devs = [
            s for s in raw_devs
            if s != "127.0.0.1:7555" and not s.startswith("emulator-")
        ]
    raw_devs.sort(key=_port_priority)

    def inspect_dev(serial):
        out = run_adb("shell", "dumpsys", "account", serial=serial, timeout=10).stdout
        accs = re.findall(r"Account \{name=([^,]+), type=com\.google\}", out)
        return serial, accs

    online_map = {}
    if raw_devs:
        with ThreadPoolExecutor(max_workers=max(1, len(raw_devs))) as ex:
            for serial, accs in ex.map(inspect_dev, raw_devs):
                online_map[serial] = accs

    items = []
    seen_serials = set()

    # 1) Các máy đang online qua ADB (quét đúng Gmail của từng cổng)
    for serial in raw_devs:
        seen_serials.add(serial)
        info = mumu_map.get(serial, {})
        items.append({
            "serial": serial,
            "port": serial.split(":")[-1] if ":" in serial else serial,
            "accounts": online_map.get(serial, []),
            "pending_email": PENDING_SERIAL_EMAIL.get(serial, ""),
            "manual_hold": MANUAL_HOLD_SERIALS.get(serial, ""),
            "busy_action": DEVICE_BUSY_ACTION.get(serial, ""),
            "index": info.get("index", ""),
            "name": info.get("name", ""),
            "android": info.get("android", ""),
            "started": True,
        })

    # 2) Các tab MuMu đang tắt (vẫn hiển thị để mở/xóa trực quan)
    for t in tabs:
        if t["serial"] not in seen_serials:
            items.append({
                "serial": t["serial"],
                "port": t.get("port", ""),
                "accounts": [],
                "index": t["index"],
                "name": t["name"],
                "android": t["android"],
                "started": bool(t.get("started")),
            })

    return items


def block_google_auto_updates(serial: str, force: bool = False):
    """Khóa tự động cập nhật ngầm của CH Play, Play Services & WebView (tránh văng màn hình xác minh mail & giữ nguyên bản Play Store)."""
    if not serial:
        return
    if not force and serial in UPDATE_BLOCKED_SERIALS:
        return
    if not ensure_adb_root(serial):
        return
    script = "; ".join([
        "settings put global verifier_verify_adb_installs 0",
        "cmd appops set com.android.vending REQUEST_INSTALL_PACKAGES ignore",
        "pm disable-user --user 0 com.android.providers.downloads",
        "pm disable com.android.vending/com.google.android.finsky.emergencyselfupdate.EmergencySelfUpdateService",
        "pm disable com.android.vending/com.google.android.finsky.recoverymode.safeselfupdate.SafeSelfUpdateService",
        "pm disable com.android.vending/com.google.android.finsky.services.PackageUpdateService",
        "pm disable com.android.vending/com.google.android.finsky.installservice.InstallService",
        "pm disable com.android.vending/com.google.android.finsky.installservice.AppRecoveryUpdateService",
        "pm disable com.android.vending/com.google.android.finsky.installservice.DevTriggeredUpdateService",
        "pm disable com.android.vending/com.google.android.finsky.scheduler.process.backgroundimpl.PhoneskyJobServiceBackground",
    ])
    run_adb("shell", f"{script} >/dev/null 2>&1", serial=serial, timeout=20)
    UPDATE_BLOCKED_SERIALS.add(serial)
    add_log("[OK] Đã chặn tự động update CH Play / Play Services (chống văng màn xác minh).", serial)


def install_google_one(serial: str):
    g1_dir = os.path.join(HERE, "backup_apk", "google_one")
    g1 = [
        os.path.join(g1_dir, f)
        for f in ("base.apk", "split_config.en.apk", "split_config.hdpi.apk", "split_config.x86_64.apk")
        if os.path.exists(os.path.join(g1_dir, f))
    ]
    if not g1:
        add_log("[!] Không tìm thấy backup_apk/google_one.", serial)
        return
    add_log("Đang cài Google One từ backup_apk...", serial)
    r = run_adb("install-multiple", "-r", *g1, serial=serial, timeout=120)
    add_log(r.stdout.strip() or r.stderr.strip(), serial)


def _shutdown_and_delete_tab(idx: str, serial: str = "", reason: str = ""):
    tag = f"Tab {idx}"
    if reason:
        add_log(reason, tag)
    else:
        add_log(f"Đang tắt và xóa Tab {idx}...", tag)
    run_mumu("control", "-v", str(idx), "shutdown", timeout=20)
    for _ in range(15):
        time.sleep(1.5)
        chk = run_mumu("info", "-v", str(idx), timeout=10)
        try:
            if chk and not json.loads(chk.stdout).get("is_process_started"):
                break
        except Exception:
            break
    r = run_mumu("delete", "-v", str(idx), timeout=30)
    if serial:
        run_adb("disconnect", serial, timeout=5)
        UPDATE_BLOCKED_SERIALS.discard(serial)
        with BUSY_LOCK:
            PENDING_SERIAL_EMAIL.pop(serial, None)
            MANUAL_HOLD_SERIALS.pop(serial, None)
    add_log(f"[OK] Đã xóa xong Tab {idx}.", tag)
    return r


def prune_surplus_mumu_tabs(max_tabs: int = MAX_MUMU_TABS):
    """Nếu đang có nhiều hơn max_tabs máy MuMu, tự động xóa bớt các máy cũ đang rảnh."""
    with MUMU_CREATE_LOCK:
        tabs = get_mumu_all_tabs()
        if len(tabs) <= max_tabs:
            return
        need_del = len(tabs) - max_tabs
        with BUSY_LOCK:
            busy_snap = set(BUSY_SERIALS) | set(DEVICE_BUSY_ACTION.keys())
        candidates = [t for t in tabs if t.get("serial") not in busy_snap]
        candidates.sort(
            key=lambda t: (
                1 if t.get("started") else 0,
                int(t["index"]) if str(t.get("index", "")).isdigit() else 9999,
            )
        )
        for old_t in candidates[:need_del]:
            _shutdown_and_delete_tab(
                old_t["index"],
                old_t.get("serial", ""),
                reason=f"[*] Dư quá {max_tabs} MuMu — tự động xóa máy cũ Tab {old_t['index']} ({old_t.get('serial', '')})...",
            )


def create_android12_env(reserve_email: str = ""):
    if not os.path.exists(MUMU_MGR):
        add_log("[X] Không tìm thấy MuMuManager.exe")
        return None
    expected_serial = None
    temp_boot_lock = not bool(reserve_email)
    with MUMU_CREATE_LOCK:
        tabs = get_mumu_all_tabs()
        if len(tabs) >= MAX_MUMU_TABS:
            need_del = len(tabs) - (MAX_MUMU_TABS - 1)
            with BUSY_LOCK:
                busy_snap = set(BUSY_SERIALS) | set(DEVICE_BUSY_ACTION.keys())
            candidates = [t for t in tabs if t.get("serial") not in busy_snap]
            candidates.sort(
                key=lambda t: (
                    1 if t.get("started") else 0,
                    int(t["index"]) if str(t.get("index", "")).isdigit() else 9999,
                )
            )
            if len(candidates) < need_del:
                add_log(
                    f"[!] Đã đủ cố định {MAX_MUMU_TABS} giả lập MuMu đang bận — không tạo thêm máy thứ {MAX_MUMU_TABS + 1}.",
                    "Queue",
                )
                return None
            for old_t in candidates[:need_del]:
                _shutdown_and_delete_tab(
                    old_t["index"],
                    old_t.get("serial", ""),
                    reason=f"[*] Giữ cố định tối đa {MAX_MUMU_TABS} MuMu — xóa máy cũ Tab {old_t['index']} ({old_t.get('serial', '')}) để tạo máy mới...",
                )
            time.sleep(1.0)

        add_log("[*] Đang tạo tab giả lập Android 12 mới...")
        res = run_mumu("create", "-n", "1", "--version", "12", timeout=60)
        if not res or res.returncode != 0:
            add_log(f"[X] Tạo máy thất bại: {res.stderr if res else ''}")
            return None
        try:
            created = json.loads(res.stdout)
            new_idx = next(iter(created.keys()))
        except Exception:
            add_log(f"[!] Không đọc được index máy mới: {res.stdout}")
            return None

        try:
            expected_serial = f"127.0.0.1:{16384 + int(new_idx) * 32}"
            with BUSY_LOCK:
                BUSY_SERIALS.add(expected_serial)
                if reserve_email:
                    PENDING_SERIAL_EMAIL[expected_serial] = reserve_email
        except Exception:
            expected_serial = None

        add_log(f"[*] Đã tạo Tab {new_idx} (Android 12). Đang bật ROOT & cấu hình...")
        run_mumu(
            "setting", "-v", str(new_idx),
            "-k", "root_permission", "-val", "true",
            "-k", "performance_mode", "-val", "custom",
            "-k", "performance_mem.custom", "-val", "4",
            "-k", "performance_cpu.custom", "-val", "4",
            "-k", "resolution_mode", "-val", "tablet.1",
            "-k", "resolution_width.custom", "-val", "1600",
            "-k", "resolution_height.custom", "-val", "900",
            "-k", "resolution_dpi.custom", "-val", "240",
            "-k", "window_auto_rotate", "-val", "true",
            timeout=15,
        )
        add_log(f"[*] Đang khởi động Tab {new_idx}...")
        run_mumu("control", "-v", str(new_idx), "launch", timeout=20)

    serial = None
    for _ in range(35):
        time.sleep(3)
        info_res = run_mumu("info", "-v", str(new_idx), timeout=10)
        if not info_res:
            continue
        try:
            info = json.loads(info_res.stdout)
        except Exception:
            continue
        if info.get("is_android_started"):
            ip = info.get("adb_host_ip") or "127.0.0.1"
            port = info.get("adb_port")
            serial = f"{ip}:{port}"
            break

    if not serial:
        if expected_serial:
            with BUSY_LOCK:
                BUSY_SERIALS.discard(expected_serial)
                PENDING_SERIAL_EMAIL.pop(expected_serial, None)
        add_log(f"[!] Tab {new_idx} khởi động quá lâu, hãy kiểm tra thủ công.")
        return None

    with BUSY_LOCK:
        if expected_serial and expected_serial != serial:
            BUSY_SERIALS.discard(expected_serial)
            PENDING_SERIAL_EMAIL.pop(expected_serial, None)
        if reserve_email:
            BUSY_SERIALS.add(serial)
            PENDING_SERIAL_EMAIL[serial] = reserve_email

    add_log(f"[OK] Tab {new_idx} đã boot xong tại {serial}!", serial)
    for _ in range(15):
        ensure_connected(serial)
        boot_ok = run_adb("shell", "getprop", "sys.boot_completed", serial=serial, timeout=6).stdout.strip()
        if boot_ok == "1":
            break
        time.sleep(2)
    install_google_one(serial)
    block_google_auto_updates(serial, force=True)
    if temp_boot_lock:
        with BUSY_LOCK:
            if expected_serial:
                BUSY_SERIALS.discard(expected_serial)
            BUSY_SERIALS.discard(serial)
    add_log("[OK] Môi trường Android 12 mới đã sẵn sàng!", serial)
    return serial


def _resolve_mumu_indices(serials=None, indices=None):
    mumu_map = get_mumu_info_map()
    out = []
    for idx in (indices or []):
        s = str(idx).strip()
        if s and s not in out:
            out.append(s)
    for ser in (serials or []):
        info = mumu_map.get(ser)
        if info and info.get("index") and info["index"] not in out:
            out.append(info["index"])
        elif not info:
            add_log("[!] Không tìm thấy index MuMu tương ứng.", ser)
    return out


def launch_mumu_tabs(serials=None, indices=None):
    idxs = _resolve_mumu_indices(serials, indices)
    for idx in idxs:
        add_log(f"[*] Đang mở cổng Tab {idx}...", f"Tab {idx}")
        run_mumu("control", "-v", idx, "launch", timeout=20)
        serial = None
        for _ in range(30):
            time.sleep(2.5)
            info_res = run_mumu("info", "-v", str(idx), timeout=10)
            if not info_res:
                continue
            try:
                info = json.loads(info_res.stdout)
            except Exception:
                continue
            if info.get("is_android_started"):
                ip = info.get("adb_host_ip") or "127.0.0.1"
                port = info.get("adb_port")
                serial = f"{ip}:{port}"
                break
        if serial:
            ensure_connected(serial)
            add_log(f"[OK] Đã mở cổng Tab {idx} tại {serial}!", serial)
        else:
            add_log(f"[!] Tab {idx} khởi động lâu, hãy bấm Làm mới để kiểm tra.", f"Tab {idx}")


def shutdown_mumu_tabs(serials=None, indices=None):
    idxs = _resolve_mumu_indices(serials, indices)
    for idx in idxs:
        add_log(f"[*] Đang đóng cổng Tab {idx}...", f"Tab {idx}")
        run_mumu("control", "-v", idx, "shutdown", timeout=20)
        add_log(f"[OK] Đã đóng cổng Tab {idx}.", f"Tab {idx}")


def delete_mumu_instances(serials=None, indices=None):
    tabs_by_idx = {t["index"]: t.get("serial", "") for t in get_mumu_all_tabs()}
    idxs = _resolve_mumu_indices(serials, indices)
    for idx in idxs:
        _shutdown_and_delete_tab(idx, tabs_by_idx.get(str(idx), ""))


def rotate_android12_env(serials):
    if serials:
        delete_mumu_instances(serials)
        time.sleep(1.5)
    create_android12_env()


def remove_accounts_flow(serial: str):
    run_adb(
        "shell", "am", "start", "-a", "android.settings.SYNC_SETTINGS", "--activity-clear-top", serial=serial
    )
    time.sleep(2)
    for _ in range(5):
        nodes = dump_ui_nodes(serial)
        target_pt = None
        for n in nodes:
            t = n.attrib.get("text", "")
            if "@gmail.com" in t or ("@" in t and "." in t):
                target_pt = center_of(n.attrib.get("bounds", ""))
                add_log(f"Gỡ tài khoản: {t}", serial)
                break
        if not target_pt:
            break
        run_adb("shell", "input", "tap", str(target_pt[0]), str(target_pt[1]), serial=serial)
        time.sleep(1.5)
        if tap_text(serial, "REMOVE ACCOUNT", exact=True):
            time.sleep(1.2)
            tap_text(serial, "REMOVE ACCOUNT", exact=True)
            time.sleep(2)
        else:
            break


def fill_totp(serial: str, secret: str):
    ensure_connected(serial)
    code, _ = generate_totp(secret)
    if not code:
        add_log("[!] Thiếu 2FA secret.", serial)
        return
    add_log(f"[2FA] Đang điền mã {code}...", serial)
    edit_pt = next_pt = None
    for n in dump_ui_nodes(serial):
        cls = n.attrib.get("class", "")
        txt = n.attrib.get("text", "")
        if "EditText" in cls and not edit_pt:
            edit_pt = center_of(n.attrib.get("bounds", ""))
        if "Button" in cls and txt.strip().lower() == "next":
            next_pt = center_of(n.attrib.get("bounds", ""))
    if edit_pt:
        run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
        time.sleep(0.4)
        run_adb("shell", "input", "text", code, serial=serial)
        time.sleep(0.4)
        if next_pt:
            run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
        add_log("[OK] Đã nhập 2FA và bấm Next.", serial)
    else:
        add_log("[!] Không tìm thấy ô nhập mã 2FA.", serial)


def has_google_account(serial: str, email: str = "") -> bool:
    out = run_adb("shell", "dumpsys", "account", serial=serial, timeout=8).stdout
    if email:
        target = email.strip().lower()
        if "@" not in target:
            target += "@gmail.com"
        return target in out.lower()
    return bool(re.search(r"Account \{name=([^,]+),\s*type=com\.google\}", out))


def _find_next_button(nodes):
    for n in nodes:
        txt = (n.attrib.get("text") or "").strip().lower()
        rid = (n.attrib.get("resource-id") or "").lower()
        if txt in ("next", "tiếp theo") or rid.endswith("next"):
            pt = center_of(n.attrib.get("bounds", ""))
            if pt:
                return pt
    return None


def _adb_type_text(serial: str, text: str):
    """Gõ văn bản/mật khẩu qua ADB an toàn với khoảng trắng và mọi ký tự đặc biệt (@, #, $, !, &, *, ', ", v.v.)."""
    if not text:
        return
    # Tách nếu có chuỗi '%s' thật để tránh Android biến thành dấu cách
    parts = text.split("%s")
    for idx, part in enumerate(parts):
        if part:
            escaped = []
            for ch in part:
                if ch == " ":
                    escaped.append("%s")
                elif ch in r'\"`$&;()|<>?*~#!{}[]^' + "'":
                    escaped.append("\\" + ch)
                else:
                    escaped.append(ch)
            payload = "".join(escaped)
            run_adb("shell", f"input text {payload}", serial=serial, timeout=10)
        if idx < len(parts) - 1:
            run_adb("shell", r"input text \%", serial=serial, timeout=6)
            run_adb("shell", "input text s", serial=serial, timeout=6)


def _detect_login_screen(nodes, email: str):
    """Nhận diện màn hình đăng nhập hiện tại trên giả lập (ưu tiên Email & Password trước xác minh)."""
    texts = []
    for n in nodes:
        t = (n.attrib.get("text") or "").strip()
        d = (n.attrib.get("content-desc") or "").strip()
        if t:
            texts.append(t)
        if d and d != t:
            texts.append(d)
    joined = " | ".join(texts)
    low = joined.lower()

    if "wrong password" in low or "sai mật khẩu" in low:
        return "WRONG_PASSWORD", joined, None, None
    if "recaptcha" in low or "not a robot" in low or "không phải người máy" in low:
        return "RECAPTCHA", joined, None, None
    if "checking info" in low or "đang kiểm tra thông tin" in low:
        return "CHECKING_INFO", joined, None, None

    edit_pt = None
    is_id_field = False
    is_pw_field = False
    for n in nodes:
        cls = n.attrib.get("class", "")
        rid = (n.attrib.get("resource-id") or "").lower()
        is_pw_attr = (n.attrib.get("password") or "").lower() == "true"
        if is_pw_attr or "password" in rid:
            pt = center_of(n.attrib.get("bounds", ""))
            if pt:
                edit_pt = pt
                is_pw_field = True
                break
        if rid == "identifierid":
            edit_pt = center_of(n.attrib.get("bounds", ""))
            is_id_field = True
            break
        if "EditText" in cls and not edit_pt:
            edit_pt = center_of(n.attrib.get("bounds", ""))

    next_pt = _find_next_button(nodes)

    # 1. Ưu tiên nhận diện màn nhập MẬT KHẨU trước tiên (vì cuối trang mật khẩu hay có chữ "Thử cách khác" / "Passkey")
    pw_kws = ("show password", "hiện mật khẩu", "enter your password", "nhập mật khẩu", "forgot password", "quên mật khẩu")
    if edit_pt and (is_pw_field or any(k in low for k in pw_kws)):
        return "PASSWORD_INPUT", joined, edit_pt, next_pt

    # 2. Nhận diện màn nhập EMAIL ban đầu
    if is_id_field or (
        edit_pt and any(k in low for k in ("email or phone", "email hoặc số điện thoại", "forgot email", "bạn quên địa chỉ email"))
    ):
        return "EMAIL_INPUT", joined, edit_pt, next_pt

    # 3. Nhận diện Google Authenticator (2FA có mã secret)
    if "authenticator" in low and edit_pt:
        return "TOTP_INPUT", joined, edit_pt, next_pt
    if "google authenticator" in low and not edit_pt:
        return "TOTP_CHOOSE", joined, None, None

    # 4. Các màn hình xác thực / khôi phục / vướng bảo mật => dừng 100% chờ người dùng tự xử lý
    manual_verify_kws = (
        "verify it's you", "verify it’s you", "xác minh danh tính", "xác minh đó là bạn",
        "confirm your recovery", "xác nhận email khôi phục", "recovery email", "email khôi phục",
        "recovery phone", "số điện thoại khôi phục", "enter a phone number", "nhập số điện thoại",
        "phone number", "số điện thoại", "get a verification code", "nhận mã xác minh",
        "verification code", "mã xác minh", "6-digit code", "mã gồm 6 chữ số",
        "get a code", "gửi mã", "text message", "tin nhắn", "call me", "gọi cho tôi",
        "try another way", "thử cách khác", "confirm your identity", "unusual activity",
        "hoạt động bất thường", "couldn't sign you in", "không thể đăng nhập",
        "couldn't find your google account", "không tìm thấy tài khoản",
        "passkey", "khóa truy cập", "security key", "khóa bảo mật", "backup code", "mã dự phòng",
        "2-step verification", "xác minh 2 bước",
    )
    if any(k in low for k in manual_verify_kws):
        return "MANUAL_VERIFY", joined, None, None

    if "check your" in low or "tap yes" in low or "kiểm tra điện thoại" in low:
        return "PROMPT_WAIT", joined, None, None

    if any(k in texts for k in ("I agree", "Tôi đồng ý", "MORE", "ACCEPT")):
        return "CONSENT", joined, None, None

    if not edit_pt and ("sign in to find the latest" in low or any(t.lower() in ("sign in", "đăng nhập") for t in texts)):
        return "SIGN_IN_BTN", joined, None, None

    return "UNKNOWN", joined, edit_pt, next_pt


def _is_google_auth_in_foreground(serial: str) -> bool:
    """Kiểm tra qua dumpsys xem màn hình đăng nhập/xác minh/cài đặt Google có đang mở sẵn không."""
    out = run_adb("shell", "dumpsys", "activity", "activities", serial=serial, timeout=6).stdout or ""
    for line in out.splitlines():
        low = line.lower()
        if "resumedactivity" in low or "mfocusedapp" in low or "topresumedactivity" in low:
            if any(k in low for k in ("com.google.android.gms", "minutemaid", "addaccount", "accountsettings", "grantcredentials", "webview", "chrome")):
                return True
    return False


def _wait_manual_login_passively(serial: str, email: str) -> bool:
    """Chờ ngầm hoàn toàn (không đụng UI, không đẩy màn hình) cho đến khi người dùng tự đăng nhập xong hoặc bấm Dừng."""
    clean = _norm_email(email)
    with BUSY_LOCK:
        if clean:
            MANUAL_HOLD_SERIALS[serial] = clean
            PENDING_SERIAL_EMAIL[serial] = clean
    while not AUTO_FLOW_STOP.is_set():
        time.sleep(3.0)
        if has_google_account(serial, email):
            time.sleep(1.5)
            for btn in ("I agree", "Tôi đồng ý", "MORE", "ACCEPT"):
                tap_text(serial, btn, exact=True)
            with BUSY_LOCK:
                MANUAL_HOLD_SERIALS.pop(serial, None)
            add_log(f"[OK] Đã nhận tài khoản {email} sau khi bạn xác nhận!", serial)
            return True
    add_log("[!] Đã dừng — giữ nguyên màn hình hiện tại, không làm lại từ đầu.", serial)
    return False


def do_login(serial: str, email: str, password: str, secret: str):
    if AUTO_FLOW_STOP.is_set():
        return False

    ensure_connected(serial)
    if "@" not in email:
        email = email + "@gmail.com"
    clean = _norm_email(email)

    if has_google_account(serial, email):
        with BUSY_LOCK:
            MANUAL_HOLD_SERIALS.pop(serial, None)
        add_log(f"[OK] Tài khoản {email} đã đăng nhập sẵn trên máy!", serial)
        return True

    if AUTO_FLOW_STOP.is_set():
        return False

    auth_fg = _is_google_auth_in_foreground(serial)
    cur_nodes = [] if auth_fg else dump_ui_nodes(serial)
    cur_screen, _, _, _ = _detect_login_screen(cur_nodes, email) if cur_nodes else ("", "", None, None)
    in_gms_auth = auth_fg or any("com.google.android.gms" in (n.attrib.get("package") or "") for n in cur_nodes)
    active_screens = (
        "EMAIL_INPUT", "PASSWORD_INPUT", "TOTP_CHOOSE", "TOTP_INPUT",
        "CONSENT", "MANUAL_VERIFY", "RECAPTCHA", "PROMPT_WAIT", "CHECKING_INFO", "WRONG_PASSWORD",
    )
    if not AUTO_FLOW_STOP.is_set() and not in_gms_auth and cur_screen not in active_screens:
        add_log(f"[*] Mở màn hình đăng nhập cho {email}...", serial)
        run_adb(
            "shell",
            "am",
            "start",
            "-a",
            "android.settings.ADD_ACCOUNT_SETTINGS",
            "--esa",
            "account_types",
            "com.google",
            "--activity-clear-top",
            serial=serial,
        )
        time.sleep(2.5)
    elif in_gms_auth or cur_screen in active_screens:
        add_log("[*] Màn hình đăng nhập đang mở sẵn — tiếp tục trên màn hình hiện tại.", serial)

    last_screen = ""
    wait_msg_screen = ""
    email_done = False
    pw_done = False
    totp_choose_done = False
    totp_done = False
    unknown_after_submit = 0

    step = 0
    while step < 120:
        if AUTO_FLOW_STOP.is_set():
            with BUSY_LOCK:
                MANUAL_HOLD_SERIALS[serial] = clean
            add_log("[!] Đã dừng — giữ nguyên màn hình hiện tại.", serial)
            return False

        if has_google_account(serial, email):
            with BUSY_LOCK:
                MANUAL_HOLD_SERIALS.pop(serial, None)
            add_log(f"[OK] Đăng nhập thành công: {email}", serial)
            return True

        nodes = dump_ui_nodes(serial)
        screen, joined, edit_pt, next_pt = _detect_login_screen(nodes, email)
        if screen != last_screen and screen not in ("UNKNOWN", "CHECKING_INFO"):
            screen_vi = {
                "SIGN_IN_BTN": "Nút Đăng nhập",
                "EMAIL_INPUT": "Nhập Email",
                "PASSWORD_INPUT": "Nhập Mật khẩu",
                "TOTP_CHOOSE": "Chọn phương thức 2FA",
                "TOTP_INPUT": "Nhập mã Authenticator",
                "CONSENT": "Đồng ý điều khoản",
                "MANUAL_VERIFY": "Cần xác minh thủ công",
                "RECAPTCHA": "Cần vượt Captcha",
                "PROMPT_WAIT": "Chờ xác nhận điện thoại",
                "WRONG_PASSWORD": "Sai mật khẩu",
            }.get(screen, screen)
            add_log(f"→ Bước: {screen_vi}", serial)
            last_screen = screen

        # Sai mật khẩu => báo lỗi rõ và thoát ngay để không kẹt hàng đợi
        if screen == "WRONG_PASSWORD":
            add_log("[X] Sai mật khẩu — dừng tài khoản này (giữ nguyên màn hình để bạn sửa nếu cần).", serial)
            return False

        # Vướng xác minh / captcha / prompt => hạn chế tối đa uiautomator dump để KHÔNG làm văng/đơ WebView xác minh mail!
        if screen in ("MANUAL_VERIFY", "RECAPTCHA", "PROMPT_WAIT"):
            if wait_msg_screen != screen:
                add_log(f"[!] Đang ở bước {screen_vi} — giữ yên màn hình chờ bạn xác nhận (không quét dồn dập tránh văng)...", serial)
                wait_msg_screen = screen
            for _ in range(4):
                if AUTO_FLOW_STOP.is_set():
                    break
                time.sleep(2.5)
                if has_google_account(serial, email):
                    time.sleep(1.2)
                    for btn in ("I agree", "Tôi đồng ý", "MORE", "ACCEPT"):
                        tap_text(serial, btn, exact=True)
                    with BUSY_LOCK:
                        MANUAL_HOLD_SERIALS.pop(serial, None)
                    add_log(f"[OK] Đăng nhập thành công: {email}", serial)
                    return True
            continue
        if screen not in ("MANUAL_VERIFY", "RECAPTCHA", "PROMPT_WAIT", "TOTP_CHOOSE", "TOTP_INPUT"):
            wait_msg_screen = ""

        if screen == "CHECKING_INFO":
            time.sleep(2.0)
            continue

        if screen == "UNKNOWN":
            if email_done or pw_done:
                unknown_after_submit += 1
                if unknown_after_submit == 4:
                    add_log("[!] Gặp màn hình phụ lạ sau khi nhập thông tin — đang chờ kiểm tra...", serial)
                time.sleep(2.5)
                continue
            step += 1
            time.sleep(2.0)
            continue

        unknown_after_submit = 0

        if screen == "SIGN_IN_BTN" and not email_done:
            step += 1
            tap_text(serial, "Sign in", exact=True) or tap_text(serial, "Đăng nhập", exact=True)
            time.sleep(2.5)
            continue

        if screen == "EMAIL_INPUT" and edit_pt:
            if not email_done:
                step += 1
                run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.6)
                run_adb("shell", "input", "keyevent", "123", serial=serial)
                _adb_type_text(serial, email)
                time.sleep(0.5)
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                else:
                    run_adb("shell", "input", "keyevent", "66", serial=serial)
                email_done = True
                add_log(f"Đã nhập email: {email}", serial)
                time.sleep(3.0)
            else:
                # Đợi thêm 1 nhịp phòng trang tải chậm; nếu vẫn kẹt ở Email thì báo và chờ kiểm tra
                time.sleep(2.5)
                nodes2 = dump_ui_nodes(serial)
                scr2, _, _, _ = _detect_login_screen(nodes2, email)
                if scr2 == "EMAIL_INPUT":
                    add_log("[!] Chưa qua được bước Email (kiểm tra lại tài khoản/captcha) — đang chờ...", serial)
                    email_done = False
                    time.sleep(2.5)
            continue

        if screen == "PASSWORD_INPUT" and edit_pt:
            if not pw_done:
                step += 1
                run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.6)
                _adb_type_text(serial, password)
                time.sleep(0.5)
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                else:
                    run_adb("shell", "input", "keyevent", "66", serial=serial)
                pw_done = True
                add_log("Đã nhập mật khẩu → chờ xác thực...", serial)
                time.sleep(3.5)
            else:
                time.sleep(2.5)
                nodes2 = dump_ui_nodes(serial)
                scr2, _, _, _ = _detect_login_screen(nodes2, email)
                if scr2 == "WRONG_PASSWORD":
                    add_log("[X] Sai mật khẩu — dừng tài khoản này.", serial)
                    return False
                if scr2 == "PASSWORD_INPUT":
                    add_log("[!] Chưa qua được bước Mật khẩu — đang chờ kiểm tra...", serial)
                    time.sleep(2.5)
            continue

        if screen == "TOTP_CHOOSE":
            if secret and not totp_choose_done:
                step += 1
                tap_text(serial, "Google Authenticator")
                totp_choose_done = True
                time.sleep(2.5)
            else:
                if wait_msg_screen != "TOTP_CHOOSE":
                    add_log("[!] Cần chọn phương thức 2FA thủ công — giữ yên chờ bạn chọn trên giả lập...", serial)
                    wait_msg_screen = "TOTP_CHOOSE"
                time.sleep(6.0)
            continue

        if screen == "TOTP_INPUT":
            if secret and not totp_done:
                step += 1
                fill_totp(serial, secret)
                totp_done = True
                time.sleep(3.0)
            else:
                if wait_msg_screen != "TOTP_INPUT":
                    add_log("[!] Đang chờ nhập/xác nhận mã 2FA trên giả lập...", serial)
                    wait_msg_screen = "TOTP_INPUT"
                time.sleep(6.0)
            continue

        if screen == "CONSENT":
            step += 1
            for btn in ("I agree", "Tôi đồng ý", "MORE", "ACCEPT"):
                if tap_text(serial, btn, exact=True):
                    time.sleep(2.5)
                    break
            continue

        step += 1
        time.sleep(2.0)

    with BUSY_LOCK:
        MANUAL_HOLD_SERIALS[serial] = clean
    add_log(f"[!] Quá thời gian tự động — giữ nguyên màn hình {serial} để bạn kiểm tra.", serial)
    return False


def mark_email_finished(email: str):
    if not email:
        return
    clean = email.strip().lower()
    if "@" not in clean:
        clean += "@gmail.com"
    global FINISHED_BROWSER_SEQ
    with LOGS_LOCK:
        FINISHED_BROWSER_SEQ += 1
        FINISHED_BROWSER_EVENTS.append({"id": FINISHED_BROWSER_SEQ, "email": clean})
        if len(FINISHED_BROWSER_EVENTS) > 100:
            del FINISHED_BROWSER_EVENTS[:-100]


def _norm_email(email: str) -> str:
    clean = (email or "").strip().lower()
    if clean and "@" not in clean:
        clean += "@gmail.com"
    return clean


def _frida_port_for_serial(serial: str, fallback_idx: int = 0) -> int:
    """Gắn mỗi cổng giả lập một frida-port cố định riêng biệt để không bao giờ đụng cổng."""
    if serial and ":" in serial:
        try:
            p = int(serial.rsplit(":", 1)[1])
            if p >= 16384 and (p - 16384) % 32 == 0:
                return 27042 + ((p - 16384) // 32)
            return 27100 + (p % 500)
        except ValueError:
            pass
    return 27042 + fallback_idx


def allocate_emulator_for_email(email: str):
    """Tìm 1 máy A12 đang rảnh & sạch (hoặc đã có/được giữ riêng cho đúng email này); nếu bận/đã có mail khác thì tự tạo máy A12 mới."""
    if AUTO_FLOW_STOP.is_set():
        return None
    clean = _norm_email(email)

    items = list_devices_and_accounts()
    with BUSY_LOCK:
        # Ưu tiên máy đang mở đã có sẵn đúng tài khoản này hoặc đang giữ chờ xác nhận cho đúng tài khoản này
        for it in items:
            ser = it.get("serial")
            if not it.get("started") or not ser or ser in BUSY_SERIALS:
                continue
            accs = [a.lower() for a in (it.get("accounts") or [])]
            reserved = PENDING_SERIAL_EMAIL.get(ser)
            if clean and (clean in accs or reserved == clean):
                BUSY_SERIALS.add(ser)
                PENDING_SERIAL_EMAIL[ser] = clean
                return ser
        # Tiếp theo: chọn máy đang mở chưa có tài khoản nào, không bị giữ cho mail khác và đang rảnh
        for it in items:
            ser = it.get("serial")
            if not it.get("started") or not ser or ser in BUSY_SERIALS:
                continue
            if not (it.get("accounts") or []) and ser not in PENDING_SERIAL_EMAIL:
                BUSY_SERIALS.add(ser)
                if clean:
                    PENDING_SERIAL_EMAIL[ser] = clean
                return ser

    if AUTO_FLOW_STOP.is_set():
        return None
    add_log(f"[*] Không có máy trống đang bật cho {clean or 'tài khoản'} — tự động tạo máy A12 mới (ROOT + Google One)...", "Queue")
    serial = create_android12_env(reserve_email=clean)
    if serial:
        with BUSY_LOCK:
            BUSY_SERIALS.add(serial)
            if clean:
                PENDING_SERIAL_EMAIL[serial] = clean
    return serial


def _format_pro_trial_line(line: str, scan_only: bool):
    """Chuyển đổi và lọc gọn output tiếng Trung của pro_trials.py sang tiếng Việt súc tích."""
    s = line.strip()
    if not s:
        return None
    if "frida-server" in s and "已监听" in s:
        m = re.search(r"已监听\s*(\d+)", s)
        port_txt = f" (cổng {m.group(1)})" if m else ""
        return f"[*] Kết nối Frida thành công{port_txt} — đang kiểm tra gói ưu đãi..."
    if "下载 https://" in s:
        return "[*] Đang tải frida-server lần đầu cho máy..."
    if "共 " in s and "份" in s and "最长" in s:
        m = re.search(r"共\s*(\d+)\s*份，最长\s*([^，]+)", s)
        if m:
            cnt = m.group(1)
            dur = m.group(2).replace("个月", " tháng").replace("(1 年)", " (1 năm)").strip()
            return f"[OK] Tìm thấy {cnt} gói dùng thử (dài nhất: {dur})"
    if scan_only and re.match(r"^\d+\s+g1\.", s):
        parts = s.split()
        if len(parts) >= 4:
            dur = " ".join(parts[3:]).replace("个月", " tháng").replace("(1 年)", "")
            return f"   • #{parts[0]} {parts[1]} → {dur}"
    if "收银台已拉起" in s:
        return "✅ ĐÃ MỞ BẢNG THANH TOÁN (收银台已拉起) — Kiểm tra US$0.00 rồi bấm Đăng ký trên giả lập!"
    if "没有查到任何免费试用" in s or "没有可用免费试用" in s:
        return "[!] Tài khoản/khu vực này hiện không có gói dùng thử US$0.00 nào."
    if "Play 商店未启动" in s:
        return "[X] CH Play chưa khởi động kịp — hãy bấm 🛠 Fix lỗi để chạy lại."
    if "没有可用 Activity" in s:
        return "[X] Google One chưa mở màn hình chính — hãy bấm 🛠 Fix lỗi để chạy lại."
    if s.startswith("[X]") or "运行出错" in s or "Traceback" in s:
        err = s.replace("运行出错：", "").replace("[X]", "").strip()
        return f"[X] Lỗi khi mở Pop ({err}) — hãy bấm 🛠 Fix lỗi để thử lại."
    return None


def run_emulator_auto_flow(serial: str, email: str, password: str, secret: str, idx: int = 0, run_trials: bool = True):
    clean = _norm_email(email)
    locked_dev = False
    try:
        if AUTO_FLOW_STOP.is_set():
            return
        if not serial:
            serial = allocate_emulator_for_email(email)
        if not serial or AUTO_FLOW_STOP.is_set():
            if not serial and not AUTO_FLOW_STOP.is_set():
                add_log(f"[X] Không tạo/khởi động được máy A12 cho {email}.", "Queue")
            return

        if not _try_acquire_device(serial, "Auto Đăng nhập"):
            return
        locked_dev = True

        add_log(f"[*] Bắt đầu xử lý {clean}...", serial)
        ensure_connected(serial)
        block_google_auto_updates(serial)
        g1_check = run_adb("shell", "pm", "path", "com.google.android.apps.subscriptions.red", serial=serial, timeout=8).stdout
        if "package:" not in g1_check and not AUTO_FLOW_STOP.is_set():
            add_log("[*] Máy chưa có Google One — đang cài đặt...", serial)
            install_google_one(serial)

        if AUTO_FLOW_STOP.is_set():
            add_log("[!] Đã dừng — không đẩy màn hình đăng nhập.", serial)
            return

        if email and password:
            ok = do_login(serial, email, password, secret)
            if not ok:
                if clean:
                    with BUSY_LOCK:
                        PENDING_SERIAL_EMAIL[serial] = clean
                        MANUAL_HOLD_SERIALS[serial] = clean
                return
        else:
            add_log("[!] Thiếu email hoặc mật khẩu.", serial)
            return

        if AUTO_FLOW_STOP.is_set():
            return

        if run_trials:
            with BUSY_LOCK:
                DEVICE_BUSY_ACTION[serial] = "Mở Pop"
            time.sleep(2.0)
            if not AUTO_FLOW_STOP.is_set():
                run_pro_trials_one(serial, _frida_port_for_serial(serial, idx), scan_only=False, _already_locked=True)

        mark_email_finished(email)
        add_log(f"[OK] Hoàn tất quy trình cho {email}!", serial)
    except Exception as e:
        add_log(f"[X] Lỗi quy trình đăng nhập: {e}", serial or "Queue")
    finally:
        if locked_dev and serial:
            _release_device(serial)
        with BUSY_LOCK:
            if serial:
                BUSY_SERIALS.discard(serial)
            if clean:
                ACTIVE_EMAILS.discard(clean)


def run_emulator_auto_queue(target_creds, target_serials=None, workers: int = 2, run_trials: bool = False):
    AUTO_FLOW_STOP.clear()
    prune_surplus_mumu_tabs(MAX_MUMU_TABS)
    deduped = []
    seen = set()
    skipped_overflow = 0
    with BUSY_LOCK:
        avail_slots = max(0, MAX_MUMU_TABS - len(BUSY_SERIALS))
        for email, pw, secret in target_creds:
            clean = _norm_email(email)
            if not clean or clean in seen or clean in ACTIVE_EMAILS:
                continue
            seen.add(clean)
            if len(deduped) >= avail_slots:
                skipped_overflow += 1
                continue
            ACTIVE_EMAILS.add(clean)
            deduped.append((email, pw, secret))

    if not deduped:
        if skipped_overflow > 0:
            add_log(f"[!] Đang có đủ {MAX_MUMU_TABS} máy MuMu đang chạy — đợi máy hiện tại xong rồi bấm Chạy tiếp.", "Queue")
        else:
            add_log("[!] Các tài khoản này đang được xử lý rồi — bỏ qua thao tác bấm trùng.", "Queue")
        return

    if skipped_overflow > 0:
        add_log(
            f"[*] Cố định tối đa {MAX_MUMU_TABS} MuMu: chạy {len(deduped)} Gmail trước (còn {skipped_overflow} dòng giữ trong ô nhập để bấm Chạy tiếp sau khi thanh toán xong).",
            "Queue",
        )

    total = len(deduped)
    workers = max(1, min(int(workers or total), MAX_MUMU_TABS, total))
    add_log(f"[*] Chạy {workers} luồng cho {total} tài khoản (cố định tối đa {MAX_MUMU_TABS} MuMu, thừa/cũ tự xóa tạo mới)...", "Queue")

    q = queue.Queue()
    for idx, cred in enumerate(deduped):
        q.put((idx, cred))

    def _worker(wid: int):
        while not AUTO_FLOW_STOP.is_set():
            try:
                idx, (email, pw, secret) = q.get_nowait()
            except queue.Empty:
                break
            try:
                run_emulator_auto_flow("", email, pw, secret, idx=idx, run_trials=run_trials)
            finally:
                q.task_done()

    threads = [threading.Thread(target=_worker, args=(w + 1,), daemon=True) for w in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    add_log("[OK] Đã xử lý xong hàng đợi.", "Queue")


def run_pro_trials_one(serial: str, frida_port: int, scan_only: bool, _already_locked: bool = False):
    label = "Quét gói" if scan_only else "Mở Pop"
    if not _already_locked and not _try_acquire_device(serial, label):
        return
    try:
        if not ensure_adb_root(serial):
            add_log(f"[X] Máy {serial} chưa kết nối ADB — hãy bật máy hoặc bấm Làm mới.", serial)
            return
        g1_check = run_adb("shell", "pm", "path", "com.google.android.apps.subscriptions.red", serial=serial, timeout=8).stdout or ""
        if "package:" not in g1_check:
            add_log("[*] Máy này chưa cài Google One — tự động cài đặt từ backup_apk...", serial)
            install_google_one(serial)
        add_log(f"[*] Đang khởi động CH Play & Google One ({label})...", serial)
        run_adb("shell", "monkey", "-p", "com.android.vending", "-c", "android.intent.category.LAUNCHER", "1", serial=serial, timeout=10)
        time.sleep(2.5)
        run_adb("shell", "monkey", "-p", "com.google.android.apps.subscriptions.red", "-c", "android.intent.category.LAUNCHER", "1", serial=serial, timeout=10)
        time.sleep(1.5)

        env = os.environ.copy()
        env["ADB_PATH"] = ADB_EXE
        adb_dir = os.path.dirname(ADB_EXE)
        if adb_dir:
            env["PATH"] = adb_dir + os.pathsep + env.get("PATH", "")
        cmd = [
            sys.executable,
            os.path.join(HERE, "pro_trials.py"),
            "--serial",
            serial,
            "--frida-port",
            str(frida_port),
        ]
        if scan_only:
            cmd.append("--scan")
        proc = subprocess.Popen(
            cmd,
            cwd=HERE,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with RUNNING_PROCS_LOCK:
            RUNNING_PROCS.add(proc)
        try:
            for line in proc.stdout:
                formatted = _format_pro_trial_line(line, scan_only)
                if formatted:
                    add_log(formatted, serial)
            rc = proc.wait()
            if rc != 0:
                add_log(f"[!] Tiến trình kết thúc với mã {rc}.", serial)
        finally:
            with RUNNING_PROCS_LOCK:
                RUNNING_PROCS.discard(proc)
    finally:
        if not _already_locked:
            _release_device(serial)


def run_pro_trials_parallel(serials, scan_only: bool):
    def _worker(pair):
        idx, serial = pair
        run_pro_trials_one(serial, _frida_port_for_serial(serial, idx), scan_only)

    with ThreadPoolExecutor(max_workers=max(1, len(serials))) as ex:
        list(ex.map(_worker, enumerate(serials)))


def fix_and_retry_one(serial: str, frida_port: int):
    if not _try_acquire_device(serial, "Fix lỗi"):
        return
    try:
        if not ensure_adb_root(serial):
            add_log(f"[X] Máy {serial} chưa kết nối ADB — hãy bật máy hoặc bấm Làm mới.", serial)
            return
        add_log("[*] Đang xóa cache CH Play & Google One rồi mở lại Pop...", serial)
        run_adb("shell", "am", "force-stop", "com.android.vending", serial=serial, timeout=10)
        r1 = run_adb("shell", "pm", "clear", "com.android.vending", serial=serial, timeout=15).stdout.strip()
        run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=serial, timeout=10)
        r2 = run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=serial, timeout=15).stdout.strip()
        add_log(f"[OK] Đã xóa cache (CH Play: {r1}, Google One: {r2})", serial)
        time.sleep(1.0)
        run_pro_trials_one(serial, frida_port, scan_only=False, _already_locked=True)
    finally:
        _release_device(serial)


def fix_and_retry_parallel(serials):
    def _worker(pair):
        idx, serial = pair
        fix_and_retry_one(serial, _frida_port_for_serial(serial, idx))

    with ThreadPoolExecutor(max_workers=max(1, len(serials))) as ex:
        list(ex.map(_worker, enumerate(serials)))


HTML_PAGE = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Google AI Pro Trial Manager</title>
<style>
  :root {
    --bg: #070b14;
    --surface: #0f172a;
    --surface-2: #1e293b;
    --border: rgba(148,163,184,0.16);
    --border-hi: rgba(59,130,246,0.55);
    --text: #f8fafc;
    --muted: #94a3b8;
    --accent: #3b82f6;
    --green: #10b981;
    --red: #ef4444;
    --amber: #f59e0b;
    --radius: 14px;
    --mono: ui-monospace, SFMono-Regular, "JetBrains Mono", Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    min-height: 100vh;
    background:
      radial-gradient(900px 400px at 8% -10%, rgba(16,185,129,0.12), transparent 60%),
      radial-gradient(800px 380px at 95% 0%, rgba(59,130,246,0.14), transparent 55%),
      var(--bg);
    color: var(--text);
    font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
    padding: 16px 20px 28px;
  }
  .shell { max-width: 1360px; margin: 0 auto; display: grid; gap: 14px; }

  /* Header + Quick Guide */
  .topbar {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    background: rgba(15,23,42,0.92);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 14px 18px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.3);
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo {
    width: 40px; height: 40px; border-radius: 11px;
    background: linear-gradient(135deg, #10b981, #3b82f6);
    display: grid; place-items: center; font-weight: 800; font-size: 16px; color: #fff;
  }
  .brand h1 { margin: 0; font-size: 17px; font-weight: 700; }
  .brand p { margin: 2px 0 0; font-size: 12.5px; color: var(--muted); }
  .stats { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px;
    background: rgba(7,11,20,0.75); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 999px; font-size: 12.5px; color: var(--muted);
  }
  .pill b { color: var(--text); font-family: var(--mono); }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 0 3px rgba(16,185,129,0.22); }

  .steps-strip {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px;
  }
  @media (max-width: 900px) { .steps-strip { grid-template-columns: 1fr; } }
  .step-item {
    display: flex; align-items: center; gap: 10px;
    background: rgba(15,23,42,0.65); border: 1px solid var(--border);
    border-radius: 12px; padding: 9px 13px; font-size: 12.5px; color: #cbd5e1;
  }
  .step-num {
    width: 22px; height: 22px; border-radius: 50%; flex-shrink: 0;
    background: rgba(59,130,246,0.2); color: #60a5fa;
    display: grid; place-items: center; font-weight: 700; font-size: 12px;
  }

  /* Main 2-column grid */
  .grid { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(380px, 0.95fr); gap: 14px; align-items: start; }
  @media (max-width: 1040px) { .grid { grid-template-columns: 1fr; } }
  .col { display: grid; gap: 14px; }

  /* Cards */
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px 18px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.22);
  }
  .card.primary-card {
    border-color: rgba(16,185,129,0.32);
    background: linear-gradient(180deg, rgba(16,185,129,0.05) 0%, var(--surface) 90px);
  }
  .card-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .card-title {
    display: flex; align-items: center; gap: 8px;
    font-size: 14.5px; font-weight: 700; color: #f1f5f9;
  }

  /* Buttons */
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  button {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    border: 1px solid transparent; border-radius: 10px;
    padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
    color: #fff; background: #2563eb;
    transition: filter .15s ease, transform .08s ease, border-color .15s ease;
  }
  button:hover { filter: brightness(1.1); }
  button:active { transform: scale(0.99); }
  button.sm { padding: 6px 10px; font-size: 12px; border-radius: 8px; }
  button.green { background: linear-gradient(180deg, #10b981, #059669); box-shadow: 0 4px 14px rgba(16,185,129,0.28); }
  button.purple { background: linear-gradient(180deg, #6366f1, #4f46e5); }
  button.amber { background: linear-gradient(180deg, #f59e0b, #d97706); color: #090d16; font-weight: 700; }
  button.red { background: rgba(239,68,68,0.16); color: #fca5a5; border-color: rgba(239,68,68,0.38); }
  button.red:hover { background: #dc2626; color: #fff; }
  button.ghost { background: rgba(30,41,59,0.75); color: #cbd5e1; border-color: var(--border); }
  button.ghost:hover { border-color: rgba(148,163,184,0.4); color: #fff; }
  button.hero { padding: 12px 18px; font-size: 14px; border-radius: 11px; }

  /* Inputs & Stepper */
  textarea {
    width: 100%; min-height: 92px;
    background: #070b14; color: #f8fafc;
    border: 1px solid rgba(148,163,184,0.24); border-radius: 11px;
    padding: 11px 13px; font-size: 13px; font-family: var(--mono); line-height: 1.55;
    resize: vertical; outline: none; transition: border-color .15s ease, box-shadow .15s ease;
  }
  textarea:focus { border-color: var(--green); box-shadow: 0 0 0 3px rgba(16,185,129,0.16); }

  .worker-box {
    display: inline-flex; align-items: center; gap: 4px;
    background: #070b14; border: 1px solid var(--border); border-radius: 11px;
    padding: 4px 6px; height: 44px;
  }
  .worker-box span { font-size: 12.5px; color: var(--muted); padding: 0 4px; }
  .worker-box button { width: 28px; height: 32px; padding: 0; border-radius: 7px; font-size: 15px; }
  .worker-box input {
    width: 30px; background: transparent; color: #38bdf8; border: none;
    font-family: var(--mono); font-weight: 700; font-size: 14px; text-align: center; outline: none;
  }
  input[type=number]::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }

  /* Device list */
  .dev-list { display: grid; gap: 9px; }
  .dev-item {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    background: #090e1a; border: 1px solid var(--border);
    border-radius: 12px; padding: 11px 14px; cursor: pointer;
    transition: border-color .15s ease, background .15s ease;
  }
  .dev-item:hover { border-color: rgba(148,163,184,0.34); }
  .dev-item.active { border-color: var(--border-hi); background: rgba(59,130,246,0.07); }
  .dev-left { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .dev-item input[type=checkbox] { width: 17px; height: 17px; accent-color: var(--accent); cursor: pointer; margin: 0; }
  .dev-title { font-weight: 700; font-size: 13.5px; color: #f8fafc; }
  .dev-sub { font-family: var(--mono); font-size: 12px; color: var(--muted); }
  .chip {
    font-size: 12px; padding: 3px 9px; border-radius: 999px;
    background: rgba(148,163,184,0.12); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.16);
  }
  .chip.acc { background: rgba(16,185,129,0.14); color: #34d399; border-color: rgba(16,185,129,0.3); font-weight: 600; }
  .chip.pending { background: rgba(245,158,11,0.15); color: #fbbf24; border-color: rgba(245,158,11,0.35); font-weight: 600; }
  .chip.busy { background: rgba(59,130,246,0.18); color: #60a5fa; border-color: rgba(59,130,246,0.4); font-weight: 600; }
  .chip.empty { color: var(--muted); }
  button:disabled, button.cooling { opacity: 0.48; pointer-events: none; filter: grayscale(0.25); }

  .bulk-bar {
    margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }

  /* Advanced panel */
  details.adv-panel { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 13px 18px; }
  details.adv-panel summary { cursor: pointer; font-size: 13.5px; font-weight: 600; color: var(--muted); user-select: none; list-style: none; display: flex; align-items: center; justify-content: space-between; }
  details.adv-panel summary:hover { color: var(--text); }
  details.adv-panel summary::-webkit-details-marker { display: none; }
  details.adv-panel summary::after { content: "▾ Mở rộng"; font-size: 12px; }
  details.adv-panel[open] summary::after { content: "▴ Thu gọn"; }
  details.adv-panel[open] .adv-body { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border); display: grid; gap: 10px; }

  .totp-box {
    display: inline-flex; align-items: center; gap: 8px;
    background: #070b14; border: 1px solid rgba(16,185,129,0.32);
    border-radius: 9px; padding: 5px 12px; cursor: pointer;
  }
  .totp-code { font-family: var(--mono); font-size: 16px; font-weight: 800; letter-spacing: 2px; color: #34d399; }
  .totp-rem { font-size: 11.5px; color: var(--muted); font-family: var(--mono); }
  .action-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 8px; }
  .action-grid button { width: 100%; padding: 8px 10px; font-size: 12.5px; }

  /* Right Console + Filter Tabs */
  .console-card { position: sticky; top: 16px; display: flex; flex-direction: column; height: calc(100vh - 115px); min-height: 520px; }
  .filter-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
  .ftab {
    padding: 4px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 600; cursor: pointer;
    background: #090e1a; color: var(--muted); border: 1px solid var(--border);
  }
  .ftab.active { background: rgba(59,130,246,0.2); color: #60a5fa; border-color: rgba(59,130,246,0.45); }
  .terminal {
    flex: 1; background: #050811; border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; overflow: auto; font-family: var(--mono); font-size: 12px; line-height: 1.6;
  }
  .log-line { white-space: pre-wrap; word-break: break-word; padding: 1px 0; color: #cbd5e1; }
  .log-ok { color: #34d399; }
  .log-banner {
    color: #ecfdf5; background: rgba(16,185,129,0.18); border-left: 3px solid #10b981;
    padding: 4px 8px; margin: 3px 0; border-radius: 4px; font-weight: 700;
  }
  .log-err { color: #f87171; }
  .log-warn { color: #fbbf24; }
  .log-info { color: #60a5fa; }
  .log-ts { color: #475569; margin-right: 5px; }

  .toast {
    position: fixed; right: 22px; bottom: 22px; z-index: 99;
    background: #1e293b; color: #f8fafc; border: 1px solid rgba(59,130,246,0.5);
    padding: 10px 16px; border-radius: 12px; font-size: 13px; font-weight: 500;
    box-shadow: 0 12px 30px rgba(0,0,0,0.45);
    opacity: 0; transform: translateY(10px); pointer-events: none; transition: all .2s ease;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="logo">G1</div>
      <div>
        <h1>Google AI Pro Trial Manager</h1>
        <p>Tự động 1 máy = 1 tài khoản • Có xác minh sẽ tự dừng chờ • Chạy song song độc lập</p>
      </div>
    </div>
    <div class="stats">
      <span class="pill"><span class="dot"></span> Đang hoạt động</span>
      <span class="pill">Máy đang bật: <b id="statOnline">0</b></span>
      <span class="pill">Tài khoản chờ: <b id="statCreds">0</b></span>
      <button class="sm ghost" onclick="createDesktopShortcut()" title="Tạo nút bấm mở nhanh ngoài màn hình Desktop">📌 Ghim nút ra Desktop</button>
    </div>
  </header>

  <div class="steps-strip">
    <div class="step-item"><span class="step-num">1</span><span>Dán 1 hoặc nhiều dòng <code>email|matkhau|2fa</code> vào ô bên dưới</span></div>
    <div class="step-item"><span class="step-num">2</span><span>Bấm <b>Chạy Tự Động</b> (nếu hỏi SĐT/xác minh, tự bấm trên giả lập)</span></div>
    <div class="step-item"><span class="step-num">3</span><span>Khi Pop hiện <b>US$0.00</b> trên giả lập → bấm <b>Đăng ký</b> (lỗi thì bấm <b>Fix lỗi</b>)</span></div>
  </div>

  <main class="grid">
    <div class="col">
      <!-- BƯỚC 1: NHẬP TÀI KHOẢN & CHẠY TỰ ĐỘNG -->
      <section class="card primary-card">
        <div class="card-head">
          <div class="card-title">🚀 Bảng Chạy Tự Động</div>
          <div class="row">
            <span id="credHint" style="font-size:12px;color:var(--muted);">Chưa dán tài khoản</span>
            <button class="sm ghost" onclick="clearCredsBox()">Xóa trắng ô</button>
          </div>
        </div>
        <div style="margin-bottom:12px;">
          <textarea id="creds" oninput="updateCredCount()" placeholder="Dán danh sách tài khoản (mỗi dòng 1 nick):&#10;email1@gmail.com|MatKhau123|ma_2fa_neu_co&#10;email2@gmail.com|MatKhau456|ma_2fa_neu_co"></textarea>
        </div>
        <div class="row">
          <button class="green hero" style="flex:1.6;" onclick="runEmulatorAutoFlow(false, true)">🚀 Chạy Tự Động (Đăng nhập → Mở Pop)</button>
          <button class="purple hero" style="flex:1;" onclick="runEmulatorAutoFlow(false, false)">🔑 Chỉ Đăng nhập</button>
          <div class="worker-box" title="Số luồng chạy cùng lúc (cố định tối đa 2 MuMu)">
            <span>Luồng</span>
            <button class="ghost" type="button" onclick="stepWorkers(-1)">−</button>
            <input type="number" id="autoWorkers" value="2" min="1" max="2">
            <button class="ghost" type="button" onclick="stepWorkers(1)">＋</button>
          </div>
          <button class="red hero" onclick="stopAutoFlow()">⏹ Dừng</button>
        </div>
      </section>

      <!-- BƯỚC 2: DANH SÁCH MÁY GIẢ LẬP -->
      <section class="card">
        <div class="card-head">
          <div class="card-title">📱 Danh sách Máy Giả Lập</div>
          <div class="row">
            <button class="sm purple" onclick="createAndroid12()">＋ Tạo thêm máy A12</button>
            <button class="sm ghost" onclick="refreshDevices()">↻ Làm mới</button>
          </div>
        </div>

        <div id="devList" class="dev-list">
          <div style="color:var(--muted);font-size:13px;">Đang quét thiết bị...</div>
        </div>

        <div class="bulk-bar">
          <div class="row" style="gap:6px;">
            <button class="sm ghost" onclick="selectAll(true)">Chọn hết</button>
            <button class="sm ghost" onclick="selectAll(false)">Bỏ chọn</button>
            <span style="font-size:12px;color:var(--muted);">Đã tích: <b id="statSelected" style="color:#fff;">0</b></span>
          </div>
          <div class="row" style="gap:6px;">
            <button class="sm green" onclick="doAction('/api/run_trials', {scan:false}, 'Đang mở Pop thanh toán cho các máy đã chọn...')">💳 Mở Pop (đã tích)</button>
            <button class="sm amber" onclick="doAction('/api/fix_and_retry', null, 'Đang xóa cache & chạy lại các máy đã tích...')">🛠 Fix lỗi (đã tích)</button>
            <button class="sm ghost" onclick="doAction('/api/clean_all', null, 'Đang dọn sạch các máy đã tích...')">🧹 Dọn sạch</button>
            <button class="sm ghost" onclick="shutdownSelected()">⏹ Tắt</button>
            <button class="sm red" onclick="deleteSelected()">🗑 Xóa</button>
          </div>
        </div>
      </section>

      <!-- BƯỚC 3: CÔNG CỤ PHỤ (THU GỌN) -->
      <details class="adv-panel">
        <summary><span>⚙ Công cụ phụ &amp; Lấy mã 2FA thủ công</span></summary>
        <div class="adv-body">
          <div class="row">
            <button class="ghost sm" onclick="runEmulatorAutoFlow(true, true)">▶ Chạy thử 1 dòng đầu</button>
            <button class="ghost sm" onclick="doAction('/api/fill_totp', null, 'Đang điền mã 2FA...')">🔑 Tự gõ 2FA vào máy chọn</button>
            <button class="ghost sm" onclick="getTotp()">Copy mã 2FA</button>
            <div class="totp-box" onclick="getTotp()" title="Bấm để lấy & copy mã 2FA của dòng đầu">
              <span class="totp-code" id="totp">------</span>
              <span class="totp-rem" id="totpRem"></span>
            </div>
          </div>
          <div class="action-grid">
            <button class="ghost" onclick="doAction('/api/run_trials', {scan:true}, 'Đang quét SKU (--scan)...')">🔍 Chỉ kiểm tra gói (--scan)</button>
            <button class="ghost" onclick="rotateAndroid12()">🔄 Xóa máy cũ → Tạo mới</button>
            <button class="ghost" onclick="doAction('/api/remove_account', null, 'Đang gỡ tài khoản...')">👤 Chỉ gỡ tài khoản</button>
            <button class="ghost" onclick="doAction('/api/clear_play', null, 'Đang xóa DL Play Store...')">Xóa cache CH Play</button>
            <button class="ghost" onclick="doAction('/api/clear_one', null, 'Đang xóa DL Google One...')">Xóa cache Google One</button>
            <button class="ghost" onclick="doAction('/api/open_payments', null, 'Đang mở Hồ sơ thanh toán...')">💳 Mở trang Thanh toán</button>
            <button class="ghost" onclick="doAction('/api/open_accounts', null, 'Đang mở Settings → TK...')">⚙ Mở Cài đặt tài khoản</button>
            <button class="ghost" onclick="doAction('/api/block_play_update', null, 'Đang chặn tự động update CH Play...')">🛡 Chặn Update CH Play</button>
            <button class="ghost" onclick="doAction('/api/install_backup', null, 'Đang cài APK Backup...')">📦 Cài lại Google One/Play</button>
          </div>
        </div>
      </details>
    </div>

    <!-- CỘT PHẢI: NHẬT KÝ CÓ BỘ LỌC THEO MÁY -->
    <aside class="card console-card">
      <div class="card-head" style="margin-bottom:8px;">
        <div class="card-title">💻 Nhật ký trực tiếp</div>
        <div class="row">
          <button class="sm ghost" onclick="copyLogs()">Copy</button>
          <button class="sm ghost" onclick="clearLogs()">Xóa log</button>
        </div>
      </div>
      <div id="logFilters" class="filter-tabs">
        <button class="ftab active" onclick="setLogFilter('')">Tất cả</button>
      </div>
      <div id="logs" class="terminal"></div>
    </aside>
  </main>
</div>

<div id="toast" class="toast"></div>

<script>
let checkedSet = new Set();
let rawLogs = [];
let currentLogFilter = '';
let toastTimer = null;

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}

let lastActionTs = 0;

// Chống bấm nháy liên tục làm chồng chéo quy trình trên giao diện
document.addEventListener('click', (e) => {
  const btn = e.target.closest('button');
  if (!btn) return;
  if (btn.classList.contains('ftab') || btn.closest('.worker-box')) return;
  const txt = (btn.textContent || '').trim();
  if (txt.includes('Dừng') || txt.includes('Chọn') || txt.includes('Bỏ chọn') || txt.includes('Copy') || txt.includes('Xóa log')) return;
  if (btn.classList.contains('cooling')) {
    e.preventDefault();
    e.stopPropagation();
    return;
  }
  btn.classList.add('cooling');
  setTimeout(() => btn.classList.remove('cooling'), 2000);
}, true);

async function api(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify(body || {})
  });
  const data = await r.json();
  if (data && data.debounced) {
    showToast('Thao tác vừa bấm rồi — vui lòng đợi vài giây!');
  }
  return data;
}

function getSelectedSerials() {
  return Array.from(document.querySelectorAll('.dev-chk:checked')).map(el => el.value);
}

function stepWorkers(delta) {
  const wEl = document.getElementById('autoWorkers');
  const cur = parseInt(wEl.value, 10) || 1;
  wEl.value = Math.min(2, Math.max(1, cur + delta));
}

function clearCredsBox() {
  const ta = document.getElementById('creds');
  if (!ta.value.trim()) return;
  ta.value = '';
  updateCredCount();
}

function updateStats() {
  const all = document.querySelectorAll('.dev-chk');
  const online = document.querySelectorAll('.dev-chk[data-started="1"]');
  const sel = getSelectedSerials();
  document.getElementById('statOnline').textContent = online.length;
  document.getElementById('statSelected').textContent = sel.length;
  all.forEach(cb => cb.closest('.dev-item')?.classList.toggle('active', cb.checked));
}

function updateCredCount() {
  const raw = document.getElementById('creds').value || '';
  const cnt = raw.split(/\\r?\\n/).filter(x => x.trim()).length;
  const el = document.getElementById('statCreds');
  if (el) el.textContent = cnt;
  const hint = document.getElementById('credHint');
  const wEl = document.getElementById('autoWorkers');
  if (cnt > 0) {
    const w = Math.min(2, cnt);
    if (wEl) wEl.value = w;
    if (hint) hint.textContent = cnt > 2 ? `Đã nhập ${cnt} nick → chạy 2 máy/lượt (tối đa 2 MuMu)` : `Đã nhập ${cnt} tài khoản → chạy ${w} luồng`;
  } else {
    if (hint) hint.textContent = 'Chưa dán tài khoản';
  }
}

function selectAll(flag) {
  document.querySelectorAll('.dev-chk').forEach(el => {
    el.checked = flag;
    if (flag) checkedSet.add(el.value); else checkedSet.delete(el.value);
  });
  updateStats();
}

async function refreshDevices() {
  try {
    const prev = getSelectedSerials();
    if (prev.length) checkedSet = new Set(prev);
    const d = await api('/api/devices', {});
    const box = document.getElementById('devList');
    box.innerHTML = '';
    const items = d.items || [];
    if (!items.length) {
      box.innerHTML = '<div style="color:var(--muted);font-size:13px;padding:10px 4px;">Chưa có máy giả lập nào. Bạn cứ dán tài khoản bấm <b>Chạy Tự Động</b> (hệ thống tự tạo máy) hoặc bấm <b>＋ Tạo thêm máy A12</b>.</div>';
      updateStats();
      return;
    }
    items.forEach((it, idx) => {
      const isChecked = checkedSet.size ? checkedSet.has(it.serial) : (it.started && idx === 0);
      if (isChecked) checkedSet.add(it.serial);
      const hasAcc = it.accounts && it.accounts.length > 0;
      const accHtml = hasAcc
        ? `<span class="chip acc">✓ ${escHtml(it.accounts.join(', '))}</span>`
        : (it.manual_hold
            ? `<span class="chip pending">⏸ Chờ bạn xác minh: ${escHtml(it.manual_hold)}</span>`
            : (it.pending_email
                ? `<span class="chip pending">⏳ Đang giữ: ${escHtml(it.pending_email)}</span>`
                : `<span class="chip empty">${it.started ? 'Máy trống (Sẵn sàng)' : 'Đang tắt'}</span>`));
      const busyHtml = it.busy_action
        ? `<span class="chip busy">⚡ Đang chạy: ${escHtml(it.busy_action)}</span>`
        : '';
      const disAttr = it.busy_action ? 'disabled' : '';
      const statusDot = it.started
        ? `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#10b981;box-shadow:0 0 8px #10b981;"></span>`
        : `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;"></span>`;
      const tabTitle = it.index !== '' ? `Máy Tab ${it.index}` : (it.name || 'Máy ADB');
      const portSub = it.port ? `:${it.port}` : it.serial;
      const actionsHtml = it.started
        ? `<button class="sm green" ${disAttr} title="Mở bảng thanh toán Google AI Pro" onclick="event.preventDefault();event.stopPropagation();runTrialPort('${it.serial}')">💳 Mở Pop</button>
           <button class="sm amber" ${disAttr} title="Xóa cache CH Play + Google One rồi mở lại Pop" onclick="event.preventDefault();event.stopPropagation();fixPort('${it.serial}')">🛠 Fix lỗi</button>
           <button class="sm ghost" ${disAttr} title="Gỡ tài khoản & xóa sạch dữ liệu máy này" onclick="event.preventDefault();event.stopPropagation();cleanPort('${it.serial}')">🧹 Dọn</button>
           <button class="sm ghost" title="Tắt máy giả lập này" onclick="event.preventDefault();event.stopPropagation();shutdownPort('${it.index}','${it.serial}')">⏹ Tắt</button>`
        : `<button class="sm purple" onclick="event.preventDefault();event.stopPropagation();launchPort('${it.index}','${it.serial}')">▶ Bật máy</button>`;
      const delBtn = `<button class="sm red" title="Xóa hẳn tab giả lập này" onclick="event.preventDefault();event.stopPropagation();deletePort('${it.index}','${it.serial}')">🗑</button>`;

      const row = document.createElement('label');
      row.className = 'dev-item' + (isChecked ? ' active' : '');
      if (!it.started) row.style.opacity = '0.72';
      row.innerHTML = `
        <div class="dev-left">
          <input type="checkbox" class="dev-chk" data-started="${it.started ? '1' : '0'}" value="${it.serial}" ${isChecked ? 'checked' : ''}>
          ${statusDot}
          <span class="dev-title">${escHtml(tabTitle)}</span>
          <span class="dev-sub">${escHtml(portSub)}</span>
          ${accHtml}
          ${busyHtml}
        </div>
        <div class="row" style="gap:6px;">
          ${actionsHtml}
          ${delBtn}
        </div>
      `;
      const cb = row.querySelector('.dev-chk');
      cb.addEventListener('change', () => {
        if (cb.checked) checkedSet.add(cb.value); else checkedSet.delete(cb.value);
        updateStats();
      });
      box.appendChild(row);
    });
    updateStats();
  } catch (e) {}
}

async function launchPort(index, serial) {
  showToast('Đang bật ' + (index !== '' ? ('Máy Tab ' + index) : serial) + '...');
  await api('/api/launch_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 7000);
}

async function shutdownPort(index, serial) {
  showToast('Đang tắt ' + (index !== '' ? ('Máy Tab ' + index) : serial) + '...');
  await api('/api/shutdown_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 2500);
}

async function shutdownSelected() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn ít nhất 1 máy.'); return; }
  showToast('Đang tắt các máy đã chọn...');
  await api('/api/shutdown_mumu', {serials});
  setTimeout(refreshDevices, 2500);
}

async function runTrialPort(serial) {
  showToast('Đang mở Pop thanh toán trên ' + serial + '...');
  await api('/api/run_trials', {serials: [serial], scan: false});
}

async function fixPort(serial) {
  showToast('Đang xóa cache & mở lại Pop trên ' + serial + '...');
  await api('/api/fix_and_retry', {serials: [serial]});
}

async function cleanPort(serial) {
  if (!confirm('Dọn sạch CH Play, Google One và gỡ tài khoản trên máy ' + serial + '?')) return;
  showToast('Đang dọn sạch máy ' + serial + '...');
  await api('/api/clean_all', {serials: [serial]});
  setTimeout(refreshDevices, 4000);
}

async function deletePort(index, serial) {
  if (!confirm('Xóa vĩnh viễn ' + (index !== '' ? ('Máy Tab ' + index + ' (' + serial + ')') : serial) + '?')) return;
  showToast('Đang xóa máy...');
  await api('/api/delete_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 3000);
}

async function createAndroid12() {
  showToast('Đang tạo máy Android 12 mới (ROOT + Google One)...');
  await api('/api/create_a12', {});
  setTimeout(refreshDevices, 10000);
}

async function rotateAndroid12() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn máy cũ cần thay thế.'); return; }
  if (!confirm('Xóa máy cũ (' + serials.join(', ') + ') và tạo máy Android 12 mới sạch?')) return;
  showToast('Đang xóa máy cũ & tạo máy Android 12 mới...');
  await api('/api/rotate_a12', {serials});
  setTimeout(refreshDevices, 12000);
}

async function deleteSelected() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn máy cần xóa.'); return; }
  if (!confirm('Xóa vĩnh viễn các máy: ' + serials.join(', ') + '?')) return;
  showToast('Đang xóa máy giả lập...');
  await api('/api/delete_mumu', {serials});
  setTimeout(refreshDevices, 3000);
}

async function doAction(path, extra, toastMsg) {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn ít nhất 1 máy giả lập ở danh sách.'); return; }
  const creds = document.getElementById('creds').value;
  if (toastMsg) showToast(toastMsg);
  await api(path, Object.assign({serials, creds}, extra || {}));
  setTimeout(refreshDevices, 2500);
}

async function getTotp() {
  const creds = document.getElementById('creds').value;
  const d = await api('/api/totp', {creds});
  if (d.code) {
    document.getElementById('totp').textContent = d.code;
    document.getElementById('totpRem').textContent = d.rem + 's';
    navigator.clipboard?.writeText(d.code).catch(()=>{});
    showToast('Đã copy mã 2FA: ' + d.code);
  } else {
    showToast(d.error || 'Chưa có 2FA secret ở phần thứ 3');
  }
}

let lastFinishedId = 0;

function removeFinishedEmailFromCreds(email) {
  const target = (email || '').trim().toLowerCase();
  if (!target) return;
  const ta = document.getElementById('creds');
  const lines = ta.value.split(/\\r?\\n/);
  const kept = lines.filter(ln => {
    const t = ln.trim();
    if (!t) return false;
    let em = t.split('|')[0].trim().toLowerCase();
    if (em && !em.includes('@')) em += '@gmail.com';
    return em !== target;
  });
  if (kept.length !== lines.filter(x => x.trim()).length) {
    ta.value = kept.join('\\n');
    updateCredCount();
    showToast('Hoàn tất & tự xóa dòng: ' + target);
  }
}

async function runEmulatorAutoFlow(single, runTrials) {
  const creds = document.getElementById('creds').value.trim();
  if (!creds) {
    showToast('Hãy dán ít nhất 1 dòng email|matkhau|2fa vào ô trước.');
    document.getElementById('creds').focus();
    return;
  }
  const serials = getSelectedSerials();
  const workers = single ? 1 : (parseInt(document.getElementById('autoWorkers').value, 10) || 1);
  const modeName = runTrials ? 'Chạy Tự Động' : 'Chỉ Đăng nhập';
  showToast(single
    ? ('Đang ' + modeName + ' cho dòng đầu...')
    : ('Đang ' + modeName + ' (' + workers + ' luồng song song)...'));
  await api('/api/auto_emulator_flow', {creds, serials, single: !!single, workers, run_trials: !!runTrials});
  setTimeout(refreshDevices, 4000);
}

async function stopAutoFlow() {
  await api('/api/stop_auto_flow', {});
  showToast('Đã dừng toàn bộ quy trình đang chạy.');
}

async function createDesktopShortcut() {
  const d = await api('/api/create_shortcut', {});
  if (d && d.ok) {
    showToast('Đã tạo nút "Google AI Pro Manager" ngoài màn hình Desktop!');
  } else {
    showToast((d && d.error) || 'Không tạo được shortcut');
  }
}

async function clearLogs() {
  await api('/api/clear_logs', {});
  rawLogs = [];
  renderLogs([]);
}

function copyLogs() {
  navigator.clipboard?.writeText(rawLogs.join('\\n')).then(() => showToast('Đã copy toàn bộ nhật ký'));
}

function escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function setLogFilter(tag) {
  currentLogFilter = tag;
  renderFilterTabs(rawLogs);
  renderLogs(rawLogs);
}

function renderFilterTabs(lines) {
  const tags = new Set();
  lines.forEach(ln => {
    const m = ln.match(/^\[\d\d:\d\d:\d\d\]\s+\[([^\]]+)\]/);
    if (m && m[1]) tags.add(m[1]);
  });
  const bar = document.getElementById('logFilters');
  const list = [''].concat(Array.from(tags));
  bar.innerHTML = list.map(t => {
    const label = !t ? 'Tất cả' : (t.startsWith('127.0.0.1:') ? ('Cổng ' + t.split(':')[1]) : t);
    const active = t === currentLogFilter ? ' active' : '';
    return `<button class="ftab${active}" onclick="setLogFilter('${escHtml(t)}')">${escHtml(label)}</button>`;
  }).join('');
}

function renderLogs(lines) {
  const el = document.getElementById('logs');
  const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 32;
  const filtered = currentLogFilter
    ? lines.filter(ln => ln.includes('[' + currentLogFilter + ']'))
    : lines;
  el.innerHTML = filtered.map(ln => {
    let cls = 'log-line';
    if (ln.includes('收银台已拉起')) cls += ' log-banner';
    else if (ln.includes('[OK]') || ln.includes('✅')) cls += ' log-ok';
    else if (ln.includes('[X]') || ln.includes('❌') || ln.includes('ERROR')) cls += ' log-err';
    else if (ln.includes('[!]') || ln.includes('⚠')) cls += ' log-warn';
    else if (ln.includes('[*]')) cls += ' log-info';
    const m = ln.match(/^(\[\d\d:\d\d:\d\d\])\s*(.*)$/);
    if (m) return `<div class="${cls}"><span class="log-ts">${escHtml(m[1])}</span>${escHtml(m[2])}</div>`;
    return `<div class="${cls}">${escHtml(ln)}</div>`;
  }).join('');
  if (atBottom) el.scrollTop = el.scrollHeight;
}

async function pollLogs() {
  try {
    const r = await fetch('/api/logs');
    const d = await r.json();
    const lines = d.logs || [];
    if (lines.length !== rawLogs.length || lines[lines.length-1] !== rawLogs[rawLogs.length-1]) {
      rawLogs = lines;
      renderFilterTabs(lines);
      renderLogs(lines);
    }
    (d.finished_emails || []).forEach(ev => {
      if (ev.id > lastFinishedId) {
        lastFinishedId = ev.id;
        removeFinishedEmailFromCreds(ev.email);
        refreshDevices();
      }
    });
  } catch(e) {}
}

refreshDevices();
setInterval(pollLogs, 1000);
setInterval(refreshDevices, 6000);
</script>
</body>
</html>
"""


def create_desktop_shortcut():
    """Tạo nút mở nhanh ngoài màn hình chính (Desktop) trỏ về file launcher của repo hiện tại."""
    root_bat = os.path.abspath(os.path.join(HERE, "..", "Chay_Giao_Dien_Web.bat"))
    local_bat = os.path.join(HERE, "Mo_Web_UI.bat")
    target_bat = root_bat if os.path.exists(root_bat) else local_bat
    work_dir = os.path.dirname(target_bat)
    icon_src = MUMU_MGR if os.path.exists(MUMU_MGR) else r"C:\Windows\System32\shell32.dll,13"
    ps_script = (
        "$desk = [Environment]::GetFolderPath('Desktop'); "
        "$lnkPath = Join-Path $desk 'Google AI Pro Manager.lnk'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut($lnkPath); "
        f"$s.TargetPath = '{target_bat.replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{work_dir.replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{icon_src.replace(chr(39), chr(39)*2)}'; "
        "$s.Description = 'Mở giao diện quản lý Google AI Pro Trial'; "
        "$s.Save(); Write-Output $lnkPath"
    )
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
    )
    if r.returncode == 0:
        path_out = r.stdout.strip()
        add_log(f"[OK] Đã ghim nút mở nhanh ra Desktop: {path_out}")
        return True, path_out
    return False, (r.stderr.strip() or r.stdout.strip() or "Lỗi tạo shortcut")


def parse_cred_lines(raw: str):
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    out = []
    for ln in lines:
        parts = [x.strip() for x in ln.split("|")]
        out.append((
            parts[0] if len(parts) >= 1 else "",
            parts[1] if len(parts) >= 2 else "",
            parts[2] if len(parts) >= 3 else "",
        ))
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/":
            data = HTML_PAGE.encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
        elif p == "/api/logs":
            with LOGS_LOCK:
                self._send_json({"logs": LOGS[-300:], "finished_emails": FINISHED_BROWSER_EVENTS[-50:]})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        serials = body.get("serials") or []
        if not serials and body.get("serial"):
            serials = [body["serial"]]
        creds = parse_cred_lines(body.get("creds") or body.get("cred") or "")

        if p == "/api/devices":
            items = list_devices_and_accounts()
            self._send_json({"items": items})
            return

        if p == "/api/totp":
            secret = creds[0][2] if creds else ""
            if not secret:
                self._send_json({"error": "Thiếu 2FA secret ở phần thứ 3 (email|pass|2fa)"})
                return
            try:
                code, rem = generate_totp(secret)
                self._send_json({"code": code, "rem": rem})
            except Exception as e:
                self._send_json({"error": str(e)})
            return

        if p == "/api/clear_logs":
            with LOGS_LOCK:
                LOGS.clear()
            self._send_json({"ok": True})
            return

        if p == "/api/auto_emulator_flow":
            if not creds:
                add_log("[!] Chưa nhập tài khoản (email|matkhau|2fa).")
                self._send_json({"ok": False, "error": "Chưa nhập tài khoản"})
                return
            single = bool(body.get("single"))
            workers = 1 if single else int(body.get("workers") or 2)
            run_trials = bool(body.get("run_trials", False))
            target_creds = creds[:1] if single else creds
            target_serials = [s for s in serials if s]
            threading.Thread(
                target=run_emulator_auto_queue,
                args=(target_creds, target_serials, workers, run_trials),
                daemon=True,
            ).start()
            self._send_json({"ok": True})
            return

        if p == "/api/stop_auto_flow":
            AUTO_FLOW_STOP.set()
            killed = 0
            with RUNNING_PROCS_LOCK:
                for proc in list(RUNNING_PROCS):
                    try:
                        proc.terminate()
                        killed += 1
                    except Exception:
                        pass
            add_log(f"[!] Đã nhận lệnh dừng toàn bộ quy trình (dừng hàng đợi & {killed} tiến trình Trial đang chạy).", "Queue")
            self._send_json({"ok": True, "killed": killed})
            return

        def run_parallel(fn_per_device):
            def _runner():
                with ThreadPoolExecutor(max_workers=max(1, len(serials))) as ex:
                    list(ex.map(fn_per_device, enumerate(serials)))
            threading.Thread(target=_runner, daemon=True).start()

        if p not in ("/api/devices", "/api/totp", "/api/clear_logs", "/api/stop_auto_flow"):
            now_ts = time.time()
            debounce_key = (p, tuple(sorted(serials)))
            with BUSY_LOCK:
                prev_ts = LAST_API_CALL.get(debounce_key, 0.0)
                if now_ts - prev_ts < 2.0:
                    self._send_json({"ok": False, "debounced": True})
                    return
                LAST_API_CALL[debounce_key] = now_ts

        indices = body.get("indices") or []
        if p == "/api/create_a12":
            threading.Thread(target=create_android12_env, daemon=True).start()
        elif p == "/api/launch_mumu":
            threading.Thread(target=launch_mumu_tabs, args=(serials, indices), daemon=True).start()
        elif p == "/api/shutdown_mumu":
            threading.Thread(target=shutdown_mumu_tabs, args=(serials, indices), daemon=True).start()
        elif p == "/api/rotate_a12":
            threading.Thread(target=rotate_android12_env, args=(serials,), daemon=True).start()
        elif p == "/api/delete_mumu":
            def _del_mumu():
                delete_mumu_instances(serials, indices)
                with BUSY_LOCK:
                    for s in serials:
                        PENDING_SERIAL_EMAIL.pop(s, None)
                        MANUAL_HOLD_SERIALS.pop(s, None)
                        DEVICE_BUSY_ACTION.pop(s, None)
            threading.Thread(target=_del_mumu, daemon=True).start()
        elif p == "/api/login":
            if not creds:
                add_log("[!] Chưa nhập tài khoản (email|matkhau|2fa).")
            else:
                AUTO_FLOW_STOP.clear()
                def _login_i(pair):
                    idx, s = pair
                    email, pw, secret = creds[idx] if idx < len(creds) else creds[0]
                    if email and pw and _try_acquire_device(s, "Đăng nhập"):
                        try:
                            do_login(s, email, pw, secret)
                        finally:
                            _release_device(s)
                run_parallel(_login_i)
        elif p == "/api/fill_totp":
            def _totp_i(pair):
                idx, s = pair
                secret = (creds[idx][2] if idx < len(creds) else (creds[0][2] if creds else ""))
                fill_totp(s, secret)
            run_parallel(_totp_i)
        elif p == "/api/clear_play":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "force-stop", "com.android.vending", serial=pair[1]), add_log("Xóa cache CH Play: " + run_adb("shell", "pm", "clear", "com.android.vending", serial=pair[1]).stdout.strip(), pair[1])))
        elif p == "/api/clear_one":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=pair[1]), add_log("Xóa cache Google One: " + run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=pair[1]).stdout.strip(), pair[1])))
        elif p == "/api/remove_account":
            def _rm_i(pair):
                _, s = pair
                if not _try_acquire_device(s, "Gỡ TK"):
                    return
                try:
                    ensure_connected(s)
                    remove_accounts_flow(s)
                    with BUSY_LOCK:
                        PENDING_SERIAL_EMAIL.pop(s, None)
                        MANUAL_HOLD_SERIALS.pop(s, None)
                    add_log("[OK] Đã gỡ tài khoản.", s)
                finally:
                    _release_device(s)
            run_parallel(_rm_i)
        elif p == "/api/clean_all":
            def _clean_i(pair):
                _, s = pair
                if not _try_acquire_device(s, "Dọn máy"):
                    return
                try:
                    ensure_connected(s)
                    run_adb("shell", "am", "force-stop", "com.android.vending", serial=s)
                    r1 = run_adb("shell", "pm", "clear", "com.android.vending", serial=s).stdout.strip()
                    run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=s)
                    r2 = run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=s).stdout.strip()
                    remove_accounts_flow(s)
                    with BUSY_LOCK:
                        PENDING_SERIAL_EMAIL.pop(s, None)
                        MANUAL_HOLD_SERIALS.pop(s, None)
                    add_log(f"[OK] Đã dọn sạch máy (Play: {r1}, One: {r2}).", s)
                finally:
                    _release_device(s)
            run_parallel(_clean_i)
        elif p == "/api/open_accounts":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "start", "-a", "android.settings.SYNC_SETTINGS", "--activity-clear-top", serial=pair[1]), add_log("Đã mở Settings → Tài khoản.", pair[1])))
        elif p == "/api/open_payments":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", "https://payments.google.com/payments/home#settings", serial=pair[1]), add_log("Đã mở Hồ sơ thanh toán.", pair[1])))
        elif p == "/api/block_play_update":
            run_parallel(lambda pair: block_google_auto_updates(pair[1], force=True))
        elif p == "/api/install_backup":
            def _inst_i(pair):
                _, s = pair
                ensure_connected(s)
                install_google_one(s)
                ps_dir = os.path.join(HERE, "backup_apk", "play_store")
                ps = [os.path.join(ps_dir, f) for f in ("base.apk", "split_config.en.apk", "split_config.x86_64.apk", "split_phonesky_data_loader.apk", "split_phonesky_data_loader.config.x86_64.apk") if os.path.exists(os.path.join(ps_dir, f))]
                if ps:
                    add_log("Cài Play Store...", s)
                    r = run_adb("install-multiple", "-r", "-d", *ps, serial=s, timeout=120)
                    add_log(r.stdout.strip() or r.stderr.strip(), s)
                block_google_auto_updates(s, force=True)
            run_parallel(_inst_i)
        elif p == "/api/run_trials":
            threading.Thread(target=run_pro_trials_parallel, args=(serials, bool(body.get("scan"))), daemon=True).start()
        elif p == "/api/fix_and_retry":
            threading.Thread(target=fix_and_retry_parallel, args=(serials,), daemon=True).start()
        elif p == "/api/create_shortcut":
            ok, info = create_desktop_shortcut()
            self._send_json({"ok": ok, "path": info if ok else "", "error": "" if ok else info})
            return

        self._send_json({"ok": True})


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.8)
        return s.connect_ex((host, port)) == 0


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    open_browser = "--open-browser" in sys.argv
    if _is_port_open("127.0.0.1", PORT):
        print(f"[OK] Web UI đang chạy sẵn tại {url} — đang mở trình duyệt...")
        webbrowser.open(url)
        sys.exit(0)

    add_log(f"[OK] Web UI sẵn sàng tại {url} (MuMu: {os.path.dirname(MUMU_MGR)})")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    print(f"============================================================")
    print(f"  Google AI Pro Trial Manager đang chạy tại: {url}")
    print(f"  Giữ cửa sổ này (hoặc thu nhỏ) trong lúc sử dụng công cụ.")
    print(f"============================================================")
    srv.serve_forever()
