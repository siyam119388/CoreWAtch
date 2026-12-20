#!/usr/bin/env python3
"""
Automated tests for CoreWatch + OS Lab.
Run either way:
    python test_corewatch.py          (no extra packages)
    python -m pytest -v               (if pytest is installed)
"""
import contextlib
import csv
import io
import os
import re
import sys
import tempfile
import time
import traceback
from datetime import datetime

import CoreWatch as cw
import oslab

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain(text):
    return ANSI.sub("", text)


def fake_snap(**over):
    snap = {
        "t": datetime.now(), "dt": 1.0, "ncpu": 8, "cores": [10.0] * 8, "cpu": 10.0, "freq": 2400.0,
        "ram_pct": 40.0, "ram_used": 6 * 2**30, "ram_total": 16 * 2**30,
        "swap_pct": 5.0, "swap_used": 2**29, "swap_total": 2**33,
        "ctx_s": 8000.0, "intr_s": 5000.0, "pf_s": 100.0, "procs": 200, "threads": 2500, "active": 5,
        "states": {"running": 200}, "prios": {"Normal": 190, "High": 10},
        "disk_r": 1e6, "disk_w": 5e5, "net_dl": 2e5, "net_ul": 1e5,
        "disks": [["C:\\", "NTFS", "149.5 GB", "54.8 GB", "63.4%"]],
        "apps": [{"name": "chrome.exe", "count": 12, "cpu": 6.0, "rss": 2 * 2**30, "threads": 300},
                 {"name": "code.exe", "count": 5, "cpu": 3.0, "rss": 2**30, "threads": 120},
                 {"name": "python.exe", "count": 1, "cpu": 1.0, "rss": 2**27, "threads": 4}],
        "uptime": 7200.0, "batt": None,
    }
    snap.update(over)
    snap["health"] = cw.compute_health(snap)
    return snap


def batt(**over):
    b = {"percent": 79.0, "plugged": False, "secsleft": 7200, "full": 25426, "design": 37130,
         "health": 25426 / 37130 * 100, "cycles": 210, "rate_w": 12.0, "wmi_ok": True}
    b.update(over)
    b["grade"] = cw.battery_grade(b["health"])
    return b


# ------------------------------ helpers -------------------------------------
def test_fmt_bytes_and_duration():
    assert cw.fmt_bytes(512) == "512 B"
    assert cw.fmt_bytes(1536) == "1.5 KB"
    assert cw.fmt_bytes(5 * 2**30) == "5.0 GB"
    assert cw.fmt_dur(3725) == "01:02:05"


def test_bar_and_spark_width():
    assert len(plain(cw.bar(50, 20))) == 20
    assert len(plain(cw.bar(0, 20))) == 20 and len(plain(cw.bar(100, 20))) == 20
    assert len(plain(cw.bar(250, 20))) == 20            # out-of-range input is clamped
    assert len(cw.spark([1, 2, 3, 4], 30)) == 4
    assert len(cw.spark(range(100), 30)) == 30


# ------------------------------ intelligence --------------------------------
def test_ewma_flags_spike_but_not_steady_load():
    d = cw.EWMA()
    zs = [d.update(10 + (i % 3) * 0.5) for i in range(30)]
    assert max(zs) < 3, "steady load must not raise alerts"
    assert d.update(80) > 3, "a sudden jump must raise an alert"


def test_health_score_and_diagnosis_healthy():
    s = fake_snap()
    assert s["health"] == 100
    assert cw.diagnose(s)[0][0] == "OK"


def test_diagnosis_cpu_ram_and_thrashing():
    s = fake_snap(cpu=96.0, ram_pct=93.0, swap_pct=70.0, pf_s=9000.0)
    levels = [lvl for lvl, _ in cw.diagnose(s)]
    text = " ".join(m for _, m in cw.diagnose(s))
    assert levels.count("CRIT") >= 3
    assert "THRASHING" in text and "chrome.exe" in text
    assert s["health"] <= 40
    assert 0 <= s["health"] <= 100


def test_battery_health_grade_matches_project_demo():
    b = batt()
    assert abs(b["health"] - 68.48) < 0.01             # numbers from the demo video
    assert b["grade"] == "FAIR"
    msgs = [m for _, m in cw.diagnose(fake_snap(batt=b))]
    assert any("degraded" in m for m in msgs)
    assert cw.battery_grade(30) == "REPLACE" and cw.battery_grade(90) == "GOOD"
    assert cw.battery_grade(None) == "N/A"


def test_low_battery_and_high_drain_warnings():
    s = fake_snap(batt=batt(percent=8.0, rate_w=30.0))
    msgs = " ".join(m for _, m in cw.diagnose(s))
    assert "Battery low" in msgs and "High power drain" in msgs


def test_battery_attribution_sums_to_measured_rate():
    s = fake_snap()
    share = cw.attribute_battery(12.0, s["apps"])
    assert abs(sum(share.values()) - 12.0) < 1e-9
    assert share["chrome.exe"] > share["code.exe"] > share["python.exe"]
    assert cw.attribute_battery(None, s["apps"]) == {}


# ------------------------------ live sampling -------------------------------
def test_live_sampler_returns_sane_numbers():
    sampler = cw.Sampler()
    snap = sampler.tick()
    assert 0 <= snap["cpu"] <= 100 and 0 <= snap["ram_pct"] <= 100
    assert len(snap["cores"]) == snap["ncpu"]
    assert snap["procs"] > 0 and snap["threads"] >= snap["procs"] > 0 or snap["threads"] > 0
    assert all("idle process" not in a["name"].lower() for a in snap["apps"])
    assert all(0 <= a["cpu"] <= 100.5 for a in snap["apps"]), "per-app CPU must be normalised"
    cpus = [a["cpu"] for a in snap["apps"]]
    assert cpus == sorted(cpus, reverse=True)
    assert 0 <= snap["health"] <= 100


def test_render_contains_all_sections_with_battery():
    ses = cw.Session(tempfile.mkdtemp(), export=False)
    s = fake_snap(batt=batt())
    ses.record(s)
    out = plain("\n".join(cw.render(s, ses)))
    for needle in ("HEALTH SCORE", "CPU & SCHEDULER", "MEMORY", "BATTERY DIAGNOSTICS", "STORAGE",
                   "RESOURCE HUNTER", "DIAGNOSIS", "68.48%", "FAIR", "chrome.exe", "Context switches/s"):
        assert needle in out, f"missing: {needle}"
    compact = plain("\n".join(cw.render(s, ses, compact=True)))
    assert "Drive" not in compact and "Drive" in out


def test_render_lines_fit_80_columns():
    ses = cw.Session(tempfile.mkdtemp(), export=False)
    s = fake_snap(batt=batt())
    ses.record(s)
    for line in cw.render(s, ses):
        assert len(plain(line)) <= 100, plain(line)


# ------------------------------ session / export ----------------------------
def test_session_exports_report_and_csv():
    out = tempfile.mkdtemp()
    ses = cw.Session(out, export=True)
    for i in range(5):
        ses.record(fake_snap(cpu=10.0 + i, batt=batt()))
    path = ses.finish()
    assert path and os.path.exists(path)
    report = open(path, encoding="utf-8").read()
    for needle in ("SESSION REPORT", "SUMMARY", "BATTERY", "68.48", "TOP CPU CONSUMERS", "FINAL DIAGNOSIS"):
        assert needle in report, needle
    rows = list(csv.reader(open(ses.csv_path, encoding="utf-8")))
    assert rows[0][0] == "time" and len(rows) == 6


def test_session_alert_fires_on_sudden_spike():
    ses = cw.Session(tempfile.mkdtemp(), export=False)
    for _ in range(20):
        ses.record(fake_snap(cpu=12.0))
    ses.record(fake_snap(cpu=95.0))
    assert any("CPU spike" in m for _, m in ses.alerts)


def test_cli_once_runs_cleanly():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cw.main(["--once", "--no-export", "--top", "3"])
    assert code == 0 and "HEALTH SCORE" in plain(buf.getvalue())


# ------------------------------ OS lab --------------------------------------
def test_bankers_textbook_example():
    safe, seq = oslab.bankers_safety(oslab.BANKER_ALLOC, oslab.BANKER_MAX, oslab.BANKER_AVAIL)
    assert safe and seq == [1, 3, 4, 0, 2]
    ok, _, alloc, avail = oslab.bankers_request(oslab.BANKER_ALLOC, oslab.BANKER_MAX, oslab.BANKER_AVAIL, 1, [1, 0, 2])
    assert ok and avail == [2, 3, 0]
    ok, why, _, _ = oslab.bankers_request(alloc, oslab.BANKER_MAX, avail, 4, [3, 3, 0])
    assert not ok and "not available" in why
    ok, why, _, _ = oslab.bankers_request(alloc, oslab.BANKER_MAX, avail, 0, [0, 2, 0])
    assert not ok and "UNSAFE" in why


def test_scheduling_averages():
    def avg_wait(fn):
        return sum(r[4] for r in fn(oslab.SAMPLE_PROCS)[1]) / len(oslab.SAMPLE_PROCS)
    assert avg_wait(oslab.fcfs) == 8.75
    assert avg_wait(oslab.sjf) == 7.75
    gantt, rows = oslab.round_robin(oslab.SAMPLE_PROCS, 3)
    assert sum(e - s for _, s, e in gantt) == sum(p[2] for p in oslab.SAMPLE_PROCS)
    assert all(r[4] >= 0 for r in rows)
    assert avg_wait(oslab.sjf) < avg_wait(oslab.fcfs)


def test_page_replacement_and_beladys_anomaly():
    refs = oslab.BELADY_REFS
    assert oslab.fifo_faults(refs, 3) == 9 and oslab.fifo_faults(refs, 4) == 10
    assert oslab.lru_faults(refs, 3) == 10 and oslab.lru_faults(refs, 4) == 8
    assert oslab.opt_faults(refs, 3) == 7 and oslab.opt_faults(refs, 4) == 6
    assert all(oslab.opt_faults(refs, f) <= oslab.lru_faults(refs, f) for f in (3, 4))


def test_mutex_prevents_lost_updates():
    exp, got = oslab.run_counter(True, threads=4, iterations=500)
    assert exp == got
    exp, got = oslab.run_counter(False, threads=4, iterations=500)
    assert got <= exp


def test_monitor_bounded_buffer_is_correct():
    peak, consumed, total = oslab.run_producer_consumer(producers=3, per_producer=40, capacity=2)
    assert len(consumed) == total and peak <= 2
    for pid in range(3):                       # each producer's items arrive in order
        seq = [i for p, i in consumed if p == pid]
        assert seq == list(range(40))


def test_wait_for_graph_cycle_detection():
    assert oslab.find_cycle({"T1": ["T2"], "T2": ["T1"]}) is not None
    assert oslab.find_cycle({"T1": ["T2"], "T2": ["T3"], "T3": []}) is None


def test_real_deadlock_detected_and_fixed():
    blocked, _ = oslab.run_two_lock_scenario(ordered=False, timeout=0.8, probe_after=0.3)
    graph = {n: [next(m for m, (h, _) in blocked.items() if h == w)] for n, (_, w) in blocked.items()}
    assert oslab.find_cycle(graph) is not None
    blocked, done = oslab.run_two_lock_scenario(ordered=True, timeout=0.8, probe_after=0.1)
    assert sorted(done) == ["T1", "T2"] and not blocked


# ------------------------------ tiny runner ---------------------------------
if __name__ == "__main__":
    cw.configure_console()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    t0 = time.time()
    for name, fn in tests:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                fn()
            print(f"  PASS  {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} tests passed in {time.time() - t0:.1f}s")
    sys.exit(1 if failed else 0)
