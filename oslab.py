#!/usr/bin/env python3
"""
oslab.py - CoreWatch OS Lab (CSE323)
Hands-on demos of the textbook topics that a *monitor* cannot show by itself:

  1. Mutual exclusion  : race condition vs mutex (lost updates) + monitor (producer/consumer)
  2. Deadlock          : real two-lock deadlock, wait-for-graph detection, lock-ordering fix
  3. Banker's algorithm: safe-state check and resource-request decisions
  4. CPU scheduling    : FCFS vs SJF vs Round Robin (Gantt chart + waiting/turnaround time)
  5. Page replacement  : FIFO vs LRU vs OPT, including Belady's anomaly

Run:  python oslab.py          (menu)
      python oslab.py --all    (run every demo)
      python CoreWatch.py --lab
"""
import sys
import threading
import time
from collections import deque

from tabulate import tabulate


# --------------------------------------------------------------------------- #
# 1. Mutual exclusion
# --------------------------------------------------------------------------- #
def run_counter(use_lock, threads=4, iterations=2000):
    """Each thread does counter += 1 as read / yield / write, which is exactly the
    window in which another thread can sneak in (the classic critical-section bug)."""
    counter = [0]
    lock = threading.Lock()

    def work():
        for _ in range(iterations):
            if use_lock:
                with lock:                       # entry section
                    tmp = counter[0]             # critical section
                    time.sleep(0)                # let the scheduler switch threads here
                    counter[0] = tmp + 1
            else:
                tmp = counter[0]
                time.sleep(0)
                counter[0] = tmp + 1

    pool = [threading.Thread(target=work) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    return threads * iterations, counter[0]


def demo_mutex():
    print("\n=== 1. MUTUAL EXCLUSION - race condition vs mutex ===")
    exp, got = run_counter(False)
    print(f" Without lock : expected {exp}, got {got}  -> {exp - got} updates LOST (race condition)")
    exp, got = run_counter(True)
    print(f" With mutex   : expected {exp}, got {got}  -> {'correct' if exp == got else 'BUG'}")
    print(" Lesson: the read-modify-write must be one atomic critical section.")


# --------------------------------------------------------------------------- #
# 1b. Monitor (bounded buffer = producer/consumer)
# --------------------------------------------------------------------------- #
class BoundedBuffer:
    """A monitor: shared data + one lock + condition variables. Only one thread is inside
    the monitor at a time; threads wait() on a condition instead of busy-waiting."""

    def __init__(self, capacity):
        self.items, self.capacity, self.max_seen = deque(), capacity, 0
        self.lock = threading.Lock()
        self.not_full = threading.Condition(self.lock)
        self.not_empty = threading.Condition(self.lock)

    def put(self, item):
        with self.lock:
            while len(self.items) == self.capacity:
                self.not_full.wait()
            self.items.append(item)
            self.max_seen = max(self.max_seen, len(self.items))
            self.not_empty.notify()

    def get(self):
        with self.lock:
            while not self.items:
                self.not_empty.wait()
            item = self.items.popleft()
            self.not_full.notify()
            return item


def run_producer_consumer(producers=2, per_producer=50, capacity=3):
    buf, consumed, total = BoundedBuffer(capacity), [], producers * per_producer

    def produce(pid):
        for i in range(per_producer):
            buf.put((pid, i))

    def consume():
        for _ in range(total):
            consumed.append(buf.get())

    pool = [threading.Thread(target=produce, args=(p,)) for p in range(producers)]
    pool.append(threading.Thread(target=consume))
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    return buf.max_seen, consumed, total


def demo_monitor():
    print("\n=== 1b. MONITOR - producer/consumer with a bounded buffer ===")
    peak, consumed, total = run_producer_consumer()
    print(f" 2 producers x 50 items, 1 consumer, buffer capacity 3")
    print(f" Consumed {len(consumed)}/{total} items, buffer never exceeded {peak} (limit 3)")
    print(" Lesson: a monitor = lock + condition variables; wait() releases the lock and sleeps (no busy waiting).")


# --------------------------------------------------------------------------- #
# 2. Deadlock
# --------------------------------------------------------------------------- #
def find_cycle(graph):
    """Detect a cycle in a wait-for graph {node: [nodes it waits for]}. Returns a list or None."""
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {n: WHITE for n in graph}
    stack = []

    def dfs(u):
        colour[u] = GREY
        stack.append(u)
        for v in graph.get(u, []):
            if colour.get(v, WHITE) == GREY:
                return stack[stack.index(v):] + [v]
            if colour.get(v, WHITE) == WHITE:
                found = dfs(v)
                if found:
                    return found
        stack.pop()
        colour[u] = BLACK
        return None

    for node in list(graph):
        if colour[node] == WHITE:
            found = dfs(node)
            if found:
                return found
    return None


def run_two_lock_scenario(ordered, timeout=1.0, probe_after=0.4):
    """T1 wants A then B. T2 wants B then A (deadlock-prone) or A then B (ordered fix).
    Each thread registers what it is waiting for BEFORE it blocks; the main thread takes
    a snapshot while both are stuck. The lock timeout only exists so the demo can end."""
    lock_a, lock_b = threading.Lock(), threading.Lock()
    barrier = threading.Barrier(2)
    waiting, done = {}, []                       # waiting: name -> (lock held, lock wanted)

    def worker(name, first, second, fn, sn):
        with first:
            if not ordered:
                barrier.wait()                   # both threads now hold their first lock
            waiting[name] = (fn, sn)
            got = second.acquire(timeout=timeout)
            if got:
                waiting.pop(name, None)
                second.release()
                done.append(name)

    t1 = threading.Thread(target=worker, args=("T1", lock_a, lock_b, "A", "B"))
    t2 = threading.Thread(target=worker, args=("T2",) + ((lock_a, lock_b, "A", "B") if ordered
                                                          else (lock_b, lock_a, "B", "A")))
    t1.start(); t2.start()
    time.sleep(probe_after)
    blocked = dict(waiting)                      # snapshot taken while the threads are stuck
    t1.join(); t2.join()
    return blocked, done


def demo_deadlock():
    print("\n=== 2. DEADLOCK - detect and prevent ===")
    blocked, _ = run_two_lock_scenario(ordered=False)
    print(" Scenario: T1 takes A then wants B; T2 takes B then wants A")
    holder = {held: name for name, (held, _) in blocked.items()}
    graph = {name: [holder[want]] for name, (_, want) in blocked.items() if want in holder}
    for name, (held, want) in blocked.items():
        print(f"   {name} holds {held}, waits for {want}")
    cycle = find_cycle(graph)
    if cycle:
        print(f" Wait-for graph {graph}  -> CYCLE {' -> '.join(cycle)}  => DEADLOCK")
    else:
        print(" No cycle found (timing luck) - run again.")
    print(" Four Coffman conditions present: mutual exclusion, hold-and-wait, no preemption, circular wait.")
    blocked, done = run_two_lock_scenario(ordered=True)
    print(f" Fix (break circular wait with a global lock order A<B): finished = {sorted(done)}, "
          f"deadlocked = {sorted(blocked) or 'none'}")


# --------------------------------------------------------------------------- #
# 3. Banker's algorithm
# --------------------------------------------------------------------------- #
def bankers_safety(alloc, maxm, avail):
    need = [[m - a for m, a in zip(mr, ar)] for mr, ar in zip(maxm, alloc)]
    work, finish, seq = list(avail), [False] * len(alloc), []
    progress = True
    while progress:
        progress = False
        for i in range(len(alloc)):
            if not finish[i] and all(n <= w for n, w in zip(need[i], work)):
                work = [w + a for w, a in zip(work, alloc[i])]
                finish[i] = True
                seq.append(i)
                progress = True
    return all(finish), seq


def bankers_request(alloc, maxm, avail, pid, req):
    """Returns (granted, reason, new_alloc, new_avail)."""
    need = [m - a for m, a in zip(maxm[pid], alloc[pid])]
    if any(r > n for r, n in zip(req, need)):
        return False, "exceeds the process's declared maximum", alloc, avail
    if any(r > a for r, a in zip(req, avail)):
        return False, "resources not available - process must wait", alloc, avail
    new_alloc = [row[:] for row in alloc]
    new_alloc[pid] = [a + r for a, r in zip(alloc[pid], req)]
    new_avail = [a - r for a, r in zip(avail, req)]
    safe, seq = bankers_safety(new_alloc, maxm, new_avail)
    if not safe:
        return False, "would leave the system in an UNSAFE state", alloc, avail
    return True, "safe sequence " + " -> ".join(f"P{i}" for i in seq), new_alloc, new_avail


BANKER_ALLOC = [[0, 1, 0], [2, 0, 0], [3, 0, 2], [2, 1, 1], [0, 0, 2]]
BANKER_MAX = [[7, 5, 3], [3, 2, 2], [9, 0, 2], [2, 2, 2], [4, 3, 3]]
BANKER_AVAIL = [3, 3, 2]


def demo_bankers():
    print("\n=== 3. BANKER'S ALGORITHM - deadlock avoidance ===")
    print(" 5 processes, resources A/B/C, Available =", BANKER_AVAIL)
    safe, seq = bankers_safety(BANKER_ALLOC, BANKER_MAX, BANKER_AVAIL)
    print(f" Initial state safe? {safe}  safe sequence: {' -> '.join(f'P{i}' for i in seq)}")
    alloc, avail = BANKER_ALLOC, BANKER_AVAIL
    for pid, req in [(1, [1, 0, 2]), (4, [3, 3, 0]), (0, [0, 2, 0])]:
        ok, why, alloc2, avail2 = bankers_request(alloc, BANKER_MAX, avail, pid, req)
        print(f" P{pid} requests {req}: {'GRANTED' if ok else 'DENIED'} - {why}")
        if ok:
            alloc, avail = alloc2, avail2


# --------------------------------------------------------------------------- #
# 4. CPU scheduling
# --------------------------------------------------------------------------- #
SAMPLE_PROCS = [("P1", 0, 8), ("P2", 1, 4), ("P3", 2, 9), ("P4", 3, 5)]   # (pid, arrival, burst)


def _metrics(procs, finish):
    rows = []
    for pid, arr, burst in procs:
        tat = finish[pid] - arr
        rows.append([pid, arr, burst, finish[pid], tat - burst, tat])
    return rows


def fcfs(procs):
    t, gantt, finish = 0, [], {}
    for pid, arr, burst in sorted(procs, key=lambda p: p[1]):
        t = max(t, arr)
        gantt.append((pid, t, t + burst))
        t += burst
        finish[pid] = t
    return gantt, _metrics(procs, finish)


def sjf(procs):
    pending, t, gantt, finish = sorted(procs, key=lambda p: p[1]), 0, [], {}
    while pending:
        ready = [p for p in pending if p[1] <= t]
        if not ready:
            t = pending[0][1]
            continue
        p = min(ready, key=lambda x: (x[2], x[1]))
        pending.remove(p)
        gantt.append((p[0], t, t + p[2]))
        t += p[2]
        finish[p[0]] = t
    return gantt, _metrics(procs, finish)


def round_robin(procs, quantum=3):
    procs_sorted = sorted(procs, key=lambda p: p[1])
    rem = {pid: burst for pid, _, burst in procs}
    ready, idx, t, gantt, finish = deque(), 0, 0, [], {}

    def admit(upto):
        nonlocal idx
        while idx < len(procs_sorted) and procs_sorted[idx][1] <= upto:
            ready.append(procs_sorted[idx][0])
            idx += 1

    admit(0)
    while ready or idx < len(procs_sorted):
        if not ready:
            t = procs_sorted[idx][1]
            admit(t)
            continue
        pid = ready.popleft()
        run = min(quantum, rem[pid])
        gantt.append((pid, t, t + run))
        t += run
        rem[pid] -= run
        admit(t)                                  # newcomers go ahead of the preempted process
        if rem[pid] > 0:
            ready.append(pid)
        else:
            finish[pid] = t
    return gantt, _metrics(procs, finish)


def gantt_text(gantt):
    bar = "|" + "|".join(f" {pid} " for pid, _, _ in gantt) + "|"
    marks, pos = f"{gantt[0][1]}", 0
    line = [f"{gantt[0][1]}"]
    for pid, s, e in gantt:
        cell = len(f" {pid} ") + 1
        line.append(" " * (cell - len(str(e))) + str(e))
    return bar + "\n" + "".join(line)


def demo_scheduling(procs=None, quantum=3):
    procs = procs or SAMPLE_PROCS
    print("\n=== 4. CPU SCHEDULING - FCFS vs SJF vs Round Robin ===")
    print(" Processes (pid, arrival, burst):", procs)
    summary = []
    for name, fn in (("FCFS", fcfs), ("SJF (non-preemptive)", sjf),
                     (f"Round Robin (q={quantum})", lambda p: round_robin(p, quantum))):
        gantt, rows = fn(procs)
        avg_w = sum(r[4] for r in rows) / len(rows)
        avg_t = sum(r[5] for r in rows) / len(rows)
        print(f"\n {name}\n {gantt_text(gantt)}")
        print(tabulate(rows, headers=["PID", "Arrival", "Burst", "Finish", "Waiting", "Turnaround"], tablefmt="simple"))
        summary.append([name, f"{avg_w:.2f}", f"{avg_t:.2f}"])
    print("\n" + tabulate(summary, headers=["Algorithm", "Avg waiting", "Avg turnaround"], tablefmt="simple",
                         disable_numparse=True))
    print(" Lesson: SJF minimises average waiting time but can starve long jobs; RR is fair but pays context switches.")


# --------------------------------------------------------------------------- #
# 5. Page replacement
# --------------------------------------------------------------------------- #
def fifo_faults(refs, frames):
    mem, queue, faults = set(), deque(), 0
    for r in refs:
        if r not in mem:
            faults += 1
            if len(mem) == frames:
                mem.discard(queue.popleft())
            mem.add(r)
            queue.append(r)
    return faults


def lru_faults(refs, frames):
    order, faults = [], 0                         # most recently used at the end
    for r in refs:
        if r in order:
            order.remove(r)
        else:
            faults += 1
            if len(order) == frames:
                order.pop(0)
        order.append(r)
    return faults


def opt_faults(refs, frames):
    mem, faults = [], 0
    for i, r in enumerate(refs):
        if r in mem:
            continue
        faults += 1
        if len(mem) < frames:
            mem.append(r)
            continue
        future = refs[i + 1:]
        victim = max(mem, key=lambda m: future.index(m) if m in future else len(future) + 1)
        mem[mem.index(victim)] = r
    return faults


BELADY_REFS = [1, 2, 3, 4, 1, 2, 5, 1, 2, 3, 4, 5]


def demo_paging():
    print("\n=== 5. PAGE REPLACEMENT - FIFO vs LRU vs OPT ===")
    print(" Reference string:", BELADY_REFS)
    rows = [[f, fifo_faults(BELADY_REFS, f), lru_faults(BELADY_REFS, f), opt_faults(BELADY_REFS, f)]
            for f in (3, 4)]
    print(tabulate(rows, headers=["Frames", "FIFO faults", "LRU faults", "OPT faults"], tablefmt="simple"))
    print(" Belady's anomaly: FIFO gets WORSE with 4 frames than with 3. LRU/OPT never do (stack algorithms).")


# --------------------------------------------------------------------------- #
DEMOS = [("Mutual exclusion (race vs mutex)", demo_mutex), ("Monitor (producer/consumer)", demo_monitor),
         ("Deadlock (detect + prevent)", demo_deadlock),
         ("Banker's algorithm", demo_bankers), ("CPU scheduling", demo_scheduling),
         ("Page replacement + Belady", demo_paging)]


def main():
    if "--all" in sys.argv:
        for _, fn in DEMOS:
            fn()
        return
    while True:
        print("\n===== CoreWatch OS Lab =====")
        for i, (name, _) in enumerate(DEMOS, 1):
            print(f" {i}. {name}")
        print(f" {len(DEMOS) + 1}. Run all      0. Back / quit")
        choice = input(" Choose: ").strip()
        if choice == "0":
            return
        if choice == str(len(DEMOS) + 1):
            for _, fn in DEMOS:
                fn()
        elif choice.isdigit() and 1 <= int(choice) <= len(DEMOS):
            DEMOS[int(choice) - 1][1]()
        else:
            print(" Invalid choice.")


if __name__ == "__main__":
    main()
