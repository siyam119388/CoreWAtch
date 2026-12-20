#!/usr/bin/env python3
"""
CoreWatch v5.0 - Real-Time System Resource Monitor & Battery Diagnostic Tool
CSE323 Operating Systems Design project.

What makes it different from a plain Task Manager clone
  * Health Score + plain-language "Diagnosis" engine (why is my PC slow?)
  * Battery wear grade straight from firmware (WMI) + per-app battery-drain estimate
  * Anomaly alerts using an EWMA z-score (flags sudden spikes, not just high values)
  * Thrashing detector (RAM pressure + page-fault storm)
  * Correct per-process CPU% (normalised per core, Idle process excluded)
  * Session report (TXT) + time-series log (CSV) exported on Ctrl+C
  * --lab : OS Lab with mutex / deadlock / Banker / scheduling / paging demos

Run:  python CoreWatch.py            (live dashboard, Ctrl+C = export + exit)
      python CoreWatch.py --once     (single snapshot)
      python CoreWatch.py --help
"""
import argparse
import csv
import math
import os
import platform
import shutil
import sys
import time
from collections import defaultdict, deque
from datetime import datetime

import psutil
from colorama import Fore, Style, init
from tabulate import tabulate

try:                                  # WMI exists only on Windows
    import wmi
except ImportError:                   # Linux / macOS: battery health is simply unavailable
    wmi = None

VERSION = "5.0"
IS_WIN = platform.system() == "Windows"
RESET = Style.RESET_ALL
UNICODE_OK = True                     # decided in configure_console()


# --------------------------------------------------------------------------- #
# Small formatting helpers
# --------------------------------------------------------------------------- #
def fmt_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def fmt_rate(n):
    return fmt_bytes(n) + "/s"


def fmt_dur(sec):
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def level_color(pct, warn=70, crit=90, invert=False):
    """Green/yellow/red by percentage. invert=True means LOW is bad (battery)."""
    if invert:
        return Fore.RED if pct <= 15 else Fore.YELLOW if pct <= 30 else Fore.GREEN
    return Fore.RED if pct >= crit else Fore.YELLOW if pct >= warn else Fore.GREEN


def bar(pct, width=28, warn=70, crit=90, invert=False):
    pct = max(0.0, min(100.0, float(pct)))
    filled = int(round(pct / 100 * width))
    full, empty = ("█", "░") if UNICODE_OK else ("#", "-")
    return level_color(pct, warn, crit, invert) + full * filled + Fore.WHITE + Style.DIM + \
        empty * (width - filled) + RESET


def spark(values, width=30, vmax=None):
    blocks = "▁▂▃▄▅▆▇█" if UNICODE_OK else ".:-=+*#%"
    vals = list(values)[-width:]
    if not vals:
        return ""
    top = vmax if vmax else max(max(vals), 1e-9)
    out = []
    for v in vals:
        idx = int(min(len(blocks) - 1, max(0, v / top * (len(blocks) - 1))))
        out.append(blocks[idx])
    return "".join(out)


def prio_label(nice):
    """Windows gives priority CLASSES, Linux gives nice values."""
    if nice is None:
        return "unknown"
    if IS_WIN:
        names = {
            getattr(psutil, "IDLE_PRIORITY_CLASS", -1): "Idle",
            getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", -2): "BelowNormal",
            getattr(psutil, "NORMAL_PRIORITY_CLASS", -3): "Normal",
            getattr(psutil, "ABOVE_NORMAL_PRIORITY_CLASS", -4): "AboveNormal",
            getattr(psutil, "HIGH_PRIORITY_CLASS", -5): "High",
            getattr(psutil, "REALTIME_PRIORITY_CLASS", -6): "Realtime",
        }
        return names.get(nice, str(nice))
    return "nice<0" if nice < 0 else "nice=0" if nice == 0 else "nice>0"


# --------------------------------------------------------------------------- #
# Anomaly detector (EWMA mean/variance -> z-score)
# --------------------------------------------------------------------------- #
class EWMA:
    """Exponentially weighted mean/variance. update() returns the z-score of x
    measured against the history BEFORE x is folded in."""

    def __init__(self, alpha=0.2, warmup=5):
        self.alpha, self.warmup = alpha, warmup
        self.mean, self.var, self.n = 0.0, 0.0, 0

    def update(self, x):
        if self.n == 0:
            self.mean, self.var, self.n = float(x), 0.0, 1
            return 0.0
        diff = x - self.mean
        std = max(math.sqrt(self.var), 0.1 * max(abs(self.mean), 1.0))  # noise floor
        z = diff / std
        incr = self.alpha * diff
        self.mean += incr
        self.var = (1 - self.alpha) * (self.var + diff * incr)
        self.n += 1
        return z if self.n > self.warmup else 0.0


# --------------------------------------------------------------------------- #
# Battery probe (psutil + WMI)
# --------------------------------------------------------------------------- #
def battery_grade(health):
    if health is None:
        return "N/A"
    return "GOOD" if health >= 80 else "FAIR" if health >= 60 else "POOR" if health >= 40 else "REPLACE"


class BatteryProbe:
    def __init__(self):
        self.conn = None
        self.static = {"full": None, "design": None, "cycles": None}
        self.static_at = 0.0
        self.wmi_error = None
        if IS_WIN and wmi is not None:
            try:
                self.conn = wmi.WMI(namespace="root\\WMI")
            except Exception as exc:                      # pragma: no cover (Windows only)
                self.wmi_error = str(exc)

    def _refresh_static(self):                            # pragma: no cover (Windows only)
        now = time.time()
        if now - self.static_at < 60:
            return
        self.static_at = now
        try:
            self.static["full"] = self.conn.ExecQuery(
                "Select * from BatteryFullChargedCapacity")[0].FullChargedCapacity
            self.static["design"] = self.conn.ExecQuery(
                "Select * from BatteryStaticData")[0].DesignedCapacity
        except Exception as exc:
            self.wmi_error = str(exc)
        try:
            self.static["cycles"] = self.conn.ExecQuery(
                "Select * from BatteryCycleCount")[0].CycleCount
        except Exception:
            pass                                         # many laptops do not expose it

    def read(self):
        if not hasattr(psutil, "sensors_battery"):
            return None
        b = psutil.sensors_battery()
        if b is None:                                    # desktop PC
            return None
        info = {"percent": b.percent, "plugged": bool(b.power_plugged), "secsleft": b.secsleft,
                "full": None, "design": None, "health": None, "cycles": None,
                "rate_w": None, "wmi_ok": self.conn is not None}
        if self.conn is not None:                        # pragma: no cover (Windows only)
            self._refresh_static()
            info.update({k: self.static[k] for k in ("full", "design", "cycles")})
            if info["full"] and info["design"]:
                info["health"] = info["full"] / info["design"] * 100
            try:
                rate = self.conn.ExecQuery("Select * from BatteryStatus")[0].DischargeRate
                if not info["plugged"] and rate and 0 < rate / 1000 < 200:   # mW -> W, sanity check
                    info["rate_w"] = rate / 1000
            except Exception:
                pass
        info["grade"] = battery_grade(info["health"])
        return info


def attribute_battery(rate_w, apps):
    """Split the measured discharge power across apps in proportion to CPU share.
    This is a ROUGH estimate (screen, Wi-Fi, GPU are not attributed) - it ranks
    apps, it does not measure them."""
    if not rate_w:
        return {}
    total = sum(a["cpu"] for a in apps)
    if total <= 0:
        return {}
    return {a["name"]: rate_w * a["cpu"] / total for a in apps if a["cpu"] > 0}


# --------------------------------------------------------------------------- #
# Sampler: one tick = one snapshot dict
# --------------------------------------------------------------------------- #
class Sampler:
    def __init__(self):
        self.ncpu = psutil.cpu_count(logical=True) or 1
        self.battery = BatteryProbe()
        self.prev_pf = {}
        self._disks, self._disks_at = [], 0.0
        # prime CPU counters (first psutil call always returns 0)
        psutil.cpu_percent(percpu=True)
        for _ in psutil.process_iter(["cpu_percent"]):
            pass
        self.prev = self._counters()
        time.sleep(0.6)

    @staticmethod
    def _counters():
        cs, dio, nio = psutil.cpu_stats(), psutil.disk_io_counters(), psutil.net_io_counters()
        return {"t": time.time(), "ctx": cs.ctx_switches, "intr": cs.interrupts,
                "dr": dio.read_bytes if dio else 0, "dw": dio.write_bytes if dio else 0,
                "nr": nio.bytes_recv, "ns": nio.bytes_sent}

    def _disk_table(self):
        if time.time() - self._disks_at < 10 and self._disks:
            return self._disks
        rows = []
        for part in psutil.disk_partitions(all=False):
            if not part.fstype or "cdrom" in part.opts:
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            rows.append([part.mountpoint, part.fstype, fmt_bytes(u.total), fmt_bytes(u.free),
                         f"{u.percent:.1f}%"])
        self._disks, self._disks_at = rows, time.time()
        return rows

    def tick(self):
        cur = self._counters()
        dt = max(cur["t"] - self.prev["t"], 1e-3)
        rate = {k: (cur[k] - self.prev[k]) / dt for k in ("ctx", "intr", "dr", "dw", "nr", "ns")}
        self.prev = cur

        # ---- processes -------------------------------------------------------
        by_name = defaultdict(lambda: {"count": 0, "cpu": 0.0, "rss": 0, "threads": 0})
        states, prios = defaultdict(int), defaultdict(int)
        threads_total = procs = active = 0
        pf_delta = 0
        new_pf = {}
        attrs = ["pid", "name", "cpu_percent", "memory_info", "num_threads", "status", "nice"]
        for p in psutil.process_iter(attrs):
            info = p.info
            if info["pid"] == 0:                       # "System Idle Process" is not real load
                continue
            name = info["name"] or f"pid{info['pid']}"
            cpu = (info["cpu_percent"] or 0.0) / self.ncpu     # normalise: 100% = whole machine
            mem = info["memory_info"]
            rss = mem.rss if mem else 0
            thr = info["num_threads"] or 0
            agg = by_name[name]
            agg["count"] += 1
            agg["cpu"] += cpu
            agg["rss"] += rss
            agg["threads"] += thr
            procs += 1
            threads_total += thr
            active += cpu > 0.1
            states[info["status"] or "unknown"] += 1
            prios[prio_label(info["nice"])] += 1
            pf = getattr(mem, "num_page_faults", None)         # Windows exposes this per process
            if pf is not None:
                new_pf[info["pid"]] = pf
                if info["pid"] in self.prev_pf:
                    pf_delta += max(0, pf - self.prev_pf[info["pid"]])
        self.prev_pf = new_pf
        apps = sorted(({"name": n, **v} for n, v in by_name.items()),
                      key=lambda a: a["cpu"], reverse=True)

        # ---- system ----------------------------------------------------------
        cores = psutil.cpu_percent(percpu=True)
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        freq = psutil.cpu_freq()
        snap = {
            "t": datetime.now(), "dt": dt, "ncpu": self.ncpu, "cores": cores,
            "cpu": sum(cores) / len(cores) if cores else 0.0,
            "freq": freq.current if freq else None,
            "ram_pct": vm.percent, "ram_used": vm.total - vm.available, "ram_total": vm.total,
            "swap_pct": sw.percent, "swap_used": sw.used, "swap_total": sw.total,
            "ctx_s": rate["ctx"], "intr_s": rate["intr"], "pf_s": pf_delta / dt,
            "procs": procs, "threads": threads_total, "active": int(active),
            "states": dict(states), "prios": dict(prios),
            "disk_r": rate["dr"], "disk_w": rate["dw"], "net_dl": rate["nr"], "net_ul": rate["ns"],
            "disks": self._disk_table(), "apps": apps,
            "uptime": time.time() - psutil.boot_time(),
            "batt": self.battery.read(),
        }
        snap["health"] = compute_health(snap)
        return snap


# --------------------------------------------------------------------------- #
# Intelligence: health score + diagnosis (pure functions -> easy to unit-test)
# --------------------------------------------------------------------------- #
def compute_health(s):
    score = 100
    score -= 20 if s["cpu"] >= 90 else 10 if s["cpu"] >= 75 else 0
    score -= 25 if s["ram_pct"] >= 90 else 12 if s["ram_pct"] >= 80 else 0
    score -= 10 if s["swap_pct"] >= 60 else 0
    score -= 15 if s["pf_s"] >= 5000 and s["ram_pct"] >= 80 else 0
    b = s.get("batt")
    if b:
        if b.get("health") is not None:
            score -= 15 if b["health"] < 50 else 8 if b["health"] < 70 else 0
        if not b["plugged"] and b["percent"] <= 20:
            score -= 10
    return max(0, min(100, score))


def health_label(score):
    return "EXCELLENT" if score >= 85 else "GOOD" if score >= 70 else "FAIR" if score >= 50 else "POOR"


def diagnose(s):
    """Return [(level, message)] with level in OK / WARN / CRIT."""
    out = []
    apps = s["apps"]
    top = apps[0] if apps else None
    top_mem = max(apps, key=lambda a: a["rss"]) if apps else None
    if s["cpu"] >= 90:
        out.append(("CRIT", f"CPU saturated at {s['cpu']:.0f}%"
                            + (f" - heaviest: {top['name']} ({top['cpu']:.0f}%)" if top else "")))
    elif s["cpu"] >= 75:
        out.append(("WARN", f"CPU is busy ({s['cpu']:.0f}%)"
                            + (f" - mostly {top['name']}" if top else "")))
    if s["ram_pct"] >= 90:
        out.append(("CRIT", f"RAM almost full ({s['ram_pct']:.0f}%)"
                            + (f" - biggest: {top_mem['name']} ({fmt_bytes(top_mem['rss'])})" if top_mem else "")))
    elif s["ram_pct"] >= 80:
        out.append(("WARN", f"High memory use ({s['ram_pct']:.0f}%)"
                            + (f" - biggest: {top_mem['name']}" if top_mem else "")))
    if s["pf_s"] >= 5000 and s["ram_pct"] >= 80:
        out.append(("CRIT", f"Possible THRASHING: {s['pf_s']:.0f} page faults/s with RAM {s['ram_pct']:.0f}% full"))
    elif s["swap_pct"] >= 60 and s["ram_pct"] >= 80:
        out.append(("WARN", f"Heavy paging: page file {s['swap_pct']:.0f}% used - system may feel sluggish"))
    b = s.get("batt")
    if b:
        if b.get("health") is not None:
            if b["health"] < 50:
                out.append(("CRIT", f"Battery badly worn: holds {b['health']:.0f}% of design capacity - replace"))
            elif b["health"] < 70:
                out.append(("WARN", f"Battery degraded: holds {b['health']:.0f}% of design capacity"))
        if not b["plugged"] and b["percent"] <= 20:
            out.append(("CRIT" if b["percent"] <= 10 else "WARN", f"Battery low ({b['percent']:.0f}%) - plug in the charger"))
        if b.get("rate_w") and b["rate_w"] > 25 and top:
            out.append(("WARN", f"High power drain {b['rate_w']:.1f} W - top consumer: {top['name']}"))
    if not out:
        out.append(("OK", f"System healthy - CPU {s['cpu']:.0f}%, RAM {s['ram_pct']:.0f}%"))
    return out


# --------------------------------------------------------------------------- #
# Session: history, stats, alerts, CSV log, report
# --------------------------------------------------------------------------- #
class Session:
    DETECTORS = {                                  # metric -> (floor below which we never alert)
        "cpu": 30.0, "ram": 50.0, "ctx": 2000.0, "pf": 500.0}

    def __init__(self, outdir, export=True):
        self.start = datetime.now()
        self.outdir, self.export = outdir, export
        self.n = 0
        self.hist = defaultdict(lambda: deque(maxlen=60))
        self.sums, self.peaks = defaultdict(float), {}
        self.det = {k: EWMA() for k in self.DETECTORS}
        self.alerts, self._last_alert = [], {}
        self.app_cpu = defaultdict(float)          # name -> sum of CPU% over ticks
        self.energy_wh = defaultdict(float)        # name -> estimated Wh used
        self.energy_total = 0.0
        self.batt_first = self.batt_last = None
        self.last = None
        self._csv = self._csv_writer = None
        self.csv_path = self.report_path = None

    # -- recording ----------------------------------------------------------
    def record(self, s):
        self.n += 1
        self.last = s
        series = {"cpu": s["cpu"], "ram": s["ram_pct"], "swap": s["swap_pct"], "ctx": s["ctx_s"],
                  "intr": s["intr_s"], "pf": s["pf_s"], "dr": s["disk_r"], "dw": s["disk_w"],
                  "dl": s["net_dl"], "ul": s["net_ul"], "health": s["health"]}
        for k, v in series.items():
            self.hist[k].append(v)
            self.sums[k] += v
            if k not in self.peaks or v > self.peaks[k][0]:
                self.peaks[k] = (v, s["t"])
        for a in s["apps"]:
            self.app_cpu[a["name"]] += a["cpu"]
        b = s["batt"]
        if b:
            self.batt_first = self.batt_first or b
            self.batt_last = b
            if b.get("rate_w"):
                share = attribute_battery(b["rate_w"], s["apps"])
                for name, w in share.items():
                    self.energy_wh[name] += w * s["dt"] / 3600
                self.energy_total += b["rate_w"] * s["dt"] / 3600
        self._detect(s)
        self._log_csv(s)

    def _detect(self, s):
        apps = s["apps"]
        culprit = {"cpu": apps[0]["name"] if apps else "?",
                   "ram": max(apps, key=lambda a: a["rss"])["name"] if apps else "?"}
        values = {"cpu": s["cpu"], "ram": s["ram_pct"], "ctx": s["ctx_s"], "pf": s["pf_s"]}
        for k, floor in self.DETECTORS.items():
            z = self.det[k].update(values[k])
            now = time.time()
            if z > 3 and values[k] > floor and now - self._last_alert.get(k, 0) > 30:
                self._last_alert[k] = now
                who = f" (top: {culprit[k]})" if k in culprit else ""
                unit = "%" if k in ("cpu", "ram") else "/s"
                self.alerts.append((s["t"], f"{k.upper()} spike: {values[k]:.0f}{unit}, z={z:.1f}{who}"))

    def _log_csv(self, s):
        if not self.export:
            return
        if self._csv is None:
            os.makedirs(self.outdir, exist_ok=True)
            stamp = self.start.strftime("%Y%m%d_%H%M%S")
            self.csv_path = os.path.join(self.outdir, f"CoreWatch_Log_{stamp}.csv")
            self._csv = open(self.csv_path, "w", newline="", encoding="utf-8")
            self._csv_writer = csv.writer(self._csv)
            self._csv_writer.writerow(["time", "cpu_pct", "ram_pct", "swap_pct", "ctx_per_s", "intr_per_s",
                                       "pagefaults_per_s", "disk_read_Bps", "disk_write_Bps", "net_dl_Bps",
                                       "net_ul_Bps", "batt_pct", "plugged", "discharge_w", "health_score"])
        b = s["batt"] or {}
        self._csv_writer.writerow([s["t"].strftime("%H:%M:%S"), f"{s['cpu']:.1f}", f"{s['ram_pct']:.1f}",
                                   f"{s['swap_pct']:.1f}", f"{s['ctx_s']:.0f}", f"{s['intr_s']:.0f}",
                                   f"{s['pf_s']:.0f}", f"{s['disk_r']:.0f}", f"{s['disk_w']:.0f}",
                                   f"{s['net_dl']:.0f}", f"{s['net_ul']:.0f}", b.get("percent", ""),
                                   b.get("plugged", ""), b.get("rate_w") or "", s["health"]])
        self._csv.flush()

    # -- report -------------------------------------------------------------
    def avg(self, k):
        return self.sums[k] / self.n if self.n else 0.0

    def build_report(self):
        s, end = self.last, datetime.now()
        L = ["=" * 72, f" CoreWatch v{VERSION} - SESSION REPORT", "=" * 72,
             f" Host     : {platform.node()}  |  {platform.system()} {platform.release()}",
             f" Started  : {self.start:%Y-%m-%d %H:%M:%S}", f" Ended    : {end:%Y-%m-%d %H:%M:%S}",
             f" Duration : {fmt_dur((end - self.start).total_seconds())}  ({self.n} samples)", ""]
        if not s:
            return "\n".join(L + ["No samples collected."])
        L += ["-" * 72, " SUMMARY (average / peak)", "-" * 72]
        rows = [["CPU load %", f"{self.avg('cpu'):.1f}", f"{self.peaks['cpu'][0]:.1f}"],
                ["RAM used %", f"{self.avg('ram'):.1f}", f"{self.peaks['ram'][0]:.1f}"],
                ["Page file %", f"{self.avg('swap'):.1f}", f"{self.peaks['swap'][0]:.1f}"],
                ["Context switches/s", f"{self.avg('ctx'):.0f}", f"{self.peaks['ctx'][0]:.0f}"],
                ["Interrupts/s", f"{self.avg('intr'):.0f}", f"{self.peaks['intr'][0]:.0f}"],
                ["Page faults/s", f"{self.avg('pf'):.0f}", f"{self.peaks['pf'][0]:.0f}"],
                ["Disk read", fmt_rate(self.avg('dr')), fmt_rate(self.peaks['dr'][0])],
                ["Disk write", fmt_rate(self.avg('dw')), fmt_rate(self.peaks['dw'][0])],
                ["Net download", fmt_rate(self.avg('dl')), fmt_rate(self.peaks['dl'][0])],
                ["Net upload", fmt_rate(self.avg('ul')), fmt_rate(self.peaks['ul'][0])],
                ["Health score", f"{self.avg('health'):.0f}", f"min {min(self.hist['health']):.0f}"]]
        L.append(tabulate(rows, headers=["Metric", "Average", "Peak"], tablefmt="simple"))
        L += ["", "-" * 72, " TOP CPU CONSUMERS (average over session)", "-" * 72]
        top = sorted(self.app_cpu.items(), key=lambda kv: kv[1], reverse=True)[:8]
        L.append(tabulate([[n, f"{v / self.n:.2f}%"] for n, v in top], headers=["App", "Avg CPU"],
                          tablefmt="simple"))
        b = self.batt_last
        L += ["", "-" * 72, " BATTERY", "-" * 72]
        if b:
            L.append(f" Charge now : {b['percent']:.0f}% ({'plugged in' if b['plugged'] else 'on battery'})"
                     f"  | at start: {self.batt_first['percent']:.0f}%")
            if b.get("health") is not None:
                L.append(f" Health     : {b['health']:.2f}% of design ({b['full']} / {b['design']} mWh) "
                         f"-> grade {b['grade']}")
            if b.get("cycles") is not None:
                L.append(f" Cycles     : {b['cycles']}")
            if self.energy_total > 0:
                L.append(f" Energy used on battery this session: {self.energy_total * 1000:.1f} mWh")
                est = sorted(self.energy_wh.items(), key=lambda kv: kv[1], reverse=True)[:5]
                L.append(tabulate([[n, f"{v * 1000:.1f} mWh", f"{v / self.energy_total * 100:.0f}%"]
                                   for n, v in est], headers=["App (estimate)", "Energy", "Share"],
                                  tablefmt="simple"))
                L.append(" Note: per-app figures split measured drain by CPU share - a ranking, not a meter.")
        else:
            L.append(" No battery detected (desktop PC) or battery data unavailable.")
        L += ["", "-" * 72, f" ALERTS ({len(self.alerts)})", "-" * 72]
        L += [f" {t:%H:%M:%S}  {msg}" for t, msg in self.alerts[-15:]] or [" none"]
        L += ["", "-" * 72, " FINAL DIAGNOSIS", "-" * 72]
        L += [f" [{lvl}] {msg}" for lvl, msg in diagnose(s)]
        L += ["", "=" * 72]
        return "\n".join(L)

    def finish(self):
        if self._csv:
            self._csv.close()
        if not self.export or self.n == 0:
            return None
        os.makedirs(self.outdir, exist_ok=True)
        stamp = self.start.strftime("%Y%m%d_%H%M%S")
        self.report_path = os.path.join(self.outdir, f"CoreWatch_Report_{stamp}.txt")
        with open(self.report_path, "w", encoding="utf-8") as fh:
            fh.write(self.build_report())
        return self.report_path


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def header(num, title, concepts, width=76):
    left = f"[{num}] {title}"
    tag = f"  ({concepts})" if concepts else ""
    return Fore.CYAN + Style.BRIGHT + left + RESET + Style.DIM + tag + RESET


def render(s, ses, compact=False, top_n=5):
    L = []
    c, y, r, g = Fore.CYAN, Fore.YELLOW, Fore.RED, Fore.GREEN
    title = f" COREWATCH v{VERSION} - OS RESOURCE MONITOR & BATTERY DIAGNOSTIC "
    L.append(c + Style.BRIGHT + "╔" + "═" * len(title) + "╗" if UNICODE_OK else c + "=" * (len(title) + 2))
    L.append(c + Style.BRIGHT + ("║" if UNICODE_OK else "|") + title + ("║" if UNICODE_OK else "|") + RESET)
    L.append(c + Style.BRIGHT + "╚" + "═" * len(title) + "╝" + RESET if UNICODE_OK else c + "=" * (len(title) + 2) + RESET)
    L.append(f" {platform.system()} {platform.release()} | {platform.node()} | up {fmt_dur(s['uptime'])} | "
             f"{s['t']:%H:%M:%S} | {s['ncpu']} logical CPUs")

    # [1] health
    hc = level_color(100 - s["health"], 30, 50)
    L.append(header(1, "HEALTH SCORE", "composite of CPU, RAM, paging, battery"))
    L.append(f"   {_health_bar(s['health'])}  {hc}{Style.BRIGHT}{s['health']}/100 "
             f"{health_label(s['health'])}{RESET}   {spark(ses.hist['health'], 20, 100)}")

    # [2] CPU & scheduler
    L.append(header(2, "CPU & SCHEDULER", "CPU scheduling, context switch, interrupts, priorities"))
    freq = f" @ {s['freq']:.0f} MHz" if s["freq"] else ""
    L.append(f"   CPU  [{bar(s['cpu'])}] {level_color(s['cpu'])}{s['cpu']:5.1f}%{RESET}{freq}")
    L.append(f"   hist  {spark(ses.hist['cpu'], 40, 100)}")
    if not compact:
        cols, w = (2, 14) if s["ncpu"] <= 8 else (4, 5)
        cells = [f"C{i:<2}{bar(p, w)} {p:3.0f}%" for i, p in enumerate(s["cores"])]
        for i in range(0, len(cells), cols):
            L.append("   " + "   ".join(cells[i:i + cols]))
    L.append(f"   Context switches/s: {s['ctx_s']:>9,.0f}   Interrupts/s: {s['intr_s']:>9,.0f}   "
             f"{spark(ses.hist['ctx'], 14)}")
    st = " ".join(f"{k}:{v}" for k, v in sorted(s["states"].items(), key=lambda kv: -kv[1]))
    pr = " ".join(f"{k}:{v}" for k, v in sorted(s["prios"].items(), key=lambda kv: -kv[1]))
    L.append(f"   Processes: {s['procs']}  Threads: {s['threads']}  On-CPU now: {s['active']}")
    L.append(f"   States: {st}")
    L.append(f"   Priorities: {pr}")

    # [3] memory
    L.append(header(3, "MEMORY", "virtual memory, paging, page faults, thrashing"))
    L.append(f"   RAM  [{bar(s['ram_pct'], 28, 80, 90)}] {level_color(s['ram_pct'], 80, 90)}{s['ram_pct']:5.1f}%{RESET}"
             f"  ({fmt_bytes(s['ram_used'])} / {fmt_bytes(s['ram_total'])})")
    L.append(f"   hist  {spark(ses.hist['ram'], 40, 100)}")
    L.append(f"   Page file [{bar(s['swap_pct'], 22, 60, 85)}] {s['swap_pct']:5.1f}%"
             f"  ({fmt_bytes(s['swap_used'])} / {fmt_bytes(s['swap_total'])})")
    pfc = r if s["pf_s"] >= 5000 and s["ram_pct"] >= 80 else ""
    L.append(f"   Page faults/s: {pfc}{s['pf_s']:>9,.0f}{RESET}   {spark(ses.hist['pf'], 14)}"
             + ("" if IS_WIN else "   (per-process page faults: Windows only)"))

    # [4] battery
    b = s["batt"]
    L.append(header(4, "BATTERY DIAGNOSTICS", "power management, hardware abstraction (WMI)"))
    if b:
        state = "plugged in" if b["plugged"] else "on battery"
        L.append(f"   Charge [{bar(b['percent'], 24, invert=True)}] {b['percent']:3.0f}%  {state}"
                 + (f"  ~{fmt_dur(b['secsleft'])} left" if not b["plugged"] and b["secsleft"] and b["secsleft"] > 0 else ""))
        if b.get("health") is not None:
            col = level_color(100 - b["health"], 30, 50)
            L.append(f"   Health {col}{b['health']:5.2f}% ({b['grade']}){RESET}  "
                     f"design {b['design']} mWh | max now {b['full']} mWh"
                     + (f" | cycles {b['cycles']}" if b.get("cycles") is not None else ""))
        elif IS_WIN:
            L.append(y + "   Health unavailable - try running the terminal as Administrator" + RESET)
        else:
            L.append(Style.DIM + "   Health data needs Windows + WMI" + RESET)
        if b.get("rate_w"):
            L.append(f"   Discharge rate: {b['rate_w']:.1f} W")
            share = sorted(attribute_battery(b["rate_w"], s["apps"]).items(), key=lambda kv: -kv[1])[:3]
            if share:
                L.append("   Drain ranking (est.): " + " | ".join(f"{n} ~{w:.1f}W" for n, w in share))
    else:
        L.append(Style.DIM + "   No battery detected (desktop PC)" + RESET)

    # [5] storage / network
    L.append(header(5, "STORAGE & I/O", "file systems, I/O subsystem"))
    if not compact:
        if s["disks"]:
            for line in tabulate(s["disks"], headers=["Drive", "Type", "Size", "Free", "Used"],
                                 tablefmt="simple").splitlines():
                L.append("   " + line)
    L.append(f"   Disk R {fmt_rate(s['disk_r']):>11} W {fmt_rate(s['disk_w']):>11}  |  "
             f"Net DL {fmt_rate(s['net_dl']):>11} UL {fmt_rate(s['net_ul']):>11}")

    # [6] resource hunter
    L.append(header(6, "RESOURCE HUNTER", f"top {top_n} apps by CPU, instances grouped"))
    rows = [[a["name"][:26], a["count"], f"{a['cpu']:.1f}%", fmt_bytes(a["rss"]), a["threads"]]
            for a in s["apps"][:top_n]]
    for line in tabulate(rows, headers=["App", "Procs", "CPU", "RAM", "Threads"], tablefmt="simple").splitlines():
        L.append("   " + line)
    if s["apps"]:
        m = max(s["apps"], key=lambda a: a["rss"])
        L.append(f"   Memory hog: {m['name']} ({fmt_bytes(m['rss'])})")

    # [7] diagnosis
    L.append(header(7, "DIAGNOSIS", "rule-based: why is the system slow?"))
    tag = {"OK": (g, "[OK] "), "WARN": (y, "[!]  "), "CRIT": (r, "[X]  ")}
    for lvl, msg in diagnose(s)[:4]:
        col, mark = tag[lvl]
        L.append(f"   {col}{mark}{msg}{RESET}")
    for t, msg in list(ses.alerts)[-2:]:
        L.append(f"   {y}[~]  {t:%H:%M:%S} {msg}{RESET}")

    L.append(Fore.CYAN + f" Session {fmt_dur((datetime.now() - ses.start).total_seconds())} | "
                         f"{ses.n} samples | Ctrl+C = export report & exit" + RESET)
    return L


def _health_bar(score):
    return bar(score, 30, warn=101, crit=102).replace(Fore.GREEN, level_color(100 - score, 30, 50))


def fit_to_terminal(lines):
    rows = shutil.get_terminal_size((100, 40)).lines
    if len(lines) > rows - 1:
        lines = lines[:rows - 2] + [Fore.YELLOW + "   ... enlarge the window or use --compact" + RESET]
    return lines


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def configure_console():
    global UNICODE_OK
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    UNICODE_OK = "utf" in enc
    init(autoreset=False)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="CoreWatch - real-time OS resource monitor & battery diagnostic")
    p.add_argument("-i", "--interval", type=float, default=1.0, help="refresh seconds (default 1.0, min 0.5)")
    p.add_argument("-n", "--top", type=int, default=5, help="rows in the Resource Hunter table")
    p.add_argument("--once", action="store_true", help="print one snapshot and exit")
    p.add_argument("--compact", action="store_true", help="hide per-core bars and storage table")
    p.add_argument("--duration", type=float, default=0, help="auto-stop after N seconds (useful for demos/tests)")
    p.add_argument("--outdir", default="CoreWatch_Reports", help="folder for report + CSV log")
    p.add_argument("--no-export", action="store_true", help="do not write report / CSV")
    p.add_argument("--lab", action="store_true", help="open the OS Lab (mutex, deadlock, Banker, scheduling, paging)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    configure_console()
    if args.lab:
        import oslab
        oslab.main()
        return 0
    args.interval = max(0.5, args.interval)
    live = sys.stdout.isatty() and not args.once
    print(Fore.CYAN + "CoreWatch starting - warming up counters..." + RESET)
    sampler = Sampler()
    ses = Session(args.outdir, export=not (args.no_export or args.once))
    started = time.time()
    if live:
        sys.stdout.write("\033[2J")
    try:
        while True:
            t0 = time.time()
            snap = sampler.tick()
            ses.record(snap)
            lines = render(snap, ses, args.compact, args.top)
            if live:
                lines = fit_to_terminal(lines)
                sys.stdout.write("\033[H" + "\033[K\n".join(lines) + "\033[K\n\033[J")
            else:
                sys.stdout.write("\n".join(lines) + "\n")
            sys.stdout.flush()
            if args.once or (args.duration and time.time() - started >= args.duration):
                break
            time.sleep(max(0.0, args.interval - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    path = ses.finish()
    if path:
        print(Fore.GREEN + f"\n[+] Report saved : {os.path.abspath(path)}")
        print(f"[+] CSV log saved: {os.path.abspath(ses.csv_path)}" + RESET)
    return 0


if __name__ == "__main__":
    sys.exit(main())
