"""
AquaGuard - Raspberry Pi logger

Polls the host PC program (aquaguard_pc_3.py) and stores the data on the
Raspberry Pi SD card:
  ~/aquaguard_logs/sensors_YYYY-MM-DD.csv   (one row every POLL_SEC)
  ~/aquaguard_logs/events.csv               (alerts, emails, stream reconnects)
  ~/aquaguard_logs/snapshots/               (one picture per fish/water alert)
  ~/aquaguard_logs/pi_logger.log            (this script's own log)

Install:     pip3 install requests
Configure:   export PC_URL="http://<PC-IP>:5000"
             export API_KEY="<same key as in the PC program>"
Run:         python3 pi_logger.py
Background:  nohup python3 pi_logger.py > /dev/null 2>&1 &
"""
import csv
import os
import time
import shutil
import requests
from datetime import datetime

# ---------------- SETTINGS ----------------
# Set these as environment variables instead of hardcoding them.
PC_URL = os.getenv('PC_URL', 'http://192.168.1.50:5000')  # local IP of the PC (check with ipconfig)
API_KEY = os.getenv('API_KEY', 'CHANGE_ME_API_KEY')       # must match API_KEY in the PC program
POLL_SEC = 5
LOG_DIR = os.path.expanduser('~/aquaguard_logs')
SNAP_DIR = os.path.join(LOG_DIR, 'snapshots')
KEEP_DAYS = 30        # delete CSV files/snapshots older than this
MIN_FREE_MB = 200     # skip snapshots if free space is below this
# ------------------------------------------

os.makedirs(SNAP_DIR, exist_ok=True)
HDR = {'X-API-Key': API_KEY}
last_event_id = 0
last_run_id = None
pc_down_since = None


def plog(msg):
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(LOG_DIR, 'pi_logger.log'), 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass


def append_csv(path, header, row):
    new = not os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def free_mb():
    return shutil.disk_usage(LOG_DIR).free / (1024 * 1024)


def cleanup_old():
    cutoff = time.time() - KEEP_DAYS * 86400
    for base, _, files in os.walk(LOG_DIR):
        for fn in files:
            p = os.path.join(base, fn)
            if fn in ('events.csv', 'pi_logger.log'):
                continue
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except Exception:
                pass


def save_snapshot(tag):
    if free_mb() < MIN_FREE_MB:
        plog("Low disk space, snapshot skipped")
        return
    try:
        r = requests.get(PC_URL + '/api/frame', headers=HDR, timeout=8)
        if r.status_code == 200:
            fn = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{tag}.jpg"
            with open(os.path.join(SNAP_DIR, fn), 'wb') as f:
                f.write(r.content)
            plog(f"Snapshot saved: {fn}")
    except Exception as e:
        plog(f"Snapshot error: {e}")


def poll_once():
    global last_event_id, last_run_id
    r = requests.get(PC_URL + '/api/snapshot', headers=HDR, timeout=8)
    r.raise_for_status()
    d = r.json()

    # If the PC script restarts, event ids start again from 1
    rid = d.get('run_id')
    if rid != last_run_id:
        if last_run_id is not None:
            plog("PC script restarted - event counter reset")
        last_run_id = rid
        last_event_id = 0

    day = datetime.now().strftime('%Y-%m-%d')
    append_csv(
        os.path.join(LOG_DIR, f'sensors_{day}.csv'),
        ['time', 'temp_C', 'ph', 'turbidity_NTU', 'fish', 'status',
         'stream_ok', 'arduino'],
        [datetime.now().strftime('%H:%M:%S'), d['temp'], d['ph'], d['turb'],
         d['fish'], d['status'], d.get('stream_ok'), d['arduino']])

    # new events
    er = requests.get(PC_URL + '/api/events', headers=HDR,
                      params={'since': last_event_id}, timeout=8)
    er.raise_for_status()
    for ev in er.json():
        last_event_id = max(last_event_id, ev['id'])
        append_csv(os.path.join(LOG_DIR, 'events.csv'),
                   ['pc_id', 'time', 'kind', 'message'],
                   [ev['id'], ev['time'], ev['kind'], ev['message']])
        plog(f"EVENT [{ev['kind']}] {ev['message']}")
        if ev['kind'] in ('fish', 'water'):
            save_snapshot(ev['kind'])


def main():
    global pc_down_since
    plog(f"Pi logger started. PC: {PC_URL} Logs: {LOG_DIR}")
    last_clean = 0
    while True:
        try:
            poll_once()
            if pc_down_since:
                plog(f"PC connection restored (was down {int(time.time() - pc_down_since)} sec)")
                append_csv(os.path.join(LOG_DIR, 'events.csv'),
                           ['pc_id', 'time', 'kind', 'message'],
                           ['', datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                            'pi_logger', 'PC connection restored'])
                pc_down_since = None
        except Exception as e:
            if pc_down_since is None:
                pc_down_since = time.time()
                plog(f"Cannot connect to PC: {e}")
                append_csv(os.path.join(LOG_DIR, 'events.csv'),
                           ['pc_id', 'time', 'kind', 'message'],
                           ['', datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                            'pi_logger', 'PC unreachable'])
        if time.time() - last_clean > 3600:
            cleanup_old()
            last_clean = time.time()
        time.sleep(POLL_SEC)


if __name__ == '__main__':
    main()
