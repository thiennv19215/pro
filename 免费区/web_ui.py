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
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


HERE = os.path.dirname(os.path.abspath(__file__))
MUMU_ADB = r"C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe"
MUMU_MGR = r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe"
COMMON_PORTS = (
    "16384", "16416", "16448", "16480", "16512", "16544", "16576", "16608",
    "7555", "62001", "21503",
)
PORT = 8765

LOGS = []
LOGS_LOCK = threading.Lock()
PRO_TRIAL_LOCK = threading.Lock()
MUMU_CREATE_LOCK = threading.Lock()
BUSY_LOCK = threading.Lock()
BUSY_SERIALS = set()
PENDING_SERIAL_EMAIL = {}  # serial -> normalized email (giữ máy khi chờ xác nhận thủ công)
ACTIVE_EMAILS = set()      # các email đang chạy trong hàng đợi
AUTO_FLOW_STOP = threading.Event()
FINISHED_BROWSER_EVENTS = []
FINISHED_BROWSER_SEQ = 0


def add_log(msg: str, prefix: str = ""):
    ts = time.strftime("%H:%M:%S")
    tag = f"[{prefix}] " if prefix else ""
    with LOGS_LOCK:
        for line in str(msg).splitlines():
            LOGS.append(f"[{ts}] {tag}{line}")
        if len(LOGS) > 800:
            del LOGS[:-800]


def find_adb():
    candidates = [
        os.environ.get("ADB_PATH", ""),
        MUMU_ADB,
        r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
        r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
        "adb.exe",
        "adb",
    ]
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
        t = n.attrib.get("text", "")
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


def create_android12_env():
    if not os.path.exists(MUMU_MGR):
        add_log("[X] Không tìm thấy MuMuManager.exe")
        return
    with MUMU_CREATE_LOCK:
        add_log("[*] Đang tạo tab giả lập Android 12 mới...")
        res = run_mumu("create", "-n", "1", "--version", "12", timeout=60)
        if not res or res.returncode != 0:
            add_log(f"[X] Tạo máy thất bại: {res.stderr if res else ''}")
            return
        try:
            created = json.loads(res.stdout)
            new_idx = next(iter(created.keys()))
        except Exception:
            add_log(f"[!] Không đọc được index máy mới: {res.stdout}")
            return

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
        add_log(f"[!] Tab {new_idx} khởi động quá lâu, hãy kiểm tra thủ công.")
        return

    add_log(f"[OK] Tab {new_idx} đã boot xong tại {serial}!", serial)
    for _ in range(15):
        ensure_connected(serial)
        boot_ok = run_adb("shell", "getprop", "sys.boot_completed", serial=serial, timeout=6).stdout.strip()
        if boot_ok == "1":
            break
        time.sleep(2)
    install_google_one(serial)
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
    idxs = _resolve_mumu_indices(serials, indices)
    for idx in idxs:
        add_log(f"Đang tắt và xóa Tab {idx}...", f"Tab {idx}")
        run_mumu("control", "-v", idx, "shutdown", timeout=20)
        for _ in range(15):
            time.sleep(2)
            chk = run_mumu("info", "-v", idx, timeout=10)
            try:
                if chk and not json.loads(chk.stdout).get("is_process_started"):
                    break
            except Exception:
                break
        r = run_mumu("delete", "-v", idx, timeout=30)
        add_log(r.stdout.strip() if r else "Done", f"Tab {idx}")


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


def _detect_login_screen(nodes, email: str):
    """Nhận diện màn hình đăng nhập hiện tại trên giả lập."""
    texts = [n.attrib.get("text", "").strip() for n in nodes if (n.attrib.get("text") or "").strip()]
    joined = " | ".join(texts)
    low = joined.lower()

    if "wrong password" in low or "sai mật khẩu" in low:
        return "WRONG_PASSWORD", joined, None, None
    if "recaptcha" in low or "not a robot" in low or "không phải người máy" in low:
        return "RECAPTCHA", joined, None, None
    if "checking info" in low or "đang kiểm tra thông tin" in low:
        return "CHECKING_INFO", joined, None, None
    if "google authenticator" in low:
        return "TOTP_CHOOSE", joined, None, None
    if "check your" in low or "tap yes" in low or "kiểm tra điện thoại" in low:
        return "PROMPT_WAIT", joined, None, None

    edit_pt = None
    is_id_field = False
    for n in nodes:
        cls = n.attrib.get("class", "")
        rid = (n.attrib.get("resource-id") or "").lower()
        if rid == "identifierid":
            edit_pt = center_of(n.attrib.get("bounds", ""))
            is_id_field = True
            break
        if "EditText" in cls and not edit_pt:
            edit_pt = center_of(n.attrib.get("bounds", ""))

    next_pt = _find_next_button(nodes)

    if any(k in low for k in ("show password", "hiện mật khẩu", "enter your password", "nhập mật khẩu")) and edit_pt:
        return "PASSWORD_INPUT", joined, edit_pt, next_pt

    if is_id_field or (
        edit_pt and any(k in low for k in ("sign in", "đăng nhập", "email or phone", "email hoặc số điện thoại", "forgot email", "bạn quên địa chỉ email"))
    ):
        return "EMAIL_INPUT", joined, edit_pt, next_pt

    if edit_pt and any(k in low for k in ("2-step", "xác minh 2 bước", "authenticator", "enter code", "nhập mã", "verification code", "mã xác minh")):
        return "TOTP_INPUT", joined, edit_pt, next_pt

    if any(k in texts for k in ("I agree", "Tôi đồng ý", "Don't turn on", "MORE", "ACCEPT")):
        return "CONSENT", joined, None, None

    if not edit_pt and ("sign in to find the latest" in low or any(t.lower() in ("sign in", "đăng nhập") for t in texts)):
        return "SIGN_IN_BTN", joined, None, None

    return "UNKNOWN", joined, edit_pt, next_pt


def do_login(serial: str, email: str, password: str, secret: str):
    ensure_connected(serial)
    if "@" not in email:
        email = email + "@gmail.com"
    if has_google_account(serial, email):
        add_log(f"[OK] Tài khoản {email} đã có sẵn trên máy — chạy quy trình luôn!", serial)
        return True

    # Chỉ bỏ qua ADD_ACCOUNT_SETTINGS nếu đang ở sẵn màn nhập email/pass/2FA/consent
    cur_nodes = dump_ui_nodes(serial)
    cur_screen, _, _, _ = _detect_login_screen(cur_nodes, email)
    if cur_screen not in ("EMAIL_INPUT", "PASSWORD_INPUT", "TOTP_CHOOSE", "TOTP_INPUT", "CONSENT"):
        add_log(f"Mở màn hình đăng nhập Google cho {email}...", serial)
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

    last_screen = ""
    email_done = False
    pw_done = False
    totp_done = False

    for step in range(120):
        if AUTO_FLOW_STOP.is_set():
            add_log("[!] Đã dừng theo lệnh dừng hàng đợi.", serial)
            return False

        if has_google_account(serial, email):
            add_log(f"[OK] Tài khoản {email} đã đăng nhập xong trên máy!", serial)
            return True

        nodes = dump_ui_nodes(serial)
        screen, joined, edit_pt, next_pt = _detect_login_screen(nodes, email)
        if screen != last_screen:
            add_log(f"[Màn hình: {screen}]" + (f" ({joined[:90]})" if screen == "UNKNOWN" and joined else ""), serial)
            last_screen = screen

        if screen == "WRONG_PASSWORD":
            add_log("[X] Sai mật khẩu!", serial)
            return False

        if screen == "SIGN_IN_BTN":
            if tap_text(serial, "Sign in", exact=True) or tap_text(serial, "Đăng nhập", exact=True):
                add_log("Đã bấm Sign in → chờ mở màn hình nhập email...", serial)
            time.sleep(2.5)
            continue

        if screen in ("CHECKING_INFO", "RECAPTCHA", "PROMPT_WAIT", "UNKNOWN"):
            time.sleep(2.5)
            continue

        if screen == "EMAIL_INPUT" and edit_pt:
            if not email_done:
                run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.7)
                # Xóa nhanh nếu ô đang có chữ cũ
                run_adb("shell", "input", "keyevent", "123", serial=serial)
                run_adb("shell", "input", "text", email, serial=serial)
                time.sleep(0.5)
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                else:
                    run_adb("shell", "input", "keyevent", "66", serial=serial)
                email_done = True
                add_log(f"Đã điền email ({email}) → chờ chuyển màn...", serial)
                time.sleep(2.5)
            else:
                # Nếu vẫn kẹt ở EMAIL_INPUT sau khi bấm Next, thử bấm Next lại
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                email_done = False
                time.sleep(2.0)
            continue

        if screen == "PASSWORD_INPUT" and edit_pt:
            if not pw_done:
                run_adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.7)
                safe_pw = password.replace("'", "'\\''")
                run_adb("shell", f"input text '{safe_pw}'", serial=serial)
                time.sleep(0.5)
                if next_pt:
                    run_adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                else:
                    run_adb("shell", "input", "keyevent", "66", serial=serial)
                pw_done = True
                add_log("Đã điền mật khẩu → chờ chuyển màn...", serial)
                time.sleep(3.0)
            else:
                time.sleep(2.5)
            continue

        if screen == "TOTP_CHOOSE":
            if secret:
                add_log("Chọn phương thức Google Authenticator...", serial)
                tap_text(serial, "Google Authenticator")
                time.sleep(2.5)
            else:
                add_log("[!] Cần chọn/nhập 2FA thủ công (chưa có secret).", serial)
                time.sleep(3.0)
            continue

        if screen == "TOTP_INPUT":
            if secret and not totp_done:
                fill_totp(serial, secret)
                totp_done = True
                time.sleep(3.0)
            else:
                time.sleep(3.0)
            continue

        if screen == "CONSENT":
            for btn in ("I agree", "Tôi đồng ý", "Don't turn on", "MORE", "ACCEPT"):
                if tap_text(serial, btn, exact=True):
                    add_log(f"Đã bấm {btn}", serial)
                    time.sleep(2.5)
                    break
            continue

        time.sleep(2.0)

    add_log(f"[X] Hết thời gian chờ đăng nhập {email}.", serial)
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


def allocate_emulator_for_email(email: str):
    """Tìm 1 máy A12 đang rảnh & sạch (hoặc đã có/được giữ riêng cho đúng email này); nếu bận/đã có mail khác thì tự tạo máy A12 mới."""
    clean = _norm_email(email)

    with BUSY_LOCK:
        items = list_devices_and_accounts()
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

    add_log(f"[*] Không có máy trống rảnh cho {clean or 'tài khoản'} — tự động tạo máy A12 mới (ROOT + Google One)...", "Queue")
    serial = create_android12_env()
    if serial:
        with BUSY_LOCK:
            BUSY_SERIALS.add(serial)
            if clean:
                PENDING_SERIAL_EMAIL[serial] = clean
    return serial


def run_emulator_auto_flow(serial: str, email: str, password: str, secret: str, idx: int = 0, run_trials: bool = True):
    clean = _norm_email(email)
    try:
        if not serial:
            serial = allocate_emulator_for_email(email)
        if not serial:
            add_log(f"[X] Không tạo/khởi động được môi trường A12 cho {email}.", "Queue")
            return

        add_log(f"[*] Bắt đầu quy trình cho {clean or '(không có email)'} trên {serial}...", serial)
        ensure_connected(serial)
        g1_check = run_adb("shell", "pm", "path", "com.google.android.apps.subscriptions.red", serial=serial, timeout=8).stdout
        if "package:" not in g1_check:
            add_log("[*] Chưa thấy Google One trên máy — đang cài từ backup_apk...", serial)
            install_google_one(serial)

        if email and password:
            ok = do_login(serial, email, password, secret)
            if not ok:
                if clean:
                    with BUSY_LOCK:
                        PENDING_SERIAL_EMAIL[serial] = clean
                add_log(f"[!] Giữ nguyên máy {serial} cho {clean} để bạn tự xác nhận (không bỏ qua & không gán mail khác vào máy này).", serial)
                return
        else:
            add_log("[!] Thiếu email hoặc mật khẩu.", serial)
            return

        if run_trials:
            time.sleep(2.0)
            run_pro_trials_one(serial, 27042 + idx, scan_only=False)

        mark_email_finished(email)
        add_log(f"[OK] Hoàn tất quy trình cho {email} trên {serial}!", serial)
    finally:
        with BUSY_LOCK:
            if serial:
                BUSY_SERIALS.discard(serial)
            if clean:
                ACTIVE_EMAILS.discard(clean)


def run_emulator_auto_queue(target_creds, target_serials=None, workers: int = 2, run_trials: bool = False):
    AUTO_FLOW_STOP.clear()
    deduped = []
    seen = set()
    with BUSY_LOCK:
        for email, pw, secret in target_creds:
            clean = _norm_email(email)
            if not clean or clean in seen or clean in ACTIVE_EMAILS:
                continue
            seen.add(clean)
            ACTIVE_EMAILS.add(clean)
            deduped.append((email, pw, secret))

    if not deduped:
        add_log("[!] Không có Gmail mới nào để chạy (hoặc các Gmail này đang chạy rồi).", "Queue")
        return

    total = len(deduped)
    workers = max(1, min(int(workers or total), 5, total))
    add_log(f"[*] Bắt đầu {workers} luồng độc lập cho {total} Gmail (1 máy = 1 Gmail, không lẫn nhau)...", "Queue")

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
                add_log(f"[*] [Luồng {wid}] Xử lý {email}...", "Queue")
                run_emulator_auto_flow("", email, pw, secret, idx=idx, run_trials=run_trials)
            finally:
                q.task_done()

    threads = [threading.Thread(target=_worker, args=(w + 1,), daemon=True) for w in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    add_log("[OK] Đã xong toàn bộ hàng đợi.", "Queue")


def run_pro_trials_one(serial: str, frida_port: int, scan_only: bool):
    if not ensure_adb_root(serial):
        add_log(f"[X] Cổng {serial} không online — hãy Mở cổng hoặc bấm Làm mới.", serial)
        return
    # Đảm bảo Play Store & Google One đã mở sẵn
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
    add_log(f"Chạy song song (frida-port={frida_port})...", serial)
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
    for line in proc.stdout:
        add_log(line.rstrip(), serial)
    rc = proc.wait()
    add_log(f"Kết thúc (exit={rc})", serial)


def run_pro_trials_parallel(serials, scan_only: bool):
    def _worker(pair):
        idx, serial = pair
        run_pro_trials_one(serial, 27042 + idx, scan_only)

    with ThreadPoolExecutor(max_workers=max(1, len(serials))) as ex:
        list(ex.map(_worker, enumerate(serials)))


def fix_and_retry_one(serial: str, frida_port: int):
    if not ensure_adb_root(serial):
        add_log(f"[X] Cổng {serial} không online — hãy Mở cổng hoặc bấm Làm mới.", serial)
        return
    add_log("Đang xóa cache CH Play & Google One rồi chạy lại...", serial)
    run_adb("shell", "am", "force-stop", "com.android.vending", serial=serial, timeout=10)
    r1 = run_adb("shell", "pm", "clear", "com.android.vending", serial=serial, timeout=15).stdout.strip()
    run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=serial, timeout=10)
    r2 = run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=serial, timeout=15).stdout.strip()
    add_log(f"Clear cache: Play={r1}, One={r2}", serial)
    time.sleep(1.0)
    run_pro_trials_one(serial, frida_port, scan_only=False)


def fix_and_retry_parallel(serials):
    def _worker(pair):
        idx, serial = pair
        fix_and_retry_one(serial, 27042 + idx)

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
    --surface: #0f1624;
    --surface-2: #151e30;
    --border: rgba(148,163,184,0.14);
    --border-hi: rgba(59,130,246,0.45);
    --text: #f1f5f9;
    --muted: #8b9bb4;
    --accent: #3b82f6;
    --accent-2: #6366f1;
    --green: #10b981;
    --red: #ef4444;
    --amber: #f59e0b;
    --cyan: #38bdf8;
    --mono: ui-monospace, SFMono-Regular, "JetBrains Mono", Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    min-height: 100vh;
    background:
      radial-gradient(900px 420px at 10% -10%, rgba(59,130,246,0.16), transparent 60%),
      radial-gradient(700px 380px at 95% 0%, rgba(139,92,246,0.14), transparent 55%),
      var(--bg);
    color: var(--text);
    font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
    padding: 20px 22px 32px;
  }
  .shell { max-width: 1320px; margin: 0 auto; display: grid; gap: 16px; }

  /* Header */
  .topbar {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    background: linear-gradient(135deg, rgba(21,30,48,0.92), rgba(15,22,36,0.92));
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px 20px;
    backdrop-filter: blur(12px);
    box-shadow: 0 10px 30px rgba(0,0,0,0.35);
  }
  .brand { display: flex; align-items: center; gap: 14px; }
  .logo {
    width: 42px; height: 42px; border-radius: 12px;
    background: linear-gradient(135deg, #3b82f6, #8b5cf6);
    display: grid; place-items: center; font-weight: 800; font-size: 18px; color: #fff;
    box-shadow: 0 6px 20px rgba(99,102,241,0.38);
  }
  .brand h1 { margin: 0; font-size: 18px; font-weight: 700; letter-spacing: -0.01em; }
  .brand p { margin: 2px 0 0; font-size: 12.5px; color: var(--muted); }
  .stats { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  .pill {
    display: inline-flex; align-items: center; gap: 7px;
    background: rgba(7,11,20,0.7); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 999px; font-size: 12.5px; color: var(--muted);
  }
  .pill b { color: var(--text); }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 0 3px rgba(16,185,129,0.2); animation: pulse 2s infinite; }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.45; } }

  /* 2-column main layout */
  .grid { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(360px, 0.95fr); gap: 16px; align-items: start; }
  @media (max-width: 1020px) { .grid { grid-template-columns: 1fr; } }
  .col { display: grid; gap: 12px; }

  /* Cards */
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 16px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.24);
  }
  .card-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .card-title {
    display: flex; align-items: center; gap: 8px;
    font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: #cbd5e1;
  }
  .step-badge {
    width: 22px; height: 22px; border-radius: 7px; display: grid; place-items: center;
    background: rgba(59,130,246,0.16); color: #60a5fa; font-size: 12px; font-weight: 700;
  }

  /* Buttons */
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  button {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    border: 1px solid transparent; border-radius: 10px;
    padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
    color: #fff; background: linear-gradient(180deg, #3b82f6, #2563eb);
    transition: transform .08s ease, filter .15s ease, box-shadow .15s ease, border-color .15s ease;
    box-shadow: 0 2px 8px rgba(37,99,235,0.25);
  }
  button:hover { filter: brightness(1.08); transform: translateY(-1px); }
  button:active { transform: translateY(0); }
  button.sm { padding: 6px 11px; font-size: 12px; border-radius: 8px; }
  button.green { background: linear-gradient(180deg, #10b981, #059669); box-shadow: 0 4px 14px rgba(16,185,129,0.28); }
  button.purple { background: linear-gradient(180deg, #8b5cf6, #7c3aed); box-shadow: 0 4px 14px rgba(139,92,246,0.28); }
  button.amber { background: linear-gradient(180deg, #f59e0b, #d97706); color: #0b0f19; box-shadow: 0 4px 14px rgba(245,158,11,0.24); }
  button.red { background: linear-gradient(180deg, #ef4444, #dc2626); box-shadow: 0 4px 14px rgba(239,68,68,0.24); }
  button.ghost {
    background: var(--surface-2); color: #cbd5e1; border-color: var(--border); box-shadow: none;
  }
  button.ghost:hover { border-color: rgba(148,163,184,0.35); color: #fff; }
  button.hero { padding: 12px 18px; font-size: 14px; border-radius: 12px; }

  /* Device list */
  .dev-list { display: grid; gap: 8px; }
  .dev-item {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    background: rgba(7,11,20,0.65); border: 1px solid var(--border);
    border-radius: 12px; padding: 10px 13px; cursor: pointer;
    transition: border-color .15s ease, background .15s ease;
  }
  .dev-item:hover { border-color: rgba(148,163,184,0.3); background: rgba(21,30,48,0.75); }
  .dev-item.active { border-color: var(--border-hi); background: rgba(59,130,246,0.08); }
  .dev-left { display: flex; align-items: center; gap: 10px; }
  .dev-item input[type=checkbox] { width: 17px; height: 17px; accent-color: var(--accent); cursor: pointer; }
  .serial { font-family: var(--mono); font-size: 13px; font-weight: 700; color: #fff; }
  .chip {
    font-size: 11.5px; padding: 3px 8px; border-radius: 6px;
    background: rgba(148,163,184,0.12); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.14);
  }
  .chip.acc { background: rgba(56,189,248,0.12); color: #38bdf8; border-color: rgba(56,189,248,0.25); font-weight: 600; }
  .chip.empty { color: var(--muted); }

  /* Inputs & TOTP */
  textarea {
    width: 100%; min-height: 76px;
    background: rgba(7,11,20,0.8); color: #f8fafc;
    border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 12px; font-size: 12.5px; font-family: var(--mono); line-height: 1.5;
    resize: vertical; outline: none; transition: border-color .15s ease, box-shadow .15s ease;
  }
  textarea:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(59,130,246,0.18); }
  .totp-box {
    display: inline-flex; align-items: center; gap: 8px;
    background: rgba(7,11,20,0.85); border: 1px solid rgba(16,185,129,0.3);
    border-radius: 10px; padding: 6px 12px; cursor: pointer;
  }
  .totp-code { font-family: var(--mono); font-size: 17px; font-weight: 800; letter-spacing: 2px; color: #34d399; }
  .totp-rem { font-size: 11.5px; color: var(--muted); font-family: var(--mono); }

  /* Action grid */
  .action-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 8px; }
  .action-grid button { width: 100%; padding: 8px 10px; font-size: 12.5px; }

  /* Console terminal */
  .console-card { position: sticky; top: 18px; display: flex; flex-direction: column; height: calc(100vh - 125px); min-height: 520px; }
  .terminal {
    flex: 1; background: #04070f; border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; overflow: auto; font-family: var(--mono); font-size: 12px; line-height: 1.55;
  }
  .log-line { white-space: pre-wrap; word-break: break-word; padding: 1px 0; color: #cbd5e1; }
  .log-ok { color: #34d399; }
  .log-err { color: #f87171; }
  .log-warn { color: #fbbf24; }
  .log-info { color: #60a5fa; }
  .log-ts { color: #475569; margin-right: 4px; }

  /* Toast */
  .toast {
    position: fixed; right: 22px; bottom: 22px; z-index: 99;
    background: #1e293b; color: #f8fafc; border: 1px solid rgba(59,130,246,0.45);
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
        <p>Điều khiển giả lập MuMu song song • Tạo máy Android 12 sạch • Tự bật ADB Root</p>
      </div>
    </div>
    <div class="stats">
      <span class="pill"><span class="dot"></span> Server Online</span>
      <span class="pill">Cổng chạy: <b id="statOnline">0</b></span>
      <span class="pill">Đang chọn: <b id="statSelected">0</b></span>
      <span class="pill">Hàng chờ: <b id="statCreds">0</b></span>
    </div>
  </header>

  <main class="grid">
    <div class="col">
      <!-- 1. Devices & Environment -->
      <section class="card">
        <div class="card-head">
          <div class="card-title"><span class="step-badge">1</span> Thiết bị & Môi trường Android 12</div>
          <div class="row">
            <button class="sm ghost" onclick="selectAll(true)">Chọn tất cả</button>
            <button class="sm ghost" onclick="selectAll(false)">Bỏ chọn</button>
            <button class="sm" onclick="refreshDevices()">↻ Làm mới</button>
          </div>
        </div>
        <div class="row" style="margin-bottom:12px;">
          <button class="purple" onclick="createAndroid12()">＋ Tạo máy Android 12 mới (ROOT + One)</button>
          <button class="amber" onclick="rotateAndroid12()">🔄 Đổi máy mới (Xóa cũ → Tạo A12 mới)</button>
          <button class="ghost" onclick="shutdownSelected()">⏹ Đóng cổng đã chọn</button>
          <button class="red" onclick="deleteSelected()">🗑 Xóa máy đã chọn</button>
        </div>
        <div id="devList" class="dev-list">
          <div style="color:var(--muted);font-size:13px;">Đang quét thiết bị ADB...</div>
        </div>
      </section>

      <!-- 2. Flow 1: Login -->
      <section class="card">
        <div class="card-head">
          <div class="card-title"><span class="step-badge">2</span> Quy trình 1: Đăng nhập Google</div>
          <span style="font-size:12px;color:var(--muted);">Dán 1 hoặc nhiều dòng: <code>email|matkhau|2fa</code></span>
        </div>
        <div style="margin-bottom:10px;">
          <textarea id="creds" oninput="updateCredCount()" placeholder="Tự lấy máy trống rảnh hoặc tự tạo A12 mới (ROOT + Google One) nếu máy cũ đang bận/đã có mail&#10;vd: abc@gmail.com|MatKhau123|xxxx xxxx xxxx ..."></textarea>
        </div>
        <div class="row" style="margin-bottom:10px;">
          <button class="purple" onclick="runEmulatorAutoFlow(false, false)">⚡ Quy trình 1: Đăng nhập</button>
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:#cbd5e1;background:rgba(7,11,20,0.8);border:1px solid var(--border);border-radius:10px;padding:6px 10px;">
            Luồng:
            <input type="number" id="autoWorkers" value="2" min="1" max="5" style="width:40px;background:transparent;color:#38bdf8;border:none;font-family:var(--mono);font-weight:700;font-size:13px;outline:none;text-align:center;">
          </label>
          <button class="green" onclick="runEmulatorAutoFlow(true, false)">▶ Đăng nhập 1 Gmail đầu</button>
          <button class="red sm" onclick="stopAutoFlow()">⏹ Dừng</button>
        </div>
        <div class="row">
          <button class="ghost sm" onclick="doAction('/api/fill_totp', null, 'Đang điền mã 2FA...')">🔑 Điền 2FA vào ô hiện tại</button>
          <button class="ghost sm" onclick="getTotp()">Lấy mã 2FA</button>
          <div class="totp-box" onclick="getTotp()" title="Bấm để lấy & copy mã 2FA">
            <span class="totp-code" id="totp">------</span>
            <span class="totp-rem" id="totpRem"></span>
          </div>
        </div>
      </section>

      <!-- 3. Flow 2: Payment Popup -->
      <section class="card">
        <div class="card-head">
          <div class="card-title"><span class="step-badge">3</span> Quy trình 2: Mở Pop Thanh Toán (Google AI Pro Trial)</div>
          <span style="font-size:12px;color:var(--muted);">Chạy song song độc lập từng cổng (mỗi cổng 1 frida-port riêng)</span>
        </div>
        <div class="row">
          <button class="green hero" style="flex:1;" onclick="doAction('/api/run_trials', {scan:false}, 'Đang chạy Quy trình 2 (Mở Pop thanh toán)...')">▶ Quy trình 2: Mở Pop Thanh Toán</button>
          <button class="amber hero" style="flex:1;" onclick="doAction('/api/fix_and_retry', null, 'Đang xóa cache Play/One & chạy lại...')">🛠 Fix lỗi (Xóa cache &amp; Chạy lại)</button>
          <button class="ghost hero" style="flex:1;" onclick="doAction('/api/run_trials', {scan:true}, 'Đang quét SKU (--scan)...')">🔍 Chỉ quét SKU (--scan)</button>
        </div>
      </section>

      <!-- 4. Clean & Tools -->
      <section class="card">
        <div class="card-head">
          <div class="card-title"><span class="step-badge">4</span> Dọn dẹp & Tiện ích nhanh (Song song)</div>
        </div>
        <div class="action-grid">
          <button class="red" onclick="doAction('/api/clean_all', null, 'Đang dọn sạch tất cả...')">🧹 Dọn sạch TẤT CẢ</button>
          <button class="amber" onclick="doAction('/api/remove_account', null, 'Đang gỡ tài khoản Google...')">👤 Gỡ TK Google</button>
          <button class="ghost" onclick="doAction('/api/clear_play', null, 'Đang xóa dữ liệu Play Store...')">Xóa DL Play Store</button>
          <button class="ghost" onclick="doAction('/api/clear_one', null, 'Đang xóa dữ liệu Google One...')">Xóa DL Google One</button>
          <button class="ghost" onclick="doAction('/api/open_payments', null, 'Đang mở Hồ sơ thanh toán...')">💳 Mở Hồ sơ thanh toán</button>
          <button class="ghost" onclick="doAction('/api/open_accounts', null, 'Đang mở Settings → Tài khoản...')">⚙ Mở Settings → TK</button>
          <button class="ghost" onclick="doAction('/api/install_backup', null, 'Đang cài lại APK Backup...')">📦 Cài lại APK Backup</button>
        </div>
      </section>
    </div>

    <!-- Right column: Sticky live terminal -->
    <aside class="card console-card">
      <div class="card-head">
        <div class="card-title">💻 Nhật ký hoạt động trực tiếp</div>
        <div class="row">
          <button class="sm ghost" onclick="copyLogs()">Copy</button>
          <button class="sm ghost" onclick="clearLogs()">Xóa log</button>
        </div>
      </div>
      <div id="logs" class="terminal"></div>
    </aside>
  </main>
</div>

<div id="toast" class="toast"></div>

<script>
let checkedSet = new Set();
let rawLogs = [];
let toastTimer = null;

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}

async function api(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify(body || {})
  });
  return r.json();
}

function getSelectedSerials() {
  return Array.from(document.querySelectorAll('.dev-chk:checked')).map(el => el.value);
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
  const wEl = document.getElementById('autoWorkers');
  if (wEl && cnt > 0) {
    wEl.value = Math.min(5, cnt);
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
  const prev = getSelectedSerials();
  if (prev.length) checkedSet = new Set(prev);
  const d = await api('/api/devices', {});
  const box = document.getElementById('devList');
  box.innerHTML = '';
  const items = d.items || [];
  if (!items.length) {
    box.innerHTML = '<div style="color:var(--muted);font-size:13px;padding:8px 2px;">Không có giả lập nào đang chạy. Bấm <b>＋ Tạo máy Android 12 mới</b> để khởi tạo.</div>';
    updateStats();
    return;
  }
  items.forEach((it, idx) => {
    const isChecked = checkedSet.size ? checkedSet.has(it.serial) : (it.started && idx === 0);
    if (isChecked) checkedSet.add(it.serial);
    const hasAcc = it.accounts && it.accounts.length > 0;
    const accHtml = hasAcc
      ? `<span class="chip acc">${escHtml(it.accounts.join(', '))}</span>`
      : `<span class="chip empty">${it.started ? 'Chưa đăng nhập' : 'Đang tắt'}</span>`;
    const statusDot = it.started
      ? `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#10b981;box-shadow:0 0 8px #10b981;"></span>`
      : `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;"></span>`;
    const tabMeta = it.index !== '' ? `Tab ${it.index} • A${it.android || '12'}` : (it.name || 'ADB');
    const portLabel = it.port ? `Cổng ${it.port}` : it.serial;
    const toggleBtn = it.started
      ? `<button class="sm ghost" onclick="event.preventDefault();event.stopPropagation();shutdownPort('${it.index}','${it.serial}')">⏹ Đóng cổng</button>
         <button class="sm green" onclick="event.preventDefault();event.stopPropagation();runTrialPort('${it.serial}')">▶ Trial</button>`
      : `<button class="sm purple" onclick="event.preventDefault();event.stopPropagation();launchPort('${it.index}','${it.serial}')">▶ Mở cổng</button>`;
    const delBtn = `<button class="sm red" onclick="event.preventDefault();event.stopPropagation();deletePort('${it.index}','${it.serial}')">🗑 Xóa</button>`;

    const row = document.createElement('label');
    row.className = 'dev-item' + (isChecked ? ' active' : '');
    if (!it.started) row.style.opacity = '0.78';
    row.innerHTML = `
      <div class="dev-left" style="flex-wrap:wrap;">
        <input type="checkbox" class="dev-chk" data-started="${it.started ? '1' : '0'}" value="${it.serial}" ${isChecked ? 'checked' : ''}>
        ${statusDot}
        <span class="serial">${escHtml(portLabel)}</span>
        <span class="chip">${escHtml(tabMeta)}</span>
        ${accHtml}
      </div>
      <div class="row" style="gap:6px;">
        ${toggleBtn}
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
}

async function launchPort(index, serial) {
  showToast('Đang mở cổng ' + (index !== '' ? ('Tab ' + index) : serial) + '...');
  await api('/api/launch_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 8000);
}

async function shutdownPort(index, serial) {
  showToast('Đang đóng cổng ' + (index !== '' ? ('Tab ' + index) : serial) + '...');
  await api('/api/shutdown_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 3000);
}

async function shutdownSelected() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn cổng cần đóng.'); return; }
  showToast('Đang đóng các cổng đã chọn...');
  await api('/api/shutdown_mumu', {serials});
  setTimeout(refreshDevices, 3000);
}

async function runTrialPort(serial) {
  showToast('Đang chạy Trial trên cổng ' + serial + '...');
  await api('/api/run_trials', {serials: [serial], scan: false});
}

async function deletePort(index, serial) {
  if (!confirm('Xóa vĩnh viễn tab giả lập ' + (index !== '' ? ('Tab ' + index + ' (' + serial + ')') : serial) + '?')) return;
  showToast('Đang xóa...');
  await api('/api/delete_mumu', {indices: index !== '' ? [index] : [], serials: [serial]});
  setTimeout(refreshDevices, 3000);
}

async function createAndroid12() {
  showToast('Đang tạo tab Android 12 mới (ROOT + Google One)...');
  await api('/api/create_a12', {});
  setTimeout(refreshDevices, 12000);
}

async function rotateAndroid12() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn máy cũ cần thay thế.'); return; }
  if (!confirm('Xóa máy cũ (' + serials.join(', ') + ') và tạo máy Android 12 mới sạch?')) return;
  showToast('Đang xóa máy cũ & tạo máy Android 12 mới...');
  await api('/api/rotate_a12', {serials});
  setTimeout(refreshDevices, 15000);
}

async function deleteSelected() {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn máy cần xóa.'); return; }
  if (!confirm('Xóa vĩnh viễn tab giả lập: ' + serials.join(', ') + '?')) return;
  showToast('Đang xóa tab giả lập...');
  await api('/api/delete_mumu', {serials});
  setTimeout(refreshDevices, 3000);
}

async function doAction(path, extra, toastMsg) {
  const serials = getSelectedSerials();
  if (!serials.length) { showToast('Hãy tích chọn ít nhất 1 giả lập.'); return; }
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
    showToast('Đã xong & xóa dòng: ' + target);
  }
}

async function runEmulatorAutoFlow(single, runTrials) {
  const creds = document.getElementById('creds').value.trim();
  if (!creds) {
    showToast('Hãy dán ít nhất 1 dòng email|matkhau|2fa.');
    return;
  }
  const serials = getSelectedSerials();
  const workers = single ? 1 : (parseInt(document.getElementById('autoWorkers').value, 10) || 2);
  showToast(single
    ? 'Đang chạy Quy trình 1: Đăng nhập Gmail đầu...'
    : ('Đang chạy Quy trình 1 (' + workers + ' luồng)...'));
  await api('/api/auto_emulator_flow', {creds, serials, single: !!single, workers, run_trials: !!runTrials});
  setTimeout(refreshDevices, 5000);
}

async function stopAutoFlow() {
  await api('/api/stop_auto_flow', {});
  showToast('Đã gửi lệnh dừng hàng đợi sau máy hiện tại.');
}

async function clearLogs() {
  await api('/api/clear_logs', {});
  rawLogs = [];
  document.getElementById('logs').innerHTML = '';
}

function copyLogs() {
  navigator.clipboard?.writeText(rawLogs.join('\\n')).then(() => showToast('Đã copy toàn bộ log'));
}

function escHtml(s) {
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function renderLogs(lines) {
  const el = document.getElementById('logs');
  const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 28;
  el.innerHTML = lines.map(ln => {
    let cls = 'log-line';
    if (ln.includes('[OK]') || ln.includes('✅')) cls += ' log-ok';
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
      renderLogs(lines);
    }
    (d.finished_emails || []).forEach(ev => {
      if (ev.id > lastFinishedId) {
        lastFinishedId = ev.id;
        removeFinishedEmailFromCreds(ev.email);
      }
    });
  } catch(e) {}
}

refreshDevices();
setInterval(pollLogs, 1000);
</script>
</body>
</html>
"""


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
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/":
            data = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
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
            add_log("[!] Đã nhận lệnh dừng hàng đợi (sẽ dừng sau Gmail đang chạy).", "Queue")
            self._send_json({"ok": True})
            return

        def run_parallel(fn_per_device):
            def _runner():
                with ThreadPoolExecutor(max_workers=max(1, len(serials))) as ex:
                    list(ex.map(fn_per_device, enumerate(serials)))
            threading.Thread(target=_runner, daemon=True).start()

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
            threading.Thread(target=_del_mumu, daemon=True).start()
        elif p == "/api/login":
            if not creds:
                add_log("[!] Chưa nhập tài khoản (email|matkhau|2fa).")
            else:
                def _login_i(pair):
                    idx, s = pair
                    email, pw, secret = creds[idx] if idx < len(creds) else creds[0]
                    if email and pw:
                        do_login(s, email, pw, secret)
                run_parallel(_login_i)
        elif p == "/api/fill_totp":
            def _totp_i(pair):
                idx, s = pair
                secret = (creds[idx][2] if idx < len(creds) else (creds[0][2] if creds else ""))
                fill_totp(s, secret)
            run_parallel(_totp_i)
        elif p == "/api/clear_play":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "force-stop", "com.android.vending", serial=pair[1]), add_log("Play Store: " + run_adb("shell", "pm", "clear", "com.android.vending", serial=pair[1]).stdout.strip(), pair[1])))
        elif p == "/api/clear_one":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=pair[1]), add_log("Google One: " + run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=pair[1]).stdout.strip(), pair[1])))
        elif p == "/api/remove_account":
            def _rm_i(pair):
                _, s = pair
                ensure_connected(s)
                remove_accounts_flow(s)
                with BUSY_LOCK:
                    PENDING_SERIAL_EMAIL.pop(s, None)
                add_log("[OK] Đã gỡ tài khoản.", s)
            run_parallel(_rm_i)
        elif p == "/api/clean_all":
            def _clean_i(pair):
                _, s = pair
                ensure_connected(s)
                run_adb("shell", "am", "force-stop", "com.android.vending", serial=s)
                add_log("Play Store: " + run_adb("shell", "pm", "clear", "com.android.vending", serial=s).stdout.strip(), s)
                run_adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=s)
                add_log("Google One: " + run_adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=s).stdout.strip(), s)
                remove_accounts_flow(s)
                with BUSY_LOCK:
                    PENDING_SERIAL_EMAIL.pop(s, None)
                add_log("[OK] Đã dọn sạch tất cả.", s)
            run_parallel(_clean_i)
        elif p == "/api/open_accounts":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "start", "-a", "android.settings.SYNC_SETTINGS", "--activity-clear-top", serial=pair[1]), add_log("Đã mở Settings → Tài khoản.", pair[1])))
        elif p == "/api/open_payments":
            run_parallel(lambda pair: (ensure_connected(pair[1]), run_adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", "https://payments.google.com/payments/home#settings", serial=pair[1]), add_log("Đã mở Hồ sơ thanh toán.", pair[1])))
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
            run_parallel(_inst_i)
        elif p == "/api/run_trials":
            threading.Thread(target=run_pro_trials_parallel, args=(serials, bool(body.get("scan"))), daemon=True).start()
        elif p == "/api/fix_and_retry":
            threading.Thread(target=fix_and_retry_parallel, args=(serials,), daemon=True).start()

        self._send_json({"ok": True})


if __name__ == "__main__":
    add_log(f"[OK] Web UI sẵn sàng tại http://127.0.0.1:{PORT}")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()
