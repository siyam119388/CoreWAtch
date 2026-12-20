# CoreWatch v5.0 — Real-Time System Resource Monitor & Battery Diagnostic Tool
**CSE323 Operating Systems Design project**

CoreWatch live dashboard-এ CPU, memory, battery, disk, network দেখায়, তারপর *কেন* PC slow সেটা নিজে diagnose করে।
সাথে `oslab.py` আছে, যেখানে mutex, monitor, deadlock, Banker's, scheduling আর paging-এর demo চালানো যায়।

---

## 1. তোমার আগের version (SysPulse V4.0) থেকে কী কী বদলেছে

| আগে | এখন |
|---|---|
| Resource Hunter-এ `System Idle Process 712.9%` দেখাত | Idle process বাদ, আর CPU% প্রতি core হিসাবে normalise করা (100% = পুরো মেশিন)। এটা একটা বাস্তব bug fix |
| শুধু current মান | EWMA z-score দিয়ে **হঠাৎ spike alert** + sparkline history |
| শুধু battery health % | **Grade** (GOOD/FAIR/POOR/REPLACE), cycle count, discharge rate (W), **app-wise drain ranking** |
| শুধু সংখ্যা | **Health Score (0–100)** + সহজ ভাষায় **Diagnosis** ("RAM full, biggest: chrome.exe") |
| — | **Thrashing detector** (RAM full + page-fault storm) |
| — | Context switch/s, interrupt/s, process state, priority class |
| Ctrl+C-এ txt report | txt report **+ CSV time-series log** (Excel-এ graph বানানো যায়) |
| — | `--lab`: OS algorithm demo, `stress_test.py`: নিয়ন্ত্রিত load, 21টা automated test |

## 2. Setup (Windows 11)

```powershell
cd CSE323_Project
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```
Python 3.10+ লাগবে। Linux/macOS-এও চলে, তবে battery health, cycle আর per-process page fault শুধু Windows-এ পাওয়া যায়।

## 3. Run

```powershell
python CoreWatch.py                 # live dashboard (Ctrl+C = report export করে exit)
python CoreWatch.py --once          # একটা snapshot
python CoreWatch.py --compact       # ছোট window-এর জন্য
python CoreWatch.py -i 2 -n 8       # 2 সেকেন্ড refresh, top 8 app
python CoreWatch.py --duration 60   # 60 সেকেন্ড পর নিজে বন্ধ (demo-র জন্য ভালো)
python CoreWatch.py --lab           # OS Lab menu
python oslab.py --all               # সব lab demo একসাথে
```
Report আর CSV যায় `CoreWatch_Reports\` folder-এ। **Battery health "unavailable" দেখালে** terminal-টা Administrator হিসেবে খোলো।

## 4. Dashboard কীভাবে পড়বে

| Section | মানে | কোন OS topic |
|---|---|---|
| [1] Health Score | CPU, RAM, paging, battery মিলিয়ে ০–১০০ | — |
| [2] CPU & Scheduler | CPU%, প্রতি core, context switch/s, interrupt/s, process/thread সংখ্যা, state, priority | Scheduling, context switch, interrupts, process states |
| [3] Memory | RAM, page file, page fault/s | Virtual memory, paging, thrashing |
| [4] Battery | charge, health, cycle, discharge W, drain ranking | Power management, hardware abstraction |
| [5] Storage & I/O | drive table, disk R/W, network | File system, I/O subsystem |
| [6] Resource Hunter | top app (একই নামের process গুলো একসাথে) | Process management |
| [7] Diagnosis | নিয়মভিত্তিক ব্যাখ্যা + সাম্প্রতিক spike alert | — |

Health Score: 85+ EXCELLENT, 70+ GOOD, 50+ FAIR, তার নিচে POOR।

## 5. কী কী test করবে

### 5.1 Automated (২ সেকেন্ডে)
```powershell
python test_corewatch.py          # অথবা: python -m pytest -v
```
Test করা হয়: formatting, EWMA alert, health/diagnosis logic, battery grade (তোমার demo-র 68.48% → FAIR), drain attribution, live sampler, render, report/CSV export, Banker's, scheduling, paging (Belady), mutex, monitor, deadlock।

### 5.2 Manual — সামনে বসে দেখানোর test

CoreWatch এক terminal-এ চালাও, আরেকটায় stress চালাও।

| # | Test | কীভাবে | প্রত্যাশিত ফল |
|---|---|---|---|
| 1 | CPU spike | `python stress_test.py cpu --seconds 30` | CPU bar লাল, Diagnosis-এ `CPU saturated … python.exe`, alert `CPU spike` |
| 2 | Memory pressure | `python stress_test.py ram --mb 1500 --seconds 30` | RAM% বাড়ে, page fault/s বাড়ে, `High memory use` |
| 3 | Disk I/O | `python stress_test.py disk --seconds 20` | Disk W/R MB/s বাড়ে |
| 4 | সব একসাথে | `python stress_test.py all --seconds 40` | Health Score নামে, একাধিক alert |
| 5 | Battery drain | charger খুলে CPU stress চালাও | Discharge W বাড়ে, `Drain ranking` এ python.exe উপরে |
| 6 | Charger plug/unplug | charger লাগাও/খোলো | `plugged in` ↔ `on battery`, discharge বন্ধ/চালু |
| 7 | Idle bug fix | CoreWatch একা চালাও | কোনো app-এর CPU 100% এর বেশি নয়, Idle process নেই |
| 8 | Report | Ctrl+C চাপো | `CoreWatch_Reports\` এ `.txt` আর `.csv` তৈরি হয় |
| 9 | CSV graph | CSV Excel-এ খুলে cpu_pct-এ line chart | stress-এর সময় spike দেখা যায় |
| 10 | Task Manager তুলনা | পাশাপাশি খোলো | CPU% আর RAM% কাছাকাছি মিলবে (১-২% তফাত স্বাভাবিক) |
| 11 | Small window | window ছোট করো | `--compact` সাজেশন আসে, crash করে না |
| 12 | Desktop/battery নেই | `--once` | "No battery detected", crash নেই |

### 5.3 OS Lab
```powershell
python oslab.py --all
```
প্রত্যাশিত: lock ছাড়া counter ভুল (updates lost), lock সহ ঠিক; deadlock-এর wait-for graph-এ cycle; Banker's safe sequence `P1→P3→P4→P0→P2`; Avg waiting FCFS 8.75, SJF 7.75; FIFO 3 frame = 9 fault, 4 frame = 10 fault (Belady)।

## 6. .exe বানানো

```powershell
pip install pyinstaller
pyinstaller --onefile --name CoreWatch --hidden-import wmi --hidden-import win32com.client CoreWatch.py
```
`dist\CoreWatch.exe` তৈরি হবে। **Terminal থেকে চালাও** (double-click করলে বন্ধ হওয়ার সাথে সাথে window-ও বন্ধ হয়)। Window-র X চাপলে report export হয় না, তাই Ctrl+C দিয়ে বের হও।

## 7. CSE323 topics ↔ project

NSU-র CSE323 course page অনুযায়ী topics: *OS structure, asynchronism, mutual exclusion, deadlocks, monitors, process state transition, interrupts, context switching, real ও virtual storage management, processor scheduling, multi-processing*। তোমার sir-এর নির্দিষ্ট syllabus একটু আলাদা হতে পারে, তাই নিজের course outline-এর সাথে মিলিয়ে নিও।

| Topic | কোথায় আছে |
|---|---|
| OS structure | CoreWatch user-mode program, যা Windows API/WMI দিয়ে kernel counter পড়ে (user mode ↔ kernel mode, system call, hardware abstraction) |
| Process state transition | Dashboard-এ state count, on-CPU count, priority class |
| Interrupts | Interrupts/s counter ([2]) |
| Context switching | Context switches/s + sparkline ([2]); RR demo-তে Gantt chart |
| Processor scheduling | Priority class দেখা, `oslab` FCFS / SJF / Round Robin তুলনা |
| Multi-processing | প্রতি core-এর load, `stress_test.py` multiprocessing দিয়ে সব core চালায় |
| Asynchronism / concurrency | Thread count, race condition demo |
| Mutual exclusion | `oslab` race vs mutex |
| Monitors | `oslab` bounded buffer (lock + condition variable) |
| Deadlocks | `oslab` real deadlock + wait-for graph + Banker's algorithm |
| Real storage (RAM) | RAM bar, per-app RSS, memory hog |
| Virtual storage | Page file, page faults/s, thrashing detector, FIFO/LRU/OPT + Belady |
| File system / I/O | Drive table, disk read/write rate |

## 8. যে সীমাবদ্ধতাগুলো সৎভাবে বলবে

- **App-wise battery drain একটা অনুমান।** মাপা মোট discharge (W) কে CPU share অনুযায়ী ভাগ করা হয়েছে। Screen, Wi-Fi, GPU ধরা হয় না। এটা ranking, power meter নয়।
- Windows-এ process state প্রায় সবই `running` দেখায়, কারণ Windows Linux-এর মতো আলাদা state দেয় না।
- Battery health/cycle/discharge নির্ভর করে laptop-এর firmware ও WMI-এর উপর। কিছু মডেলে cycle count পাওয়া যায় না।
- Thrashing detector একটা heuristic (RAM ≥ 80% এবং page fault ≥ 5000/s), নিখুঁত প্রমাণ নয়।
- Alert threshold ঠিক করা আছে, config file নেই।

## 9. Viva-র সম্ভাব্য প্রশ্ন

1. **CPU% কীভাবে হিসাব হয়?** Process-এর CPU time এর পরিবর্তন ÷ elapsed time। Windows প্রতি core ধরে ১০০% পর্যন্ত দেয়, তাই core সংখ্যা দিয়ে ভাগ করে পুরো মেশিনের হিসাব বানাই।
2. **Idle process কেন বাদ?** ওটা "কেউ CPU চালাচ্ছে না" বোঝায়, আসল load নয়। আগের version-এ এটাই 712.9% দেখাচ্ছিল।
3. **Context switch কী, কেন costly?** CPU এক process থেকে আরেকটায় গেলে register ও state save/restore করতে হয় এবং cache ঠান্ডা হয়ে যায়।
4. **Thrashing কী?** RAM এত কম যে process-গুলো প্রায় পুরো সময় page fault সামলাতেই ব্যস্ত থাকে, কাজ এগোয় না।
5. **Deadlock-এর ৪ শর্ত?** Mutual exclusion, hold-and-wait, no preemption, circular wait। `oslab` এর lock-ordering fix circular wait ভাঙে।
6. **EWMA কেন?** একটা fixed threshold (যেমন CPU > 90%) স্বাভাবিক high load আর হঠাৎ spike আলাদা করতে পারে না। EWMA "সাধারণত যেমন থাকে" তার তুলনায় বিচার করে।
7. **Battery health কীভাবে পাও?** WMI (`root\WMI`) থেকে firmware-এর `FullChargedCapacity ÷ DesignedCapacity`।

## 10. ফাইল তালিকা

| ফাইল | কাজ |
|---|---|
| `CoreWatch.py` | মূল monitor |
| `oslab.py` | OS algorithm demo |
| `stress_test.py` | নিয়ন্ত্রিত load generator (RAM সীমিত, তাই নিরাপদ) |
| `test_corewatch.py` | 21টা automated test |
| `requirements.txt` | dependency |
