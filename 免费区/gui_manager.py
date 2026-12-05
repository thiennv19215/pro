# -*- coding: utf-8 -*-
"""
Giao diện quản lý giả lập & Google AI Pro Trial Stacking
"""

import base64
import hashlib
import hmac
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import xml.etree.ElementTree as ET


HERE = os.path.dirname(os.path.abspath(__file__))
MUMU_ADB = r"C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe"
COMMON_PORTS = ("16416", "7555", "16384", "16448", "62001", "21503")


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


def generate_totp(secret: str) -> str:
    clean = re.sub(r"\s+", "", secret).upper()
    if not clean:
        return ""
    # Pad base32 if needed
    pad = (-len(clean)) % 8
    clean += "=" * pad
    key = base64.b32decode(clean)
    msg = struct.pack(">Q", int(time.time() // 30))
    h = hmac.new(key, msg, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


class ProTrialGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Quản lý Google AI Pro Trial & Giả lập")
        self.geometry("820x720")
        self.minsize(760, 650)

        self.adb_exe = find_adb()
        self.serial_var = tk.StringVar(value="127.0.0.1:16416")
        self.account_status_var = tk.StringVar(value="Chưa kiểm tra")
        self.cred_var = tk.StringVar()
        self.totp_display_var = tk.StringVar(value="------")

        self._build_ui()
        self.after(200, self.refresh_devices)

    # ------------------------------------------------------------------
    # UI Layout
    # ------------------------------------------------------------------
    def _build_ui(self):
        pad = {"padx": 10, "pady": 6}

        # 1. Device frame
        dev_frame = ttk.LabelFrame(self, text="1. Thiết bị giả lập (ADB)")
        dev_frame.pack(fill="x", **pad)

        ttk.Label(dev_frame, text="Serial:").grid(row=0, column=0, padx=6, pady=6, sticky="w")
        self.device_combo = ttk.Combobox(dev_frame, textvariable=self.serial_var, width=28)
        self.device_combo.grid(row=0, column=1, padx=6, pady=6, sticky="w")

        ttk.Button(dev_frame, text="Làm mới thiết bị", command=self.refresh_devices).grid(
            row=0, column=2, padx=4, pady=6
        )
        ttk.Button(dev_frame, text="Kiểm tra TK hiện tại", command=self.check_accounts).grid(
            row=0, column=3, padx=4, pady=6
        )

        ttk.Label(dev_frame, text="Tài khoản trên máy:").grid(row=1, column=0, padx=6, pady=4, sticky="w")
        ttk.Label(dev_frame, textvariable=self.account_status_var, foreground="#0b5394").grid(
            row=1, column=1, columnspan=3, padx=6, pady=4, sticky="w"
        )

        # 2. Login frame
        login_frame = ttk.LabelFrame(
            self, text="2. Đăng nhập Google (dán dạng: email|matkhau|2fa_secret hoặc email|matkhau)"
        )
        login_frame.pack(fill="x", **pad)

        self.cred_entry = ttk.Entry(login_frame, textvariable=self.cred_var, width=78)
        self.cred_entry.grid(row=0, column=0, columnspan=4, padx=6, pady=6, sticky="ew")
        login_frame.columnconfigure(0, weight=1)

        ttk.Button(login_frame, text="Đăng nhập tự động", command=self.start_login).grid(
            row=1, column=0, padx=6, pady=4, sticky="w"
        )
        ttk.Button(login_frame, text="Điền mã 2FA vào ô hiện tại", command=self.fill_totp_only).grid(
            row=1, column=1, padx=4, pady=4, sticky="w"
        )
        ttk.Button(login_frame, text="Lấy mã 2FA (TOTP)", command=self.show_totp).grid(
            row=1, column=2, padx=4, pady=4, sticky="w"
        )
        ttk.Label(login_frame, textvariable=self.totp_display_var, font=("Consolas", 12, "bold")).grid(
            row=1, column=3, padx=8, pady=4, sticky="w"
        )

        # 3. Clean & Account actions
        clean_frame = ttk.LabelFrame(self, text="3. Dọn dẹp & Tài khoản")
        clean_frame.pack(fill="x", **pad)

        ttk.Button(clean_frame, text="Xóa DL Play Store", command=self.clear_play).grid(
            row=0, column=0, padx=5, pady=6
        )
        ttk.Button(clean_frame, text="Xóa DL Google One", command=self.clear_one).grid(
            row=0, column=1, padx=5, pady=6
        )
        ttk.Button(clean_frame, text="Gỡ TK Google khỏi máy", command=self.remove_google_account).grid(
            row=0, column=2, padx=5, pady=6
        )
        ttk.Button(
            clean_frame,
            text="Dọn sạch TẤT CẢ (Play + One + Gỡ TK)",
            command=self.clean_all,
        ).grid(row=0, column=3, padx=5, pady=6)

        ttk.Button(clean_frame, text="Mở Settings → Tài khoản", command=self.open_accounts_settings).grid(
            row=1, column=0, padx=5, pady=4
        )
        ttk.Button(clean_frame, text="Mở Hồ sơ thanh toán", command=self.open_payments_profile).grid(
            row=1, column=1, padx=5, pady=4
        )
        ttk.Button(clean_frame, text="Cài lại APK Backup", command=self.install_backup_apks).grid(
            row=1, column=2, padx=5, pady=4
        )

        # 4. Pro Trials actions
        trial_frame = ttk.LabelFrame(self, text="4. Quét & Mở thanh toán Google AI Pro Trial")
        trial_frame.pack(fill="x", **pad)

        ttk.Button(
            trial_frame,
            text="▶ Quét & Mở thanh toán (pro_trials.py)",
            command=lambda: self.run_pro_trials(scan_only=False),
        ).pack(side="left", padx=8, pady=8)
        ttk.Button(
            trial_frame,
            text="Chỉ quét SKU (--scan)",
            command=lambda: self.run_pro_trials(scan_only=True),
        ).pack(side="left", padx=8, pady=8)

        # 5. Log output
        log_frame = ttk.LabelFrame(self, text="Nhật ký hoạt động")
        log_frame.pack(fill="both", expand=True, **pad)

        self.log_box = scrolledtext.ScrolledText(log_frame, height=18, font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=6, pady=6)

        ttk.Button(log_frame, text="Xóa log", command=lambda: self.log_box.delete("1.0", tk.END)).pack(
            anchor="e", padx=6, pady=(0, 6)
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def log(self, msg: str):
        def _append():
            self.log_box.insert(tk.END, msg.rstrip() + "\n")
            self.log_box.see(tk.END)

        self.after(0, _append)

    def run_bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def adb(self, *args, serial=None, timeout=20):
        cmd = [self.adb_exe]
        if serial:
            cmd += ["-s", serial]
        cmd += list(args)
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )

    def ensure_connected(self, serial: str):
        if ":" in serial:
            self.adb("connect", serial, timeout=8)

    def dump_ui_nodes(self, serial: str):
        self.adb("shell", "uiautomator", "dump", "/sdcard/ui.xml", serial=serial, timeout=15)
        tmp = os.path.join(tempfile.gettempdir(), "pro_trial_ui.xml")
        self.adb("pull", "/sdcard/ui.xml", tmp, serial=serial, timeout=15)
        if not os.path.exists(tmp):
            return []
        tree = ET.parse(tmp)
        return list(tree.getroot().iter("node"))

    @staticmethod
    def center_of(bounds: str):
        m = re.findall(r"\d+", bounds or "")
        if len(m) != 4:
            return None
        x1, y1, x2, y2 = map(int, m)
        return (x1 + x2) // 2, (y1 + y2) // 2

    def tap_text(self, serial: str, text_match: str, exact=False):
        nodes = self.dump_ui_nodes(serial)
        for n in nodes:
            t = n.attrib.get("text", "")
            if (exact and t == text_match) or (not exact and text_match.lower() in t.lower()):
                pt = self.center_of(n.attrib.get("bounds", ""))
                if pt:
                    self.adb("shell", "input", "tap", str(pt[0]), str(pt[1]), serial=serial)
                    return True
        return False

    # ------------------------------------------------------------------
    # Device & Account
    # ------------------------------------------------------------------
    def refresh_devices(self):
        def _work():
            self.log("[*] Đang tìm thiết bị ADB...")
            for port in COMMON_PORTS:
                try:
                    self.adb("connect", f"127.0.0.1:{port}", timeout=4)
                except Exception:
                    pass
            res = self.adb("devices", timeout=10)
            devs = []
            for line in res.stdout.splitlines()[1:]:
                if "\tdevice" in line:
                    devs.append(line.split("\t")[0].strip())
            self.after(0, lambda: self.device_combo.configure(values=devs))
            if devs and self.serial_var.get() not in devs:
                self.after(0, lambda: self.serial_var.set(devs[0]))
            self.log(f"[OK] Thiết bị online: {devs or 'Không có'}")
            if devs:
                self.check_accounts()

        self.run_bg(_work)

    def check_accounts(self):
        serial = self.serial_var.get().strip()
        if not serial:
            return

        def _work():
            self.ensure_connected(serial)
            res = self.adb("shell", "dumpsys", "account", serial=serial, timeout=15)
            accs = re.findall(r"Account \{name=([^,]+), type=com\.google\}", res.stdout)
            label = ", ".join(accs) if accs else "(Trống — chưa đăng nhập)"
            self.after(0, lambda: self.account_status_var.set(label))
            self.log(f"[*] Tài khoản Google trên {serial}: {label}")

        self.run_bg(_work)

    # ------------------------------------------------------------------
    # Login & 2FA
    # ------------------------------------------------------------------
    def parse_creds(self):
        raw = self.cred_var.get().strip()
        parts = [p.strip() for p in raw.split("|")]
        email = parts[0] if len(parts) >= 1 else ""
        password = parts[1] if len(parts) >= 2 else ""
        secret = parts[2] if len(parts) >= 3 else ""
        return email, password, secret

    def show_totp(self):
        _, _, secret = self.parse_creds()
        if not secret:
            messagebox.showwarning("Thiếu 2FA", "Chưa có mã bí mật 2FA ở phần thứ 3 (email|pass|2fa).")
            return
        try:
            code = generate_totp(secret)
            self.totp_display_var.set(code)
            self.clipboard_clear()
            self.clipboard_append(code)
            self.log(f"[2FA] Mã hiện tại: {code} (đã copy vào clipboard)")
        except Exception as e:
            messagebox.showerror("Lỗi 2FA", f"Không tạo được mã TOTP: {e}")

    def fill_totp_only(self):
        serial = self.serial_var.get().strip()
        _, _, secret = self.parse_creds()
        if not serial or not secret:
            messagebox.showwarning("Thiếu thông tin", "Cần chọn Serial và nhập 2FA secret (email|pass|2fa).")
            return

        def _work():
            self.ensure_connected(serial)
            code = generate_totp(secret)
            self.after(0, lambda: self.totp_display_var.set(code))
            self.log(f"[2FA] Nhập mã {code} vào màn hình hiện tại...")
            nodes = self.dump_ui_nodes(serial)
            edit_pt = None
            next_pt = None
            for n in nodes:
                cls = n.attrib.get("class", "")
                txt = n.attrib.get("text", "")
                if "EditText" in cls and not edit_pt:
                    edit_pt = self.center_of(n.attrib.get("bounds", ""))
                if "Button" in cls and txt.strip().lower() == "next":
                    next_pt = self.center_of(n.attrib.get("bounds", ""))
            if edit_pt:
                self.adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
                time.sleep(0.4)
                self.adb("shell", "input", "text", code, serial=serial)
                time.sleep(0.4)
                if next_pt:
                    self.adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
                self.log("[OK] Đã nhập mã 2FA và bấm Next.")
            else:
                self.log("[!] Không tìm thấy ô nhập mã trên màn hình.")

        self.run_bg(_work)

    def start_login(self):
        serial = self.serial_var.get().strip()
        email, password, secret = self.parse_creds()
        if not serial or not email or not password:
            messagebox.showwarning("Thiếu thông tin", "Nhập đúng định dạng: email|matkhau hoặc email|matkhau|2fa")
            return

        def _work():
            self.ensure_connected(serial)
            self.log(f"[*] Mở màn hình đăng nhập Google cho {email}...")
            self.adb(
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
            # Wait for identifierId / Sign in page
            edit_pt = None
            next_pt = None
            for _ in range(12):
                time.sleep(1.5)
                nodes = self.dump_ui_nodes(serial)
                for n in nodes:
                    if n.attrib.get("resource-id") == "identifierId" or "EditText" in n.attrib.get("class", ""):
                        edit_pt = self.center_of(n.attrib.get("bounds", ""))
                    if "Button" in n.attrib.get("class", "") and n.attrib.get("text", "").strip().lower() == "next":
                        next_pt = self.center_of(n.attrib.get("bounds", ""))
                if edit_pt and next_pt:
                    break

            if not edit_pt:
                self.log("[!] Không thấy ô nhập email. Kiểm tra màn hình giả lập.")
                return

            self.adb("shell", "input", "tap", str(edit_pt[0]), str(edit_pt[1]), serial=serial)
            time.sleep(0.4)
            self.adb("shell", "input", "text", email, serial=serial)
            time.sleep(0.4)
            self.adb("shell", "input", "tap", str(next_pt[0]), str(next_pt[1]), serial=serial)
            self.log("[*] Đã nhập email, chờ trang mật khẩu...")

            # Wait for password page
            pw_pt = None
            pw_next_pt = None
            for _ in range(10):
                time.sleep(1.5)
                nodes = self.dump_ui_nodes(serial)
                has_pw_hint = any(
                    "Show password" in n.attrib.get("text", "") or email.lower() in n.attrib.get("text", "").lower()
                    for n in nodes
                )
                if not has_pw_hint:
                    continue
                for n in nodes:
                    if "EditText" in n.attrib.get("class", ""):
                        pw_pt = self.center_of(n.attrib.get("bounds", ""))
                    if "Button" in n.attrib.get("class", "") and n.attrib.get("text", "").strip().lower() == "next":
                        pw_next_pt = self.center_of(n.attrib.get("bounds", ""))
                if pw_pt and pw_next_pt:
                    break

            if not pw_pt:
                self.log("[!] Không thấy ô nhập mật khẩu (có thể dính reCAPTCHA hoặc bước trung gian).")
                return

            self.adb("shell", "input", "tap", str(pw_pt[0]), str(pw_pt[1]), serial=serial)
            time.sleep(0.4)
            # Single-quote password for Android sh
            safe_pw = password.replace("'", "'\\''")
            self.adb("shell", f"input text '{safe_pw}'", serial=serial)
            time.sleep(0.4)
            self.adb("shell", "input", "tap", str(pw_next_pt[0]), str(pw_next_pt[1]), serial=serial)
            self.log("[*] Đã nhập mật khẩu, kiểm tra bước tiếp theo...")

            time.sleep(3.5)
            nodes = self.dump_ui_nodes(serial)
            texts = [n.attrib.get("text", "") for n in nodes if n.attrib.get("text")]
            joined = " | ".join(texts)

            if "Wrong password" in joined:
                self.log("[X] Sai mật khẩu! Vui lòng kiểm tra lại.")
                return
            if "reCAPTCHA" in joined or "not a robot" in joined:
                self.log("[!] Google yêu cầu reCAPTCHA — hãy tick xác nhận trên giả lập rồi bấm 'Điền mã 2FA vào ô hiện tại' hoặc xác nhận trên máy.")
                return
            if "Google Authenticator" in joined and secret:
                self.log("[*] Chọn xác minh qua Google Authenticator...")
                self.tap_text(serial, "Google Authenticator")
                time.sleep(2.5)
                self.fill_totp_only()
                time.sleep(3.5)
                nodes = self.dump_ui_nodes(serial)
                texts = [n.attrib.get("text", "") for n in nodes if n.attrib.get("text")]
                joined = " | ".join(texts)

            if "Check your" in joined:
                self.log("[!] Google yêu cầu xác nhận trên điện thoại (Prompt). Hãy bấm Yes trên điện thoại.")
                return

            # Auto-handle I agree / Don't turn on / MORE / ACCEPT if reached
            for _ in range(5):
                if self.tap_text(serial, "I agree", exact=True):
                    self.log("[*] Đã bấm I agree")
                    time.sleep(3.5)
                    continue
                if self.tap_text(serial, "Don't turn on", exact=True):
                    self.log("[*] Đã bấm Don't turn on (Contacts)")
                    time.sleep(3)
                    continue
                if self.tap_text(serial, "MORE", exact=True):
                    time.sleep(1)
                    self.tap_text(serial, "ACCEPT", exact=True)
                    self.log("[*] Đã bấm MORE → ACCEPT (Google Services)")
                    time.sleep(3)
                    continue
                break

            self.check_accounts()

        self.run_bg(_work)

    # ------------------------------------------------------------------
    # Clean & Account management
    # ------------------------------------------------------------------
    def clear_play(self):
        serial = self.serial_var.get().strip()

        def _work():
            self.ensure_connected(serial)
            self.adb("shell", "am", "force-stop", "com.android.vending", serial=serial)
            res = self.adb("shell", "pm", "clear", "com.android.vending", serial=serial)
            self.log(f"[Play Store] pm clear: {res.stdout.strip()}")

        self.run_bg(_work)

    def clear_one(self):
        serial = self.serial_var.get().strip()

        def _work():
            self.ensure_connected(serial)
            self.adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=serial)
            res = self.adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=serial)
            self.log(f"[Google One] pm clear: {res.stdout.strip()}")

        self.run_bg(_work)

    def _remove_accounts_flow(self, serial: str):
        self.adb(
            "shell",
            "am",
            "start",
            "-a",
            "android.settings.SYNC_SETTINGS",
            "--activity-clear-top",
            serial=serial,
        )
        time.sleep(2)
        for _ in range(5):
            nodes = self.dump_ui_nodes(serial)
            target_pt = None
            for n in nodes:
                t = n.attrib.get("text", "")
                if "@gmail.com" in t or "@" in t and "." in t:
                    target_pt = self.center_of(n.attrib.get("bounds", ""))
                    self.log(f"[*] Gỡ tài khoản: {t}")
                    break
            if not target_pt:
                break
            self.adb("shell", "input", "tap", str(target_pt[0]), str(target_pt[1]), serial=serial)
            time.sleep(1.5)
            if self.tap_text(serial, "REMOVE ACCOUNT", exact=True):
                time.sleep(1.2)
                self.tap_text(serial, "REMOVE ACCOUNT", exact=True)
                time.sleep(2)
            else:
                break
        self.check_accounts()

    def remove_google_account(self):
        serial = self.serial_var.get().strip()

        def _work():
            self.ensure_connected(serial)
            self._remove_accounts_flow(serial)

        self.run_bg(_work)

    def clean_all(self):
        serial = self.serial_var.get().strip()

        def _work():
            self.ensure_connected(serial)
            self.adb("shell", "am", "force-stop", "com.android.vending", serial=serial)
            r1 = self.adb("shell", "pm", "clear", "com.android.vending", serial=serial).stdout.strip()
            self.log(f"[Play Store] pm clear: {r1}")
            self.adb("shell", "am", "force-stop", "com.google.android.apps.subscriptions.red", serial=serial)
            r2 = self.adb("shell", "pm", "clear", "com.google.android.apps.subscriptions.red", serial=serial).stdout.strip()
            self.log(f"[Google One] pm clear: {r2}")
            self._remove_accounts_flow(serial)
            self.log("[OK] Đã dọn sạch dữ liệu & tài khoản.")

        self.run_bg(_work)

    def open_accounts_settings(self):
        serial = self.serial_var.get().strip()
        self.run_bg(
            lambda: (
                self.ensure_connected(serial),
                self.adb(
                    "shell",
                    "am",
                    "start",
                    "-a",
                    "android.settings.SYNC_SETTINGS",
                    "--activity-clear-top",
                    serial=serial,
                ),
                self.log("[*] Đã mở Settings → Tài khoản."),
            )
        )

    def open_payments_profile(self):
        serial = self.serial_var.get().strip()
        self.run_bg(
            lambda: (
                self.ensure_connected(serial),
                self.adb(
                    "shell",
                    "am",
                    "start",
                    "-a",
                    "android.intent.action.VIEW",
                    "-d",
                    "https://payments.google.com/payments/home#settings",
                    serial=serial,
                ),
                self.log("[*] Đã mở payments.google.com/payments/home#settings trên giả lập."),
            )
        )

    def install_backup_apks(self):
        serial = self.serial_var.get().strip()
        bat = os.path.join(HERE, "backup_apk", "install_backup_apk.bat")
        if not os.path.exists(bat):
            messagebox.showwarning("Chưa có backup", f"Không tìm thấy {bat}")
            return

        def _work():
            self.ensure_connected(serial)
            g1_dir = os.path.join(HERE, "backup_apk", "google_one")
            ps_dir = os.path.join(HERE, "backup_apk", "play_store")
            g1_files = [
                os.path.join(g1_dir, f)
                for f in ("base.apk", "split_config.en.apk", "split_config.hdpi.apk", "split_config.x86_64.apk")
                if os.path.exists(os.path.join(g1_dir, f))
            ]
            ps_files = [
                os.path.join(ps_dir, f)
                for f in (
                    "base.apk",
                    "split_config.en.apk",
                    "split_config.x86_64.apk",
                    "split_phonesky_data_loader.apk",
                    "split_phonesky_data_loader.config.x86_64.apk",
                )
                if os.path.exists(os.path.join(ps_dir, f))
            ]
            if g1_files:
                self.log("[*] Đang cài Google One...")
                r1 = self.adb("install-multiple", "-r", *g1_files, serial=serial, timeout=120)
                self.log(r1.stdout.strip() or r1.stderr.strip())
            if ps_files:
                self.log("[*] Đang cài Play Store...")
                r2 = self.adb("install-multiple", "-r", "-d", *ps_files, serial=serial, timeout=120)
                self.log(r2.stdout.strip() or r2.stderr.strip())

        self.run_bg(_work)

    # ------------------------------------------------------------------
    # Pro Trials
    # ------------------------------------------------------------------
    def run_pro_trials(self, scan_only=False):
        serial = self.serial_var.get().strip()
        if not serial:
            messagebox.showwarning("Thiếu thiết bị", "Chọn Serial thiết bị trước.")
            return

        def _work():
            self.ensure_connected(serial)
            env = os.environ.copy()
            env["ADB_PATH"] = self.adb_exe
            adb_dir = os.path.dirname(self.adb_exe)
            if adb_dir:
                env["PATH"] = adb_dir + os.pathsep + env.get("PATH", "")

            cmd = [sys.executable, os.path.join(HERE, "pro_trials.py"), "--serial", serial]
            if scan_only:
                cmd.append("--scan")

            self.log(f"[*] Chạy: {' '.join(cmd)}")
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
                self.log(line.rstrip())
            rc = proc.wait()
            self.log(f"[*] pro_trials.py kết thúc (exit={rc})")

        self.run_bg(_work)


if __name__ == "__main__":
    app = ProTrialGUI()
    app.mainloop()
