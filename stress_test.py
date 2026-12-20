#!/usr/bin/env python3
"""
stress_test.py - generate controlled load so you can WATCH CoreWatch react.

  python stress_test.py cpu  --seconds 30
  python stress_test.py ram  --seconds 30 --mb 800
  python stress_test.py disk --seconds 30
  python stress_test.py all  --seconds 40

Open CoreWatch in a second terminal first. Safety: RAM use is capped at 60% of the
memory that is free right now, so this cannot freeze a normal laptop.
"""
import argparse
import multiprocessing as mp
import os
import tempfile
import threading
import time

import psutil


def burn_cpu(stop_at):
    x = 0
    while time.time() < stop_at:
        x = (x * 31 + 7) % 1000003          # pure CPU work, no sleeping


def cpu_stress(seconds, workers=None):
    workers = workers or (psutil.cpu_count() or 1)
    stop_at = time.time() + seconds
    procs = [mp.Process(target=burn_cpu, args=(stop_at,)) for _ in range(workers)]
    for p in procs:
        p.start()
    print(f"[cpu ] {workers} busy processes for {seconds}s")
    return procs


def ram_stress(seconds, mb):
    cap = int(psutil.virtual_memory().available / 1024 / 1024 * 0.6)
    mb = min(mb, cap)
    print(f"[ram ] allocating ~{mb} MB in 50 MB steps (cap = 60% of free RAM = {cap} MB)")
    chunks = []
    stop_at = time.time() + seconds
    allocated = 0
    while allocated < mb and time.time() < stop_at:
        step = min(50, mb - allocated)
        block = bytearray(step * 1024 * 1024)
        for i in range(0, len(block), 4096):      # touch every page -> real page faults
            block[i] = 1
        chunks.append(block)
        allocated += step
        time.sleep(0.25)
    while time.time() < stop_at:
        time.sleep(0.2)
    del chunks
    print("[ram ] released")


def disk_stress(seconds):
    path = os.path.join(tempfile.gettempdir(), "corewatch_stress.bin")
    chunk = os.urandom(16 * 1024 * 1024)
    stop_at = time.time() + seconds
    print(f"[disk] writing/reading 16 MB blocks in {path}")
    try:
        while time.time() < stop_at:
            with open(path, "wb") as fh:
                for _ in range(4):
                    fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())
            with open(path, "rb") as fh:
                while fh.read(8 * 1024 * 1024):
                    pass
    finally:
        if os.path.exists(path):
            os.remove(path)
    print("[disk] temp file removed")


def main():
    ap = argparse.ArgumentParser(description="controlled load generator for CoreWatch demos")
    ap.add_argument("mode", choices=["cpu", "ram", "disk", "all"])
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--mb", type=int, default=800, help="RAM to allocate (capped for safety)")
    a = ap.parse_args()
    threads, procs = [], []
    if a.mode in ("cpu", "all"):
        procs = cpu_stress(a.seconds)
    if a.mode in ("ram", "all"):
        threads.append(threading.Thread(target=ram_stress, args=(a.seconds, a.mb)))
    if a.mode in ("disk", "all"):
        threads.append(threading.Thread(target=disk_stress, args=(a.seconds,)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for p in procs:
        p.join()
    print("Done - check CoreWatch alerts and the exported report.")


if __name__ == "__main__":
    mp.freeze_support()
    main()
