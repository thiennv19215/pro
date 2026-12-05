# -*- coding: utf-8 -*-
"""
Pro 试用叠加开通工具
--------------------------------------------------
1. 扫描所有已知的 Google AI Pro 免费试用 SKU
2. 只保留「今天 $0.00」的真试用档
3. 按试用时长排序（短的在前，长的在后）
4. 一次性塞进同一个 Play 收银台，点订阅即可全部叠加

用法：
    python pro_trials.py                     # 扫描 + 拉起收银台
    python pro_trials.py --scan              # 只扫描，不拉起
    python pro_trials.py --serial 127.0.0.1:16448 --scan
    python pro_trials.py --list-devices      # 列出在线设备
"""

import argparse
import os
import re
import subprocess
import sys


# ---------------------------------------------------------------------------
# 候选 SKU 清单
# ---------------------------------------------------------------------------
CANDIDATE_SKUS = [
    "g1.2tb.ai.18months_eft",
    "g1.2tb.ai.15months_eft",
    "g1.2tb.ai.12months_eft",
    "g1.2tb.ai.9months_eft",
    "g1.2tb.ai.6months_eft",
    "g1.2tb.ai.4months_eft",
    "g1.2tb.ai.3months_eft",
    "g1.2tb.ai.2months_eft",
    "g1.2tb.ai.1month_eft",
    "g1.2tb.ai.subs_variant",
    "g1.5tb.ai.12months_eft",
    "g1.5tb.ai.6months_eft",
    "g1.30tb.ai.12months_eft",
    "g1.play.2tb.ai",
    "g1.play.2tb.ai.student",
    "g1.play.ai",
    "g1.ai.2tb.12months_eft",
    "g1.ai.5tb.12months_eft",
    "g1.gemini.2tb.12months_eft",
]


# ---------------------------------------------------------------------------
# 周期 → 月数
# ---------------------------------------------------------------------------
_PERIOD_RE = re.compile(r"P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)W)?(?:(\d+)D)?")


def period_to_months(period):
    if not period:
        return 0.0
    m = _PERIOD_RE.fullmatch(str(period).strip())
    if not m:
        return 0.0
    years = int(m.group(1) or 0)
    months = int(m.group(2) or 0)
    weeks = int(m.group(3) or 0)
    days = int(m.group(4) or 0)
    return years * 12 + months + weeks * 7 / 30.0 + days / 30.0


def months_label(months):
    if months <= 0:
        return "?"
    if abs(months - round(months)) < 0.01:
        n = int(round(months))
        if n % 12 == 0 and n >= 12:
            return "%d 个月(%d 年)" % (n, n // 12)
        return "%d 个月" % n
    return "%.1f 个月" % months


# ---------------------------------------------------------------------------
# adb 设备
# ---------------------------------------------------------------------------
def adb_path():
    for p in ("C:\\Users\\%s\\AppData\\Local\\Android\\Sdk\\platform-tools\\adb.exe" % os.environ.get("USERNAME", ""),
              "adb.exe", "adb"):
        if p.startswith("C:") and not os.path.exists(p):
            continue
        try:
            subprocess.run([p, "version"], capture_output=True, timeout=8, check=True)
            return p
        except Exception:
            continue
    return "adb"


def list_devices():
    """返回在线设备列表。"""
    adb = adb_path()
    # 先补连常见端口
    try:
        for port in ("16384", "16416", "16448", "7555", "62001", "21503"):
            subprocess.run([adb, "connect", "127.0.0.1:%s" % port],
                           capture_output=True, timeout=8)
    except Exception:
        pass
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True,
                             timeout=15, encoding="utf-8", errors="replace").stdout
    except Exception:
        return []
    devices = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or "\t" not in line:
            continue
        serial, state = line.split("\t", 1)
        if state.strip() == "device":
            devices.append(serial.strip())
    return devices


def choose_serial(explicit):
    """决定用哪台设备。explicit 优先；否则若只有一台就用它，多台则报错要求指定。"""
    devices = list_devices()
    if explicit:
        if explicit not in devices:
            print("[!] 指定设备 %s 不在线，在线的是：%s" % (explicit, devices or "（无）"))
            # 尝试直接连一下
            adb = adb_path()
            subprocess.run([adb, "connect", explicit], capture_output=True, timeout=10)
            devices = list_devices()
            if explicit not in devices:
                return None, devices
        return explicit, devices
    if len(devices) == 1:
        return devices[0], devices
    if not devices:
        return None, devices
    return None, devices          # 多台不给默认，避免搞错账号


# ---------------------------------------------------------------------------
# 加载桥接库（并强制指定设备，修掉库忽略 --serial 的问题）
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
LIB_DIRS = [os.path.join(HERE, "_plan_a_lib"), HERE]


def load_bridge(serial):
    for p in LIB_DIRS:
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)

    try:
        import multiline_ultra as M
    except Exception as exc:
        print("[X] 无法导入计费桥接库：%s" % exc)
        print("    请确认 _plan_a_lib 目录与本脚本在同一级。")
        raise SystemExit(1)

    try:
        import plan_a_device as device
    except Exception as exc:
        print("[X] 无法导入设备模块：%s" % exc)
        raise SystemExit(1)

    # 关键修复：桥接库的 pick_device() 会覆盖 SERIAL，
    # 直接把它换成「什么都不做」，再手动写死 SERIAL。
    device.SERIAL = serial
    device.pick_device = lambda: None
    return M


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------
def scan_trials(bridge, candidates):
    print("[1/3] 查询 %d 个候选 SKU ..." % len(candidates))
    try:
        offers = bridge.query(candidates)
    except Exception as exc:
        print("      ❌ 查询失败：%s" % exc)
        print("         常见原因：网络中断、Play 未就绪、frida 掉了")
        return None
    print("      返回 %d 条 offer" % len(offers))

    trials = []
    seen = set()
    for row in offers:
        prod = row.get("product")
        token = row.get("token")
        if not prod or not token or prod in seen:
            continue
        phases = row.get("phases")
        if not isinstance(phases, list) or not phases:
            continue
        head = phases[0]
        try:
            micros = int(head.get("micros") or -1)
        except (TypeError, ValueError):
            continue
        if micros != 0:
            continue
        period = head.get("period")
        months = period_to_months(period)
        if months <= 0:
            continue
        seen.add(prod)
        trials.append({
            "product": prod,
            "offerId": row.get("id") or "(base)",
            "token": token,
            "period": period,
            "months": months,
        })

    trials.sort(key=lambda x: x["months"])
    return trials


def print_trials(trials):
    if not trials:
        print("      ❌ 没有可用免费试用")
        return
    print("\n[2/3] 可用免费试用（已按时长排序，长的在最后）：")
    print("      %-3s %-32s %-16s %s" % ("#", "SKU", "Offer", "时长"))
    print("      " + "-" * 70)
    for i, t in enumerate(trials, 1):
        print("      %-3d %-32s %-16s %s"
              % (i, t["product"], t["offerId"], months_label(t["months"])))
    print("      " + "-" * 70)
    span = trials[-1]["months"]
    print("      共 %d 份，最长 %s，最短 %s"
          % (len(trials), months_label(span), months_label(trials[0]["months"])))
    print("      权益可持续约 %s（取最长那份，不是累加）" % months_label(span))


# ---------------------------------------------------------------------------
# 拉起收银台
# ---------------------------------------------------------------------------
def launch_stack(bridge, trials):
    if not trials:
        print("[X] 没有试用可以开通")
        return False
    items = [{"product": t["product"], "offerToken": t["token"], "keep": False}
             for t in trials]
    msg = {
        "action": "launch",
        "stage": "stack-trials",
        "oldToken": "",
        "items": items,
        "expectedProducts": [t["product"] for t in trials],
    }
    print("\n[3/3] 拉起收银台，共 %d 份试用 ..." % len(items))
    try:
        bridge.launch(msg)
    except Exception as exc:
        print("      ❌ 拉起失败：%s" % exc)
        print("         常见原因：网络中断、上一单还在处理、Play 缓存异常")
        return False
    print("      ✅ 收银台已拉起")
    return True


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Pro 试用叠加开通")
    ap.add_argument("--serial", default=None, help="adb 设备序列号，如 127.0.0.1:16448")
    ap.add_argument("--scan", action="store_true", help="只扫描，不拉起收银台")
    ap.add_argument("--list-devices", action="store_true", help="列出在线设备")
    ap.add_argument("--skus", default=None, help="自定义 SKU 清单，逗号分隔")
    ap.add_argument("--frida-port", type=int, default=27042, help="Frida 端口（多开并行时每个设备用不同端口）")
    args = ap.parse_args()

    if args.list_devices:
        devs = list_devices()
        if devs:
            print("在线设备：")
            for d in devs:
                print("  " + d)
        else:
            print("没有在线设备")
        return 0

    serial, devices = choose_serial(args.serial)
    if not serial:
        if not devices:
            print("[X] 没有在线设备。请先启动模拟器并开启 ADB 调试。")
        else:
            print("[X] 检测到多台设备，必须用 --serial 指定一台，避免操作错账号：")
            for d in devices:
                print("      " + d)
            print("    例：python pro_trials.py --serial %s" % devices[0])
        return 1

    print("设备：%s\n" % serial)

    candidates = CANDIDATE_SKUS
    if args.skus:
        candidates = [s.strip() for s in args.skus.split(",") if s.strip()]

    M = load_bridge(serial)
    try:
        with M.FridaBridge(frida_port=args.frida_port) as bridge:
            trials = scan_trials(bridge, candidates)
            if trials is None:
                return 1
            print_trials(trials)
            if args.scan:
                print("\n（--scan 模式，不拉起收银台）")
                return 0
            if not trials:
                return 1
            ok = launch_stack(bridge, trials)
            if ok:
                print("""
---------------------------------------------------------------
在模拟器里核对收银台：

  • 标题「Google AI Pro (5 TB) + 另外 N 件」
  • 今天应付必须是 US$0.00
  • 显示「以及另外 N 个」是折叠，不是漏项

确认无误：
  1. 点【订阅】
  2. 出现最终确认页（各份时长 + 「XX 之前取消」）
  3. 再点一次【订阅】
  4. 等「正在处理」结束 —— 这 15 秒不能断网

⚠ 成交那 15 秒断网会导致订单作废，只能重来。
---------------------------------------------------------------""")
            return 0 if ok else 1
    except Exception as exc:
        print("\n[X] 运行出错：%s" % exc)
        print("    如果是 frida 连接问题，重开模拟器里的 Google One 再试。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
