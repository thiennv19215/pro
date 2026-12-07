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
import random
import re
import select
import shutil
import socket
import socketserver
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
from urllib.parse import parse_qs, urlparse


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
SHARED_VISA_CARD = ""
STANDARD_6_SKUS = (
    "g1.2tb.ai.2months_eft,g1.2tb.ai.3months_eft,g1.play.2tb.ai,"
    "g1.2tb.ai.4months_eft,g1.2tb.ai.6months_eft,g1.2tb.ai.12months_eft"
)

LOGS = []
DEVICE_LOGS = {}           # serial -> list[str] (nhật ký riêng từng máy)
DEVICE_STATUS = {}         # serial -> trạng thái ngắn hiển thị trên thanh máy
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
DEVICE_PROXY = {}          # serial -> {"raw": ..., "display": ..., "local_port": 18081}
PROXY_RELAYS = {}          # local_port -> {"host": ..., "port": ..., "user": ..., "pw": ...}
PROXY_SERVERS = {}         # local_port -> ThreadingTCPServer
MONITOR_STOP = {}          # serial -> threading.Event() dừng theo dõi 120s
SCREENCAP_LOCKS = {}       # serial -> threading.Lock()
LAST_API_CALL = {}         # key -> timestamp (debounce chống nháy đúp chuột)
AUTO_FLOW_STOP = threading.Event()
RUNNING_PROCS = set()
RUNNING_PROCS_LOCK = threading.Lock()
FINISHED_BROWSER_EVENTS = []
FINISHED_BROWSER_SEQ = 0


def set_device_status(serial: str, status: str):
    if not serial:
        return
    with LOGS_LOCK:
        DEVICE_STATUS[serial] = status


def add_log(msg: str, prefix: str = ""):
    ts = time.strftime("%H:%M:%S")
    tag = f"[{prefix}] " if prefix else ""
    dev_key = ""
    if prefix:
        if prefix.startswith("127.0.0.1:") or prefix.startswith("emulator-"):
            dev_key = prefix
        else:
            m_tab = re.fullmatch(r"Tab\s+(\d+)", prefix.strip(), re.I)
            if m_tab:
                dev_key = f"127.0.0.1:{16384 + int(m_tab.group(1)) * 32}"
    with LOGS_LOCK:
        for line in str(msg).splitlines():
            clean_line = line.rstrip()
            if not clean_line:
                continue
            body = f"{tag}{clean_line}"
            if LOGS and LOGS[-1].split("] ", 1)[-1] == body:
                continue
            LOGS.append(f"[{ts}] {body}")
            if dev_key:
                dlist = DEVICE_LOGS.setdefault(dev_key, [])
                if not dlist or dlist[-1].split("] ", 1)[-1] != clean_line:
                    dlist.append(f"[{ts}] {clean_line}")
                    if len(dlist) > 300:
                        del dlist[:-300]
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
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1 + x2) // 2, (y1 + y2) // 2


def tap_any_text(serial: str, candidates, exact: bool = False, nodes=None) -> bool:
    node_list = nodes if nodes is not None else dump_ui_nodes(serial)
    low_cands = [c.lower() for c in candidates]
    for n in node_list:
        for attr in ("text", "content-desc"):
            t = (n.attrib.get(attr) or "").strip()
            if not t:
                continue
            tl = t.lower()
            matched = (tl in low_cands) if exact else any(c in tl for c in low_cands)
            if matched:
                pt = center_of(n.attrib.get("bounds", ""))
                if pt:
                    run_adb("shell", "input", "tap", str(pt[0]), str(pt[1]), serial=serial)
                    return True
    return False


def _scroll_auth_down(serial: str):
    """Cuộn nhẹ trang WebView đăng nhập lên để lộ các nút bên dưới (Try another way / Authenticator / Next)."""
    sz = run_adb("shell", "wm", "size", serial=serial, timeout=5).stdout or ""
    m = re.search(r"(\d+)x(\d+)", sz)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (900, 1600)
    cx = w // 2
    y_from = int(h * 0.74)
    y_to = int(h * 0.28)
    run_adb("shell", "input", "swipe", str(cx), str(y_from), str(cx), str(y_to), "260", serial=serial, timeout=6)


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
    for idx_pos, serial in enumerate(raw_devs):
        seen_serials.add(serial)
        info = mumu_map.get(serial, {})
        p_info = DEVICE_PROXY.get(serial, {})
        items.append({
            "serial": serial,
            "port": serial.split(":")[-1] if ":" in serial else serial,
            "accounts": online_map.get(serial, []),
            "pending_email": PENDING_SERIAL_EMAIL.get(serial, ""),
            "manual_hold": MANUAL_HOLD_SERIALS.get(serial, ""),
            "busy_action": DEVICE_BUSY_ACTION.get(serial, ""),
            "status_text": DEVICE_STATUS.get(serial, ""),
            "frida_port": _frida_port_for_serial(serial, idx_pos),
            "proxy": p_info.get("display", ""),
            "index": info.get("index", ""),
            "name": info.get("name", ""),
            "android": info.get("android", ""),
            "started": True,
        })

    # 2) Các tab MuMu đang tắt (vẫn hiển thị để mở/xóa trực quan)
    for t in tabs:
        if t["serial"] not in seen_serials:
            ser = t["serial"]
            items.append({
                "serial": ser,
                "port": t.get("port", ""),
                "accounts": [],
                "status_text": "Đang tắt",
                "frida_port": _frida_port_for_serial(ser, 0),
                "proxy": DEVICE_PROXY.get(ser, {}).get("display", ""),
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
        "pm enable com.android.providers.downloads",
        "cmd appops set com.android.vending REQUEST_INSTALL_PACKAGES ignore",
        "cmd appops set com.google.android.gms REQUEST_INSTALL_PACKAGES ignore",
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
    add_log("[*] Đang cài Google One từ backup_apk...", serial)
    r = run_adb("install-multiple", "-r", *g1, serial=serial, timeout=120)
    raw_out = (r.stdout or "").strip() or (r.stderr or "").strip()
    if raw_out.lower() == "success":
        add_log("[OK] Đã cài đặt Google One thành công.", serial)
    elif raw_out:
        add_log(raw_out, serial)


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


def prune_surplus_mumu_tabs(max_tabs: int = 0):
    """Nếu đang có nhiều hơn max_tabs máy MuMu, tự động xóa bớt các máy cũ đang rảnh."""
    limit = int(max_tabs or MAX_MUMU_TABS)
    with MUMU_CREATE_LOCK:
        tabs = get_mumu_all_tabs()
        if len(tabs) <= limit:
            return
        need_del = len(tabs) - limit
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
                reason=f"[*] Dư quá {limit} MuMu — tự động xóa máy cũ Tab {old_t['index']} ({old_t.get('serial', '')})...",
            )


def create_android12_env(reserve_email: str = "", expand: bool = False):
    global MAX_MUMU_TABS
    if not os.path.exists(MUMU_MGR):
        add_log("[X] Không tìm thấy MuMuManager.exe")
        return None
    expected_serial = None
    temp_boot_lock = not bool(reserve_email)
    with MUMU_CREATE_LOCK:
        tabs = get_mumu_all_tabs()
        if expand and len(tabs) >= MAX_MUMU_TABS and MAX_MUMU_TABS < 6:
            MAX_MUMU_TABS = min(6, len(tabs) + 1)
            add_log(f"[*] Đã mở rộng giới hạn lên tối đa {MAX_MUMU_TABS} máy MuMu.", "Queue")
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

        tag_new = expected_serial or f"Tab {new_idx}"
        set_device_status(expected_serial, f"Đang khởi động Tab {new_idx}...")
        add_log(f"[*] Đã tạo Tab {new_idx} (Android 12) — bật ROOT & cấu hình chuẩn...", tag_new)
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
        add_log(f"[*] Đang khởi động Tab {new_idx}...", tag_new)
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


def rotate_android12_env(serials=None, indices=None):
    if serials or indices:
        delete_mumu_instances(serials, indices)
        time.sleep(1.2)
    create_android12_env()


def delete_all_mumu_instances():
    tabs = get_mumu_all_tabs()
    if not tabs:
        add_log("[!] Hiện không có máy MuMu nào để xóa.", "Queue")
        return
    add_log(f"[*] Đang tắt và xóa toàn bộ {len(tabs)} máy MuMu...", "Queue")
    for t in tabs:
        _shutdown_and_delete_tab(t["index"], t.get("serial", ""))
    add_log("[OK] Đã xóa sạch toàn bộ máy ảo MuMu!", "Queue")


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


def fill_totp(serial: str, secret: str, nodes=None) -> bool:
    ensure_connected(serial)
    code, rem = generate_totp(secret)
    if not code:
        add_log("[!] Thiếu 2FA secret (cột thứ 3 trong email|pass|2fa).", serial)
        return False
    if rem <= 2:
        time.sleep(rem + 0.6)
        code, rem = generate_totp(secret)
    add_log(f"[*] Đang điền mã 2FA ({code}, còn {rem}s)...", serial)

    node_list = nodes if nodes is not None else dump_ui_nodes(serial)
    edit_pt = None
    for n in node_list:
        cls = n.attrib.get("class", "")
        rid = (n.attrib.get("resource-id") or "").lower()
        if "totppin" in rid or "totp" in rid and "EditText" in cls:
            pt = center_of(n.attrib.get("bounds", ""))
            if pt:
                edit_pt = pt
                break
        if "EditText" in cls and not edit_pt:
            edit_pt = center_of(n.attrib.get("bounds", ""))

    if not edit_pt:
        _scroll_auth_down(serial)
        time.sleep(1.0)
        node_list = dump_ui_nodes(serial)
        for n in node_list:
            if "EditText" in (n.attrib.get("class") or ""):
                edit_pt = center_of(n.attrib.get("bounds", ""))
                if edit_pt:
                    break

    if not edit_pt:
        add_log("[!] Không tìm thấy ô nhập mã 2FA trên màn hình.", serial)
        return False

    run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
    time.sleep(0.5)
    run_adb("shell", "input", "keyevent", "123", serial=serial)
    for _ in range(8):
        run_adb("shell", "input", "keyevent", "67", serial=serial)
    run_adb("shell", "input", "text", code, serial=serial)
    time.sleep(0.6)

    fresh_nodes = dump_ui_nodes(serial)
    next_pt = _find_next_button(fresh_nodes) or _find_next_button(node_list)
    if next_pt:
        run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
    else:
        run_adb("shell", "input", "keyevent", "66", serial=serial)
    add_log(f"[OK] Đã điền mã 2FA ({code}) và bấm Tiếp theo.", serial)
    return True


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
        desc = (n.attrib.get("content-desc") or "").strip().lower()
        rid = (n.attrib.get("resource-id") or "").lower()
        if (
            txt in ("next", "tiếp theo", "tiếp", "verify", "xác minh")
            or desc in ("next", "tiếp theo", "verify", "xác minh")
            or rid.endswith("next")
        ):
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


def _detect_login_screen(
    nodes,
    email: str,
    has_secret: bool = False,
    totp_chosen: bool = False,
    try_another_left: bool = False,
):
    """Nhận diện chính xác màn hình đăng nhập & luồng 2FA Authenticator (kể cả khi bị chặn bởi Passkey/Prompt trước)."""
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
    is_totp_field = False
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
        if rid == "identifierid" or rid.endswith(":id/identifierid"):
            edit_pt = center_of(n.attrib.get("bounds", ""))
            is_id_field = True
            break
        if "totppin" in rid or ("totp" in rid and "EditText" in cls):
            pt = center_of(n.attrib.get("bounds", ""))
            if pt:
                edit_pt = pt
                is_totp_field = True
                break
        if "EditText" in cls and not edit_pt:
            edit_pt = center_of(n.attrib.get("bounds", ""))

    next_pt = _find_next_button(nodes)

    # 1. Ưu tiên nhận diện màn nhập MẬT KHẨU trước tiên
    pw_kws = ("show password", "hiện mật khẩu", "enter your password", "nhập mật khẩu", "forgot password", "quên mật khẩu")
    if edit_pt and (is_pw_field or any(k in low for k in pw_kws)):
        return "PASSWORD_INPUT", joined, edit_pt, next_pt

    # 2. Nhận diện màn nhập EMAIL ban đầu
    if is_id_field or (
        edit_pt and any(k in low for k in ("email or phone", "email hoặc số điện thoại", "forgot email", "bạn quên địa chỉ email"))
    ):
        return "EMAIL_INPUT", joined, edit_pt, next_pt

    # 3. Màn hình gợi ý tạo Passkey sau khi đăng nhập ("Sign in with ease" / "Simplify your sign-in" / "Để sau" / "Not now")
    passkey_upsell_kws = (
        "sign in with ease", "simplify your sign-in", "sign in faster", "create a passkey",
        "đăng nhập dễ dàng", "đơn giản hóa việc đăng nhập", "tạo khóa truy cập",
    )
    skip_kws = ("not now", "để sau", "lúc khác", "skip", "bỏ qua")
    if not edit_pt and (any(k in low for k in passkey_upsell_kws) or ("passkey" in low and any(k in low for k in skip_kws))):
        return "PASSKEY_UPSELL", joined, None, None

    # 4. Nhận diện ô nhập mã 6 số Google Authenticator (TOTP_INPUT)
    non_totp_code_kws = (
        "g.co/sc", "security code", "mã bảo mật", "8-digit", "8 chữ số", "backup code", "mã dự phòng",
        "g-", "sent to", "just sent", "đã gửi", "text message", "tin nhắn",
        "recovery email", "email khôi phục", "confirm your recovery", "xác nhận email khôi phục",
        "enter a phone number", "nhập số điện thoại", "recovery phone", "số điện thoại khôi phục",
    )
    totp_code_kws = ("6-digit code", "mã gồm 6 chữ số", "enter code", "nhập mã", "enter the code")
    if (is_totp_field or ("authenticator" in low and edit_pt)) and not any(k in low for k in ("g.co/sc", "enter security code", "nhập mã bảo mật")):
        return "TOTP_INPUT", joined, edit_pt, next_pt
    if edit_pt and (totp_chosen or (has_secret and any(k in low for k in totp_code_kws))) and not any(k in low for k in non_totp_code_kws):
        return "TOTP_INPUT", joined, edit_pt, next_pt

    # 5. Nhận diện danh sách chọn phương thức 2FA (TOTP_CHOOSE)
    choose_method_kws = (
        "choose how you want to sign in", "chọn cách bạn muốn đăng nhập",
        "how do you want to sign in", "chọn cách đăng nhập",
    )
    if ("authenticator" in low and not edit_pt) or (has_secret and not edit_pt and any(k in low for k in choose_method_kws)):
        return "TOTP_CHOOSE", joined, None, None

    # 6. Nếu tài khoản CÓ 2FA secret nhưng Google đẩy vào g.co/sc ("Enter security code"), Passkey, Prompt điện thoại,
    #    Backup code... (kể cả màn đó CÓ ô EditText!) => Tự bấm "Try another way" / "Thử cách khác" để sang Authenticator!
    try_another_kws = (
        "try another way", "thử cách khác", "more ways to sign in",
        "các cách đăng nhập khác", "use another way", "dùng cách khác",
    )
    challenge_2fa_kws = (
        "g.co/sc", "enter security code", "nhập mã bảo mật", "get a code to sign in", "nhận mã để đăng nhập",
        "2-step verification", "xác minh 2 bước", "passkey", "khóa truy cập",
        "check your", "tap yes", "kiểm tra điện thoại", "use your phone or tablet",
    )
    if has_secret and try_another_left:
        if any(k in low for k in try_another_kws) or (not edit_pt and any(k in low for k in challenge_2fa_kws)):
            return "TRY_ANOTHER_WAY", joined, None, None

    if any(k in texts for k in ("I agree", "Tôi đồng ý", "MORE", "ACCEPT")) or any(
        t.strip().lower() in ("i agree", "tôi đồng ý") for t in texts
    ):
        return "CONSENT", joined, None, None

    # 7. Các màn hình xác thực / khôi phục / vướng bảo mật không có 2FA TOTP => chờ người dùng tự xử lý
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

    has_secret = bool(secret and re.sub(r"\s+", "", secret))
    auth_fg = _is_google_auth_in_foreground(serial)
    cur_nodes = [] if auth_fg else dump_ui_nodes(serial)
    cur_screen, _, _, _ = (
        _detect_login_screen(cur_nodes, email, has_secret=has_secret, try_another_left=True)
        if cur_nodes else ("", "", None, None)
    )
    in_gms_auth = auth_fg or any("com.google.android.gms" in (n.attrib.get("package") or "") for n in cur_nodes)
    active_screens = (
        "EMAIL_INPUT", "PASSWORD_INPUT", "TRY_ANOTHER_WAY", "TOTP_CHOOSE", "TOTP_INPUT",
        "PASSKEY_UPSELL", "CONSENT", "MANUAL_VERIFY", "RECAPTCHA", "PROMPT_WAIT", "CHECKING_INFO", "WRONG_PASSWORD",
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
    try_another_attempts = 0
    totp_choose_attempts = 0
    totp_choose_done = False
    totp_attempts = 0
    last_totp_code = ""
    unknown_after_submit = 0

    step = 0
    while step < 120:
        if AUTO_FLOW_STOP.is_set():
            with BUSY_LOCK:
                MANUAL_HOLD_SERIALS[serial] = clean
            add_log("[!] Đã dừng — giữ nguyên màn hình hiện tại.", serial)
            return False

        if has_google_account(serial, email):
            time.sleep(1.2)
            tap_any_text(serial, ("ACCEPT", "MORE", "Chấp nhận", "Xem thêm"), exact=True)
            time.sleep(0.8)
            tap_any_text(serial, ("ACCEPT", "Chấp nhận"), exact=True)
            with BUSY_LOCK:
                MANUAL_HOLD_SERIALS.pop(serial, None)
            add_log(f"[OK] Đăng nhập thành công: {email}", serial)
            return True

        nodes = dump_ui_nodes(serial)
        screen, joined, edit_pt, next_pt = _detect_login_screen(
            nodes,
            email,
            has_secret=has_secret,
            totp_chosen=totp_choose_done,
            try_another_left=(try_another_attempts < 3 and not totp_choose_done and totp_attempts == 0),
        )
        if screen != last_screen and screen not in ("UNKNOWN", "CHECKING_INFO"):
            screen_vi = {
                "SIGN_IN_BTN": "Nút Đăng nhập",
                "EMAIL_INPUT": "Nhập Email",
                "PASSWORD_INPUT": "Nhập Mật khẩu",
                "TRY_ANOTHER_WAY": "Chuyển sang phương thức 2FA Authenticator",
                "TOTP_CHOOSE": "Chọn Google Authenticator",
                "TOTP_INPUT": "Nhập mã 2FA Authenticator",
                "PASSKEY_UPSELL": "Bỏ qua gợi ý tạo Passkey",
                "CONSENT": "Đồng ý điều khoản",
                "MANUAL_VERIFY": "Cần xác minh thủ công",
                "RECAPTCHA": "Cần vượt Captcha",
                "PROMPT_WAIT": "Chờ xác nhận điện thoại",
                "WRONG_PASSWORD": "Sai mật khẩu",
            }.get(screen, screen)
            add_log(f"[*] Bước: {screen_vi}", serial)
            last_screen = screen

        # Sai mật khẩu => báo lỗi rõ và thoát ngay để không kẹt hàng đợi
        if screen == "WRONG_PASSWORD":
            add_log("[X] Sai mật khẩu — dừng tài khoản này (giữ nguyên màn hình để bạn sửa nếu cần).", serial)
            return False

        # Gợi ý tạo Passkey ("Sign in with ease" / "Để sau" / "Not now") => tự bấm bỏ qua
        if screen == "PASSKEY_UPSELL":
            step += 1
            skip_btns = ("Not now", "Để sau", "Lúc khác", "Skip", "Bỏ qua", "Cancel", "Hủy")
            if not tap_any_text(serial, skip_btns, nodes=nodes):
                _scroll_auth_down(serial)
                time.sleep(1.0)
                tap_any_text(serial, skip_btns)
            time.sleep(2.2)
            continue

        # Có 2FA secret nhưng Google mở Passkey / Prompt trước => tự bấm "Try another way" / "Thử cách khác"
        if screen == "TRY_ANOTHER_WAY":
            step += 1
            try_another_attempts += 1
            another_btns = (
                "Try another way", "Thử cách khác", "More ways to sign in",
                "Các cách đăng nhập khác", "Use another way", "Dùng cách khác",
            )
            clicked = tap_any_text(serial, another_btns, nodes=nodes)
            if not clicked:
                _scroll_auth_down(serial)
                time.sleep(1.0)
                clicked = tap_any_text(serial, another_btns)
            if clicked:
                add_log("[*] Đã bấm 'Thử cách khác' để mở Google Authenticator...", serial)
            time.sleep(2.4)
            continue

        # Vướng xác minh / captcha / prompt (không có TOTP) => hạn chế uiautomator dump để không văng WebView
        if screen in ("MANUAL_VERIFY", "RECAPTCHA", "PROMPT_WAIT"):
            if wait_msg_screen != screen:
                add_log(f"[!] Đang ở bước {screen_vi} — giữ yên màn hình chờ bạn xác nhận...", serial)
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
                add_log(f"[*] Đã nhập email: {email}", serial)
                time.sleep(3.0)
            else:
                time.sleep(2.5)
                nodes2 = dump_ui_nodes(serial)
                scr2, _, _, _ = _detect_login_screen(nodes2, email, has_secret=has_secret)
                if scr2 == "EMAIL_INPUT":
                    add_log("[!] Chưa qua được bước Email (kiểm tra lại tài khoản/captcha) — đang chờ...", serial)
                    email_done = False
                    time.sleep(2.5)
            continue

        if screen == "PASSWORD_INPUT" and edit_pt:
            if not pw_done:
                step += 1
                run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.9)
                _adb_type_text(serial, password)
                time.sleep(0.6)
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                else:
                    run_adb("shell", "input", "keyevent", "66", serial=serial)
                pw_done = True
                add_log("[*] Đã nhập mật khẩu → chờ xác thực...", serial)
                time.sleep(3.5)
            else:
                time.sleep(2.5)
                nodes2 = dump_ui_nodes(serial)
                scr2, _, _, _ = _detect_login_screen(nodes2, email, has_secret=has_secret)
                if scr2 == "WRONG_PASSWORD":
                    add_log("[X] Sai mật khẩu — dừng tài khoản này.", serial)
                    return False
                if scr2 == "PASSWORD_INPUT":
                    add_log("[!] Chưa qua được bước Mật khẩu — đang chờ kiểm tra...", serial)
                    time.sleep(2.5)
            continue

        if screen == "TOTP_CHOOSE":
            if has_secret and totp_choose_attempts < 3:
                step += 1
                totp_choose_attempts += 1
                clicked = tap_any_text(serial, ("google authenticator", "authenticator"), nodes=nodes)
                if not clicked:
                    _scroll_auth_down(serial)
                    time.sleep(1.1)
                    clicked = tap_any_text(serial, ("google authenticator", "authenticator"))
                if clicked:
                    totp_choose_done = True
                    add_log("[*] Đã chọn phương thức Google Authenticator...", serial)
                    time.sleep(2.5)
                else:
                    time.sleep(2.0)
            else:
                if wait_msg_screen != "TOTP_CHOOSE":
                    add_log("[!] Cần chọn phương thức 2FA thủ công — giữ yên chờ bạn chọn trên giả lập...", serial)
                    wait_msg_screen = "TOTP_CHOOSE"
                time.sleep(6.0)
            continue

        if screen == "TOTP_INPUT":
            cur_code, _ = generate_totp(secret) if has_secret else ("", 0)
            if has_secret and totp_attempts < 2 and cur_code != last_totp_code:
                step += 1
                if fill_totp(serial, secret, nodes=nodes):
                    totp_attempts += 1
                    last_totp_code, _ = generate_totp(secret)
                time.sleep(3.2)
            elif has_secret and totp_attempts == 1:
                # Chờ nhịp mã 30s mới nếu lần đầu chưa sang trang (ví dụ bàn phím che hoặc đổi mã đúng giây cuối)
                time.sleep(3.0)
            else:
                if wait_msg_screen != "TOTP_INPUT":
                    add_log("[!] Đang chờ nhập/xác nhận mã 2FA trên giả lập...", serial)
                    wait_msg_screen = "TOTP_INPUT"
                time.sleep(6.0)
            continue

        if screen == "CONSENT":
            step += 1
            if not tap_any_text(serial, ("I agree", "Tôi đồng ý", "MORE", "ACCEPT"), exact=True, nodes=nodes):
                _scroll_auth_down(serial)
                time.sleep(1.0)
                tap_any_text(serial, ("I agree", "Tôi đồng ý", "MORE", "ACCEPT"), exact=True)
            time.sleep(2.5)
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
    """Chuyển đổi và lọc gọn output của pro_trials.py sang tiếng Việt có bước [1/3]..[3/3] rõ ràng."""
    s = line.strip()
    if not s:
        return None
    if "frida-server" in s and "已监听" in s:
        m = re.search(r"已监听\s*(\d+)", s)
        port_txt = f" (cổng {m.group(1)})" if m else ""
        return f"[*] Kết nối Frida thành công{port_txt}"
    if "下载 https://" in s:
        return "[*] Đang tải frida-server lần đầu cho máy..."
    if s.startswith("[1/3]") and "SKU" in s:
        m = re.search(r"(\d+)", s[5:])
        cnt = m.group(1) if m else "các"
        return f"[1/3] Đang truy vấn {cnt} mã gói SKU trên CH Play..."
    if "返回 " in s and "offer" in s:
        m = re.search(r"返回\s*(\d+)", s)
        if m:
            return f"[*] CH Play phản hồi {m.group(1)} ưu đãi khả dụng."
    if "查询失败" in s:
        err = s.split("：", 1)[-1].strip()
        return f"[X] Lỗi truy vấn gói SKU ({err}) — kiểm tra mạng hoặc bấm [✕ Dọn Frida]."
    if s.startswith("[2/3]"):
        return "[2/3] Danh sách gói dùng thử US$0.00 (sắp xếp ngắn → dài):"
    if re.match(r"^\d+\s+g1\.", s):
        parts = s.split()
        if len(parts) >= 4:
            dur = " ".join(parts[3:]).replace("个月", " tháng").replace("(1 年)", "(1 năm)").strip()
            return f"  • #{parts[0]:<2} {parts[1]:<28} → {dur}"
    if "共 " in s and "份" in s and "最长" in s:
        m = re.search(r"共\s*(\d+)\s*份，最长\s*([^，]+)", s)
        if m:
            cnt = m.group(1)
            dur = re.sub(r"\s+", " ", m.group(2).replace("个月", " tháng").replace("(1 年)", " (1 năm)")).strip()
            return f"[OK] Tổng cộng {cnt} gói US$0.00 • Thời hạn hiệu lực: ~{dur}"
    if s.startswith("[3/3]"):
        m = re.search(r"共\s*(\d+)", s)
        cnt_txt = f" ({m.group(1)} gói)" if m else ""
        return f"[3/3] Đang mở bảng thanh toán gộp{cnt_txt}..."
    if "拉起失败" in s:
        err = s.split("：", 1)[-1].strip()
        return f"[X] Không mở được bảng thanh toán ({err}) — bật [Xóa cache G1] hoặc bấm [✕ Dọn Frida]."
    if "收银台已拉起" in s:
        return (
            "✅ ĐÃ MỞ ĐƠN US$0.00 — Kiểm tra đúng giá $0.00 rồi bấm [Đăng ký] 2 lần!\n"
            "[!] Giữ mạng ổn định 15s lúc đang xử lý thanh toán để không bị hủy đơn."
        )
    if "没有查到任何免费试用" in s or "没有可用免费试用" in s:
        return "[!] Tài khoản/khu vực này hiện không có gói dùng thử US$0.00 nào."
    if "Play 商店未启动" in s:
        return "[X] CH Play chưa khởi động kịp — hãy bấm [▶ BẮT ĐẦU MÁY] lại."
    if "没有可用 Activity" in s:
        return "[X] Google One chưa mở màn hình chính — hãy bật [Xóa cache G1] hoặc bấm [✕ Dọn Frida] rồi thử lại."
    if s.startswith("[X]") or "运行出错" in s or "Traceback" in s:
        err = s.replace("运行出错：", "").replace("[X]", "").strip()
        return f"[X] Lỗi mở đơn ({err}) — bấm [✕ Dọn Frida] rồi chạy lại."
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


def capture_screencap_png(serial: str) -> bytes:
    if not serial:
        return b""
    with BUSY_LOCK:
        lk = SCREENCAP_LOCKS.setdefault(serial, threading.Lock())
    if not lk.acquire(timeout=4.0):
        return b""
    try:
        r = subprocess.run(
            [ADB_EXE, "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=8,
        )
        if r.returncode == 0 and r.stdout[:8] == b"\x89PNG\r\n\x1a\n":
            return r.stdout
        return b""
    except Exception:
        return b""
    finally:
        lk.release()


def send_input_event(serial: str, kind: str, x1: int = 0, y1: int = 0, x2: int = 0, y2: int = 0, code: int = 0, text: str = ""):
    if not serial:
        return
    ensure_connected(serial)
    if kind == "tap":
        run_adb("shell", "input", "tap", str(int(x1)), str(int(y1)), serial=serial, timeout=6)
    elif kind == "swipe":
        run_adb("shell", "input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), "260", serial=serial, timeout=6)
    elif kind == "key":
        run_adb("shell", "input", "keyevent", str(int(code)), serial=serial, timeout=6)
    elif kind == "text" and text:
        _adb_type_text(serial, text)


def apply_device_proxy(serial: str, raw_proxy: str):
    val = (raw_proxy or "").strip()
    if not serial or not val:
        return
    ensure_connected(serial)
    # Hỗ trợ dạng host:port (hoặc lấy host:port từ chuỗi nhập)
    host_port = val.split("@")[-1]
    parts = host_port.split(":")
    if len(parts) >= 2:
        hp = f"{parts[0].strip()}:{parts[1].strip()}"
    else:
        add_log(f"[!] Định dạng Proxy chưa hợp lệ: {val}", serial)
        return
    run_adb("shell", "settings", "put", "global", "http_proxy", hp, serial=serial, timeout=8)
    DEVICE_PROXY[serial] = {"raw": val, "display": hp}
    add_log(f"[OK] Đã gắn Proxy: {hp}", serial)


def clear_device_proxy(serial: str):
    if not serial:
        return
    ensure_connected(serial)
    run_adb("shell", "settings put global http_proxy :0; settings delete global http_proxy", serial=serial, timeout=8)
    DEVICE_PROXY.pop(serial, None)
    add_log("[OK] Đã xóa cấu hình Proxy (dùng mạng mặc định).", serial)


def parse_card_info(raw_card: str):
    """Phân tích chuỗi thẻ dùng chung: hỗ trợ SoThe|MM/YY|CVC, dán nhiều dòng (SoThe / MMYY / CVC), hoặc cách nhau dấu cách."""
    s = (raw_card or "").strip()
    if not s:
        return None, "Chưa nhập thông tin thẻ Visa"
    if "|" in s:
        parts = [p.strip() for p in s.split("|") if p.strip()]
    elif "\n" in s or "\r" in s:
        parts = [p.strip() for p in s.splitlines() if p.strip()]
    else:
        m_lead = re.match(r"^((?:\d[\s-]*){13,19})\s+(.*)$", s)
        if m_lead:
            parts = [m_lead.group(1).strip()] + [p.strip() for p in m_lead.group(2).split() if p.strip()]
        else:
            parts = [p.strip() for p in s.split() if p.strip()]
    if len(parts) < 3:
        return None, "Định dạng thẻ cần là: SoThe|MM/YY|CVC (hoặc dán 3 dòng: Số thẻ / MMYY / CVC)"

    num = re.sub(r"\D", "", parts[0])
    if not (13 <= len(num) <= 19):
        return None, "Số thẻ chưa hợp lệ (cần 13–19 chữ số)"

    mm_raw = yy_raw = cvc = postal = ""
    p1_digits = re.sub(r"\D", "", parts[1])
    if "/" in parts[1] or len(p1_digits) in (4, 6):
        if "/" in parts[1]:
            sp = parts[1].split("/", 1)
            mm_raw = re.sub(r"\D", "", sp[0])
            yy_raw = re.sub(r"\D", "", sp[1])
        else:
            mm_raw = p1_digits[:2]
            yy_raw = p1_digits[2:]
        cvc = re.sub(r"\D", "", parts[2])
        postal = parts[3].strip() if len(parts) >= 4 else ""
    elif len(parts) >= 4:
        mm_raw = p1_digits
        yy_raw = re.sub(r"\D", "", parts[2])
        cvc = re.sub(r"\D", "", parts[3])
        postal = parts[4].strip() if len(parts) >= 5 else ""
    else:
        return None, "Thiếu tháng/năm hết hạn hoặc mã CVC"

    if not mm_raw.isdigit() or not (1 <= int(mm_raw) <= 12):
        return None, "Tháng hết hạn (MM) phải từ 01 đến 12"
    if len(yy_raw) < 2 or not yy_raw.isdigit():
        return None, "Năm hết hạn (YY) chưa hợp lệ"
    if not (3 <= len(cvc) <= 4):
        return None, "Mã CVC/CVV cần 3 hoặc 4 chữ số"

    return {
        "num": num,
        "mm": mm_raw.zfill(2)[:2],
        "yy": yy_raw[-2:],
        "cvc": cvc,
        "postal": postal,
        "masked": f"•••• {num[-4:]}",
    }, ""


def _human_type_digits(serial: str, digits: str, chunk_size: int = 4):
    for i in range(0, len(digits), chunk_size):
        chunk = digits[i : i + chunk_size]
        run_adb("shell", "input", "text", chunk, serial=serial, timeout=6)
        if i + chunk_size < len(digits):
            time.sleep(random.uniform(0.20, 0.32))


def _is_input_node(n) -> bool:
    cls = n.attrib.get("class") or ""
    return "EditText" in cls or "AutoCompleteTextView" in cls


def _is_on_card_form(nodes) -> bool:
    card_kws = ("card number", "số thẻ", "expiration date", "mm/yy", "cvc", "cvv", "save card", "lưu thẻ")
    for n in nodes:
        txt = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
        if any(k in txt for k in card_kws):
            return True
    return False


def _is_on_redeem_or_scan(nodes) -> bool:
    """Phát hiện nếu lỡ bấm nhầm vào màn Đổi mã / Quét mã quà tặng (Redeem code / Scan gift card)."""
    if _is_on_card_form(nodes):
        return False
    bad_kws = (
        "enter code to redeem", "redeem a gift card", "scan gift card",
        "nhập mã để đổi", "quét thẻ quà tặng", "quét mã", "đổi mã quà tặng",
    )
    joined = " | ".join(
        ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).strip().lower()
        for n in nodes
    )
    if any(k in joined for k in bad_kws):
        return True
    # Trang Redeem code đặc trưng: tiêu đề 'Redeem code' / 'Đổi mã' kèm ô nhập mã & nút 'Redeem' / 'Đổi' mà không có 'Add credit or debit card'
    if ("redeem" in joined or "đổi mã" in joined) and "credit or debit" not in joined and "tín dụng hoặc thẻ ghi nợ" not in joined:
        if any(_is_input_node(n) for n in nodes):
            return True
    return False


def _find_add_card_pt(nodes):
    add_card_btns = (
        "add credit or debit card",
        "thêm thẻ tín dụng hoặc thẻ ghi nợ",
        "add a credit or debit card",
        "credit or debit card",
        "thẻ tín dụng hoặc thẻ ghi nợ",
    )
    for n in nodes:
        for attr in ("text", "content-desc"):
            t = (n.attrib.get(attr) or "").strip().lower()
            if not t:
                continue
            if any(c in t for c in add_card_btns) and "redeem" not in t and "đổi mã" not in t and "quét" not in t:
                pt = center_of(n.attrib.get("bounds", ""))
                if pt:
                    return pt
    return None


def _open_add_card_form_safely(serial: str):
    """Mở đúng dòng 'Add credit or debit card' sau khi bảng CH Play ngừng trượt, tự thoát nếu đang kẹt ở màn Quét mã/Đổi mã."""
    nodes = dump_ui_nodes(serial)
    if any("download manager" in ((n.attrib.get("text") or "").lower()) for n in nodes):
        run_adb("shell", "pm enable com.android.providers.downloads >/dev/null 2>&1", serial=serial, timeout=6)
        tap_any_text(serial, ("Turn on", "Bật", "Cancel", "Hủy"), exact=True, nodes=nodes)
        time.sleep(1.2)
        nodes = dump_ui_nodes(serial)

    if _is_on_redeem_or_scan(nodes):
        add_log("[*] Đang thoát màn Đổi mã / Quét mã để quay về Thêm thẻ...", serial)
        if not tap_any_text(serial, ("Back", "Quay lại", "Close", "Đóng"), exact=True, nodes=nodes):
            run_adb("shell", "input", "keyevent", "4", serial=serial, timeout=5)
        time.sleep(1.6)
        nodes = dump_ui_nodes(serial)

    if _is_on_card_form(nodes):
        return nodes

    for attempt in range(2):
        pt1 = _find_add_card_pt(nodes)
        if pt1:
            # Chờ 0.7s kiểm tra lại tọa độ để chắc chắn bảng thanh toán đã trượt xong 100%, không bấm trượt xuống dòng Redeem code!
            time.sleep(0.7)
            nodes2 = dump_ui_nodes(serial)
            if _is_on_card_form(nodes2):
                return nodes2
            pt2 = _find_add_card_pt(nodes2) or pt1
            run_adb("shell", "input", "tap", str(pt2[0]), str(pt2[1]), serial=serial)
            add_log("[*] Đã chọn 'Add credit or debit card'...", serial)
            time.sleep(2.4)
            nodes_after = dump_ui_nodes(serial)
            if _is_on_redeem_or_scan(nodes_after):
                add_log("[!] Bảng vừa dịch chuyển trúng dòng Đổi/Quét mã — tự quay lại chọn đúng Thêm thẻ...", serial)
                run_adb("shell", "input", "keyevent", "4", serial=serial, timeout=5)
                time.sleep(1.6)
                nodes = dump_ui_nodes(serial)
                continue
            return nodes_after

        if attempt == 0:
            add_log("[*] Đang mở Phương thức thanh toán CH Play...", serial)
            run_adb(
                "shell", "am", "start", "-a", "android.intent.action.VIEW",
                "-d", "https://play.google.com/store/paymentmethods",
                "-p", "com.android.vending",
                serial=serial, timeout=10,
            )
            time.sleep(3.0)
            nodes = dump_ui_nodes(serial)
            if _is_on_card_form(nodes):
                return nodes
    return nodes


def _needs_payment_method_on_pop(nodes) -> bool:
    kws = (
        "add payment method", "thêm phương thức thanh toán",
        "add credit or debit card", "thêm thẻ tín dụng hoặc thẻ ghi nợ",
    )
    for n in nodes:
        txt = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
        if any(k in txt for k in kws):
            return True
    return _is_on_card_form(nodes)


def fill_visa_card(serial: str, raw_card: str, _already_locked: bool = False):
    card, err = parse_card_info(raw_card)
    if not card:
        add_log(f"[!] {err}.", serial)
        return
    if not _already_locked and not _try_acquire_device(serial, "Điền Visa"):
        return
    try:
        ensure_connected(serial)
        masked = card["masked"]
        set_device_status(serial, f"Đang điền thẻ {masked}...")
        add_log(f"[*] Bắt đầu điền thẻ Visa dùng chung ({masked}) theo nhịp người thật...", serial)

        nodes = _open_add_card_form_safely(serial)
        if not _is_on_card_form(nodes):
            add_log("[!] Chưa mở được form nhập thẻ — hãy mở bảng thanh toán CH Play rồi thử lại.", serial)
            return

        # Tìm chính xác 3 ô: Card number (AutoCompleteTextView), Expiration date (EditText), CVV (AutoCompleteTextView)
        # Lưu ý: Ô Card number có icon 'Quét thẻ' (text_input_start_icon ở góc trái x=47..119) & 'Help' ở góc phải -> chấm đúng vùng giữa ô chữ!
        inputs = [n for n in nodes if _is_input_node(n)]
        card_node = None
        for n in inputs:
            lb = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
            if any(k in lb for k in ("card number", "số thẻ")):
                card_node = n
                break
        if card_node is None and inputs:
            card_node = inputs[0]

        if card_node is not None:
            existing_txt = card_node.attrib.get("text") or ""
            has_old_digits = bool(re.search(r"\d{2,}", existing_txt))
            if (card_node.attrib.get("focused") or "").lower() != "true" or has_old_digits:
                pt = center_of(card_node.attrib.get("bounds", ""))
                if pt:
                    run_adb("shell", "input", "tap", str(pt[0]), str(pt[1]), serial=serial)
                    time.sleep(0.45)
            if has_old_digits:
                run_adb("shell", "input keycombination 113 29; input keyevent 67", serial=serial, timeout=6)
                time.sleep(0.3)

        # 1. Gõ 16 số thẻ theo từng cụm 4 số tự nhiên
        _human_type_digits(serial, card["num"], chunk_size=4)
        time.sleep(0.55)

        # 2. Ô MM/YY (Expiration date)
        nodes_exp = dump_ui_nodes(serial)
        inputs_exp = [n for n in nodes_exp if _is_input_node(n)]
        exp_node = None
        for n in inputs_exp:
            lb = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
            if any(k in lb for k in ("expiration", "month", "mm/yy", "hết hạn", "tháng")):
                exp_node = n
                break
        if exp_node is None and len(inputs_exp) >= 2:
            exp_node = inputs_exp[1]
        if exp_node is not None and (exp_node.attrib.get("focused") or "").lower() != "true":
            pt_exp = center_of(exp_node.attrib.get("bounds", ""))
            if pt_exp:
                run_adb("shell", "input", "tap", str(pt_exp[0]), str(pt_exp[1]), serial=serial)
                time.sleep(0.4)

        _human_type_digits(serial, card["mm"] + card["yy"], chunk_size=2)
        time.sleep(0.50)

        # 3. Ô CVV / CVC
        nodes_cvc = dump_ui_nodes(serial)
        inputs_cvc = [n for n in nodes_cvc if _is_input_node(n)]
        cvc_node = None
        for n in inputs_cvc:
            lb = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
            if any(k in lb for k in ("cvv", "cvc", "security code", "mã bảo mật")):
                cvc_node = n
                break
        if cvc_node is None and len(inputs_cvc) >= 3:
            cvc_node = inputs_cvc[2]
        if cvc_node is not None and (cvc_node.attrib.get("focused") or "").lower() != "true":
            pt_cvc = center_of(cvc_node.attrib.get("bounds", ""))
            if pt_cvc:
                run_adb("shell", "input", "tap", str(pt_cvc[0]), str(pt_cvc[1]), serial=serial)
                time.sleep(0.4)

        _human_type_digits(serial, card["cvc"], chunk_size=4)
        time.sleep(0.75)

        # 4. Điền Zip / Mã bưu chính nếu thẻ yêu cầu và người dùng có nhập kèm
        if card["postal"]:
            nodes_zip = dump_ui_nodes(serial)
            for n in nodes_zip:
                if _is_input_node(n):
                    lb = ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).lower()
                    if any(k in lb for k in ("zip", "postal", "bưu chính", "mã bưu")):
                        pt_zip = center_of(n.attrib.get("bounds", ""))
                        if pt_zip:
                            run_adb("shell", "input", "tap", str(pt_zip[0]), str(pt_zip[1]), serial=serial)
                            time.sleep(0.35)
                            _adb_type_text(serial, card["postal"])
                            time.sleep(0.45)
                        break

        # 5. Tự bấm nút Lưu thẻ / Save card
        save_btns = ("Save card", "Lưu thẻ", "Save", "Lưu")
        nodes_end = dump_ui_nodes(serial)
        saved = tap_any_text(serial, save_btns, exact=True, nodes=nodes_end) or tap_any_text(serial, ("Save card", "Lưu thẻ"), nodes=nodes_end)
        if not saved:
            run_adb("shell", "input", "keyevent", "111", serial=serial, timeout=5)
            time.sleep(0.6)
            saved = tap_any_text(serial, save_btns, exact=True) or tap_any_text(serial, ("Save card", "Lưu thẻ"))

        set_device_status(serial, f"Đã điền Visa {masked}")
        if saved:
            add_log(f"[OK] Đã điền thẻ Visa ({masked}) & bấm Save card — chờ CH Play lưu thẻ!", serial)
        else:
            add_log(f"[OK] Đã điền xong số thẻ Visa ({masked}) — bạn kiểm tra nút Save card trên MuMu nhé!", serial)
    finally:
        if not _already_locked:
            _release_device(serial)


def quick_check_device(serial: str):
    if not serial:
        return
    ensure_connected(serial)
    root_ok = ensure_adb_root(serial)
    out_acc = run_adb("shell", "dumpsys", "account", serial=serial, timeout=8).stdout or ""
    accs = re.findall(r"Account \{name=([^,]+), type=com\.google\}", out_acc)
    pxy = run_adb("shell", "settings", "get", "global", "http_proxy", serial=serial, timeout=6).stdout.strip()
    if pxy in ("", "null", ":0"):
        pxy = "Mặc định"
    g1_ok = "package:" in (run_adb("shell", "pm", "path", "com.google.android.apps.subscriptions.red", serial=serial, timeout=6).stdout or "")
    ps_ok = "package:" in (run_adb("shell", "pm", "path", "com.android.vending", serial=serial, timeout=6).stdout or "")
    add_log(
        f"[Check nhanh] Root={'OK' if root_ok else 'NO'} | Gmail={', '.join(accs) if accs else 'Trống'} | "
        f"One={'OK' if g1_ok else 'Thiếu'} | Play={'OK' if ps_ok else 'Thiếu'} | Proxy={pxy}",
        serial,
    )
    set_device_status(serial, f"Check xong • {'Có Gmail' if accs else 'Chưa đăng nhập'}")


def reset_new_acc(serial: str):
    if not _try_acquire_device(serial, "Acc mới"):
        return
    try:
        ev = MONITOR_STOP.pop(serial, None)
        if ev:
            ev.set()
        set_device_status(serial, "Đang dọn Acc mới...")
        ensure_connected(serial)
        add_log("=== Xóa app + Xóa acc cũ + Add acc mới ===", serial)
        pkgs = [
            ("Google One", "com.google.android.apps.subscriptions.red"),
            ("Play Store", "com.android.vending"),
            ("GMS", "com.google.android.gms"),
            ("GSF", "com.google.android.gsf"),
        ]
        for label, pkg in pkgs:
            run_adb("shell", "am", "force-stop", pkg, serial=serial, timeout=8)
            res = run_adb("shell", "pm", "clear", pkg, serial=serial, timeout=12).stdout.strip()
            suffix = "" if (not res or res == "Success") else f" ({res})"
            add_log(f"[OK] Đã xóa {label}{suffix}", serial)
        block_google_auto_updates(serial, force=True)
        if has_google_account(serial):
            remove_accounts_flow(serial)
        with BUSY_LOCK:
            PENDING_SERIAL_EMAIL.pop(serial, None)
            MANUAL_HOLD_SERIALS.pop(serial, None)
        run_adb(
            "shell", "am", "start", "-a", "android.settings.ADD_ACCOUNT_SETTINGS",
            "--esa", "account_types", "com.google", "--activity-clear-top",
            serial=serial, timeout=10,
        )
        set_device_status(serial, "Sẵn sàng thêm Acc mới")
        add_log("[OK] Đã mở màn hình đăng nhập tài khoản mới!", serial)
    finally:
        _release_device(serial)


def cleanup_frida_bridge(serial: str, frida_port: int):
    if not serial:
        return
    ensure_connected(serial)
    run_adb("forward", "--remove", f"tcp:{frida_port}", serial=serial, timeout=6)
    run_adb("shell", "am force-stop com.google.android.apps.subscriptions.red", serial=serial, timeout=6)
    _release_device(serial)
    set_device_status(serial, "Đã làm mới kết nối Frida")
    add_log(f"[OK] Đã dọn cổng Frida ({frida_port}) & làm mới Google One.", serial)


def monitor_order_120s(serial: str, duration: int = 120):
    prev = MONITOR_STOP.get(serial)
    if prev:
        prev.set()
    stop_ev = threading.Event()
    MONITOR_STOP[serial] = stop_ev
    add_log(f"[*] Theo dõi thanh toán ({duration}s)...", serial)
    start_t = time.time()
    tick = 0
    while not stop_ev.is_set():
        elapsed = int(time.time() - start_t)
        rem = duration - elapsed
        if rem <= 0:
            add_log("[!] Hết giờ theo dõi.", serial)
            set_device_status(serial, "Hết giờ theo dõi")
            return
        set_device_status(serial, f"Đã mở đơn $0.00 — Đang theo dõi ({rem}s)")
        time.sleep(4.0)
        tick += 1
        if stop_ev.is_set():
            return
        if tick % 2 == 0:
            nodes = dump_ui_nodes(serial)
            texts = " | ".join((n.attrib.get("text") or "") for n in nodes).lower()
            if any(k in texts for k in ("subscribed", "đã đăng ký", "payment successful", "thanh toán thành công", "manage subscription", "quản lý gói")):
                add_log("✅ ĐÃ ĐĂNG KÝ THÀNH CÔNG GÓI $0.00!", serial)
                set_device_status(serial, "✅ Đã lên Pro thành công!")
                return


def run_pro_trials_one(
    serial: str,
    frida_port: int,
    scan_only: bool,
    _already_locked: bool = False,
    standard_6: bool = True,
    clear_g1: bool = False,
    auto_monitor: bool = True,
):
    label = "Quét gói" if scan_only else "Mở Pop"
    if not _already_locked and not _try_acquire_device(serial, label):
        return
    opened_pop = False
    try:
        set_device_status(serial, f"Đang {label.lower()}...")
        if not ensure_adb_root(serial):
            add_log(f"[X] Máy {serial} chưa kết nối ADB — hãy bật máy hoặc bấm Làm mới.", serial)
            set_device_status(serial, "Chưa kết nối ADB")
            return
        g1_check = run_adb("shell", "pm", "path", "com.google.android.apps.subscriptions.red", serial=serial, timeout=8).stdout or ""
        if "package:" not in g1_check:
            add_log("[*] Máy này chưa cài Google One — tự động cài đặt từ backup_apk...", serial)
            install_google_one(serial)
        if clear_g1:
            add_log("[*] Xóa cache Google One trước khi mở đơn...", serial)
            run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=serial, timeout=8)
            run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=serial, timeout=10)
        add_log(f"[*] Đang khởi động CH Play & Google One ({label}{' • 6 gói chuẩn' if standard_6 else ' • Full SKU'})...", serial)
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
        if standard_6:
            cmd += ["--skus", STANDARD_6_SKUS]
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
                if "收银台已拉起" in line:
                    opened_pop = True
                formatted = _format_pro_trial_line(line, scan_only)
                if formatted:
                    add_log(formatted, serial)
            rc = proc.wait()
            if rc != 0:
                add_log(f"[!] Tiến trình kết thúc với mã {rc}.", serial)
                set_device_status(serial, f"Lỗi {label} (mã {rc})")
            elif scan_only:
                set_device_status(serial, "Đã quét gói xong")
        finally:
            with RUNNING_PROCS_LOCK:
                RUNNING_PROCS.discard(proc)
        if opened_pop and not scan_only:
            time.sleep(2.6)
            pop_nodes = dump_ui_nodes(serial)
            if _needs_payment_method_on_pop(pop_nodes) or _is_on_redeem_or_scan(pop_nodes):
                if SHARED_VISA_CARD:
                    add_log("[*] Phát hiện tài khoản chưa gắn phương thức thanh toán — tự động điền thẻ dùng chung...", serial)
                    fill_visa_card(serial, SHARED_VISA_CARD, _already_locked=True)
                else:
                    after_open = _open_add_card_form_safely(serial)
                    if _is_on_card_form(after_open):
                        add_log("[!] Tài khoản chưa có thẻ — đã mở sẵn form Thêm thẻ (dán thẻ vào [💳 THẺ DÙNG CHUNG] để tự điền 100%).", serial)
    finally:
        if not _already_locked:
            _release_device(serial)
    if opened_pop and not scan_only:
        if auto_monitor:
            threading.Thread(target=monitor_order_120s, args=(serial, 120), daemon=True).start()
        else:
            set_device_status(serial, "Đã mở đơn $0.00")


def run_pro_trials_parallel(serials, scan_only: bool, standard_6: bool = True, clear_g1: bool = False):
    def _worker(pair):
        idx, serial = pair
        run_pro_trials_one(serial, _frida_port_for_serial(serial, idx), scan_only, standard_6=standard_6, clear_g1=clear_g1)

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
        block_google_auto_updates(serial, force=True)
        add_log("[OK] Đã dọn sạch cache CH Play & Google One — đang mở lại đơn $0.00...", serial)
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


def load_ui_html() -> str:
    tpl = os.path.join(HERE, "ui_template.html")
    with open(tpl, "r", encoding="utf-8") as f:
        return f.read()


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
            data = load_ui_html().encode("utf-8")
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
                dev_logs = {k: v[-180:] for k, v in DEVICE_LOGS.items()}
                dev_stat = dict(DEVICE_STATUS)
                self._send_json({
                    "logs": LOGS[-300:],
                    "device_logs": dev_logs,
                    "device_status": dev_stat,
                    "finished_emails": FINISHED_BROWSER_EVENTS[-50:],
                })
        elif p == "/api/screencap":
            qs = parse_qs(urlparse(self.path).query)
            ser = (qs.get("serial") or [""])[0].strip()
            png = capture_screencap_png(ser)
            if not png:
                self.send_response(204)
                self.end_headers()
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(png)))
                self.end_headers()
                self.wfile.write(png)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        global MAX_MUMU_TABS, SHARED_VISA_CARD
        p = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if "card" in body:
            SHARED_VISA_CARD = str(body.get("card") or "").strip()

        if p == "/api/sync_visa":
            self._send_json({"ok": True, "has_card": bool(SHARED_VISA_CARD)})
            return

        serials = body.get("serials") or []
        if not serials and body.get("serial"):
            serials = [body["serial"]]
        creds = parse_cred_lines(body.get("creds") or body.get("cred") or "")

        if p == "/api/devices":
            items = list_devices_and_accounts()
            self._send_json({"items": items, "max_tabs": MAX_MUMU_TABS})
            return

        if p == "/api/set_max_tabs":
            new_max = max(1, min(int(body.get("max_tabs") or 2), 6))
            MAX_MUMU_TABS = new_max
            add_log(f"[*] Đã đặt giới hạn số máy MuMu tối đa = {MAX_MUMU_TABS}.", "Queue")
            if bool(body.get("prune")):
                threading.Thread(target=prune_surplus_mumu_tabs, args=(MAX_MUMU_TABS,), daemon=True).start()
            self._send_json({"ok": True, "max_tabs": MAX_MUMU_TABS})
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
            ser = (body.get("serial") or "").strip()
            mode = (body.get("mode") or "").strip()
            with LOGS_LOCK:
                if mode == "system":
                    LOGS.clear()
                elif ser:
                    DEVICE_LOGS.pop(ser, None)
                elif body.get("all"):
                    LOGS.clear()
                    DEVICE_LOGS.clear()
            self._send_json({"ok": True})
            return

        if p == "/api/input_event":
            ser = serials[0] if serials else ""
            threading.Thread(
                target=send_input_event,
                args=(
                    ser,
                    str(body.get("kind") or "tap"),
                    int(body.get("x1") or 0),
                    int(body.get("y1") or 0),
                    int(body.get("x2") or 0),
                    int(body.get("y2") or 0),
                    int(body.get("code") or 0),
                    str(body.get("text") or ""),
                ),
                daemon=True,
            ).start()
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
            expand = bool(body.get("expand", False))
            threading.Thread(target=create_android12_env, kwargs={"expand": expand}, daemon=True).start()
        elif p == "/api/launch_mumu":
            threading.Thread(target=launch_mumu_tabs, args=(serials, indices), daemon=True).start()
        elif p == "/api/shutdown_mumu":
            threading.Thread(target=shutdown_mumu_tabs, args=(serials, indices), daemon=True).start()
        elif p == "/api/rotate_a12":
            threading.Thread(target=rotate_android12_env, args=(serials, indices), daemon=True).start()
        elif p == "/api/delete_all_mumu":
            threading.Thread(target=delete_all_mumu_instances, daemon=True).start()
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
                pend = PENDING_SERIAL_EMAIL.get(s, "")
                secret = ""
                if pend:
                    for em, _, sec in creds:
                        if _norm_email(em) == pend and sec:
                            secret = sec
                            break
                if not secret:
                    secret = (creds[idx][2] if idx < len(creds) else (creds[0][2] if creds else ""))
                if not secret:
                    add_log("[!] Không tìm thấy mã secret 2FA trong ô nhập phía trên.", s)
                    return
                nodes = dump_ui_nodes(s)
                another_btns = (
                    "Try another way", "Thử cách khác", "More ways to sign in",
                    "Các cách đăng nhập khác", "Use another way", "Dùng cách khác",
                )
                for _ in range(3):
                    scr, _, _, _ = _detect_login_screen(nodes, pend, has_secret=True, try_another_left=True)
                    if scr != "TRY_ANOTHER_WAY":
                        break
                    if not tap_any_text(s, another_btns, nodes=nodes):
                        _scroll_auth_down(s)
                        time.sleep(1.0)
                        tap_any_text(s, another_btns)
                    add_log("[*] Đã bấm 'Try another way / Thử cách khác'...", s)
                    time.sleep(2.3)
                    nodes = dump_ui_nodes(s)
                scr, _, _, _ = _detect_login_screen(nodes, pend, has_secret=True, try_another_left=False)
                if scr == "TOTP_CHOOSE":
                    if not tap_any_text(s, ("google authenticator", "authenticator"), nodes=nodes):
                        _scroll_auth_down(s)
                        time.sleep(1.0)
                        tap_any_text(s, ("google authenticator", "authenticator"))
                    add_log("[*] Đã chọn Google Authenticator...", s)
                    time.sleep(2.3)
                    nodes = dump_ui_nodes(s)
                fill_totp(s, secret, nodes=nodes)
            run_parallel(_totp_i)
        elif p == "/api/clear_play":
            def _clr_play(pair):
                _, s = pair
                ensure_connected(s)
                run_adb("shell", "am", "force-stop", "com.android.vending", serial=s, timeout=8)
                res = run_adb("shell", "pm", "clear", "com.android.vending", serial=s, timeout=12).stdout.strip()
                block_google_auto_updates(s, force=True)
                set_device_status(s, "Đã dọn cache CH Play")
                suffix = "" if (not res or res == "Success") else f" ({res})"
                add_log(f"[OK] Đã dọn sạch cache CH Play (giữ nguyên Gmail){suffix}.", s)
            run_parallel(_clr_play)
        elif p == "/api/clear_one":
            def _clr_one(pair):
                _, s = pair
                ensure_connected(s)
                run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=s, timeout=8)
                res = run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=s, timeout=12).stdout.strip()
                set_device_status(s, "Đã dọn cache Google One")
                suffix = "" if (not res or res == "Success") else f" ({res})"
                add_log(f"[OK] Đã dọn sạch cache Google One (giữ nguyên Gmail){suffix}.", s)
            run_parallel(_clr_one)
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
            std6 = bool(body.get("standard_6", True))
            cg1 = bool(body.get("clear_g1", False))
            threading.Thread(
                target=run_pro_trials_parallel,
                args=(serials, bool(body.get("scan")), std6, cg1),
                daemon=True,
            ).start()
        elif p == "/api/quick_check":
            run_parallel(lambda pair: quick_check_device(pair[1]))
        elif p == "/api/new_acc":
            run_parallel(lambda pair: reset_new_acc(pair[1]))
        elif p == "/api/cleanup_frida":
            run_parallel(lambda pair: cleanup_frida_bridge(pair[1], _frida_port_for_serial(pair[1], pair[0])))
        elif p == "/api/monitor_order":
            run_parallel(lambda pair: monitor_order_120s(pair[1], int(body.get("duration") or 120)))
        elif p == "/api/open_play_store":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "monkey", "-p", "com.android.vending", "-c", "android.intent.category.LAUNCHER", "1", serial=pair[1], timeout=8), add_log("[OK] Đã mở CH Play.", pair[1])))
        elif p == "/api/set_proxy":
            pxy = str(body.get("proxy") or "").strip()
            run_parallel(lambda pair: apply_device_proxy(pair[1], pxy))
        elif p == "/api/clear_proxy":
            run_parallel(lambda pair: clear_device_proxy(pair[1]))
        elif p == "/api/fill_visa":
            card_raw = str(body.get("card") or "").strip()
            run_parallel(lambda pair: fill_visa_card(pair[1], card_raw))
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
