from ultralytics import YOLO
import cv2
import serial
import serial.tools.list_ports
import time
import csv
import html
import os
import smtplib
import threading
from collections import deque
from flask import Flask, jsonify, Response, request, redirect, session
from PIL import Image
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from pyngrok import ngrok

# ============================================================
# SETTINGS
# ============================================================
MODEL_TYPE   = r'E:\FYP\fish_farm\Models\Fish_Type_Detection.pt'
MODEL_HEALTH = r'E:\FYP\fish_farm\Models\Fish_Health_Goldfish.pt'
PI_STREAM    = 'http://10.226.9.113:8080/?action=stream'
ARDUINO_PORT = 'COM5'
GMAIL_USER   = 'qudoosshaikh93@gmail.com'
GMAIL_PASS   = 'jrnf uwmq ndml qkat'
ALERT_EMAIL  = 'qudoosshaikh93@gmail.com'

TYPE_CONF    = 0.50
MIN_BOX      = 0.08
ALERT_CD     = 600            # seconds, har alert type ka alag cooldown
DETECT_PAUSE = 1.5
DETECT_W, DETECT_H = 320, 240
STREAM_LOST_SEC = 3

TEMP_MIN = 18.0; TEMP_MAX = 28.0
PH_MIN   = 6.0;  PH_MAX   = 7.5
TURB_MAX = 300.0

DASHBOARD_PASSWORD = 'FYP'
NGROK_TOKEN  = '3K6sl2GMNSSecE4P4ak2EAc40VS_5ZWexuhuvnz1DNCiAVCoW'
SECRET_KEY   = 'aquaguard_fyp_secret_2026'
API_KEY      = 'aquaguard_pi_key_2026'     # Pi logger yehi key use karta hai

# ---------- DASHBOARD HEADER (yahan apni details likho) ----------
PROJECT_TITLE = 'AquaGuard: AI-Based Fish Health and Water Quality Monitoring System for Biofloc Tank'
SUPERVISOR    = 'Dr. Yasmeen Naz'
CO_SUPERVISOR = 'Engr. Shahnila Badar'
GROUP_MEMBERS = ['Abdul Qudoos (22ES052)', 'Abdul Qadeer (22ES078)', 'M. Moazam (22ES082)']
UNIVERSITY    = 'Mehran University of Engineering & Technology, Jamshoro'
# ------------------------------------------------------------------

SAMPLE_EVERY = 2.0            # seconds: graph / CSV sample interval
HISTORY_MAX  = 43200          # 2 sec x 43200 = 24 ghante
LOG_DIR      = r'E:\FYP\fish_farm\logs'
os.makedirs(LOG_DIR, exist_ok=True)

# ============================================================
# AUTO DETECT ARDUINO PORT
# ============================================================
def find_arduino_port():
    ports = serial.tools.list_ports.comports()
    for p in ports:
        print(f"Found port: {p.device} - {p.description}")
    for p in ports:
        if p.device == ARDUINO_PORT:
            return ARDUINO_PORT
    for p in ports:
        d = p.description
        if 'Arduino' in d or 'CH340' in d or 'USB Serial' in d:
            return p.device
    return ARDUINO_PORT

# ============================================================
# LOAD MODELS
# ============================================================
print("Loading models...")
model_type   = YOLO(MODEL_TYPE)
model_health = YOLO(MODEL_HEALTH)
print("Models loaded!")

# ============================================================
# GLOBAL STATE
# ============================================================
app             = Flask(__name__)
app.secret_key  = SECRET_KEY
lock            = threading.Lock()
processed_lock  = threading.Lock()
frame_lock      = threading.Lock()
alert_lock      = threading.Lock()
hist_lock       = threading.Lock()

raw_latest_frame = None
last_frame_time  = 0.0
last_dets        = []
last_alert       = {'fish': 0.0, 'water': 0.0}
processed_frame  = b''
temp       = 0.0
ph         = 7.0
turb       = 0.0
status_msg = "Scanning..."
status_col = "#888888"
arduino_status = "Connecting..."

history = deque(maxlen=HISTORY_MAX)     # (unix_time, temp, ph, turb)
events  = deque(maxlen=500)             # alert / status events
event_id = 0

H_COLORS = {
    'healthy': (46,  204, 113),
    'sick'   : (243, 156,  18),
    'dead'   : (231,  76,  60),
}

# ============================================================
# LOGIN / API KEY CHECK
# ============================================================
def check_login():
    if session.get('logged_in'):
        return None
    if request.headers.get('X-API-Key') == API_KEY:
        return None
    if request.path in ('/data', '/history', '/events') or request.path.startswith('/api/'):
        return Response('unauthorized', status=401)
    return redirect('/login')

# ============================================================
# EVENTS + CSV LOGGING (PC side)
# ============================================================
def add_event(kind, message):
    global event_id
    with hist_lock:
        event_id += 1
        ev = {'id': event_id,
              'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
              'kind': kind, 'message': message}
        events.append(ev)
    try:
        path = os.path.join(LOG_DIR, 'events.csv')
        new = not os.path.exists(path)
        with open(path, 'a', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            if new:
                w.writerow(['id', 'time', 'kind', 'message'])
            w.writerow([ev['id'], ev['time'], kind, message])
    except Exception as e:
        print(f"\nEvent log error: {e}")

def sampler_thread():
    """Har SAMPLE_EVERY second par sensor values history + CSV mein."""
    while True:
        time.sleep(SAMPLE_EVERY)
        if temp <= 0:          # Arduino se abhi koi valid reading nahi aayi
            continue
        now = time.time()
        with lock:
            n_fish = len(last_dets)
        with hist_lock:
            history.append((now, temp, ph, turb))
        try:
            day  = datetime.now().strftime('%Y-%m-%d')
            path = os.path.join(LOG_DIR, f'sensors_{day}.csv')
            new  = not os.path.exists(path)
            with open(path, 'a', newline='') as f:
                w = csv.writer(f)
                if new:
                    w.writerow(['time', 'temp_C', 'ph', 'turbidity_NTU',
                                'fish', 'status'])
                w.writerow([datetime.now().strftime('%H:%M:%S'),
                            f"{temp:.2f}", f"{ph:.2f}", f"{turb:.0f}",
                            n_fish, status_msg])
        except Exception as e:
            print(f"\nCSV error: {e}")

# ============================================================
# EMAIL
# ============================================================
def send_email(kind, subject, body):
    with alert_lock:
        if time.time() - last_alert[kind] < ALERT_CD:
            return
        last_alert[kind] = time.time()
    add_event(kind, subject)

    msg            = MIMEMultipart()
    msg['From']    = GMAIL_USER
    msg['To']      = ALERT_EMAIL
    msg['Subject'] = subject
    msg.attach(MIMEText(body, 'plain'))

    last_err = None
    for mode in ('ssl465', 'tls587'):
        try:
            if mode == 'ssl465':
                s = smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=20)
            else:
                s = smtplib.SMTP('smtp.gmail.com', 587, timeout=20)
                s.starttls()
            s.login(GMAIL_USER, GMAIL_PASS)
            s.sendmail(GMAIL_USER, ALERT_EMAIL, msg.as_string())
            s.quit()
            print(f"\nEmail sent ({mode}): {subject}")
            add_event('email', f"Email sent: {subject}")
            return
        except Exception as e:
            last_err = f"{mode}: {type(e).__name__} {str(e)[:60]}"
    print(f"\nEmail error: {last_err}")
    add_event('email_error', last_err)
    with alert_lock:
        # fail hone par 60 second baad dobara try (har 1.5 sec par nahi)
        last_alert[kind] = time.time() - ALERT_CD + 60

def send_fish_email(sick, dead):
    subject = "AQUAGUARD Fish Health Alert!"
    body = (
        f"AQUAGUARD ALERT!\n"
        f"Fish Health: PROBLEM DETECTED\n\n"
        f"Sick Fish: {sick}\nDead Fish: {dead}\n\n"
        f"Current Water Readings:\n"
        f"  Temp:      {temp:.2f} C\n"
        f"  pH:        {ph:.2f}\n"
        f"  Turbidity: {turb:.2f} NTU\n\n"
        f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Please check fish farm immediately!"
    )
    send_email('fish', subject, body)

def send_water_email(alerts):
    subject  = "Fish Farm BAD Water Quality Alert!"
    problems = '\n'.join([f"  - {a}" for a in alerts])
    body = (
        f"FISH FARM ALERT!\nWater Quality: BAD\n\n"
        f"Current Readings:\n"
        f"  Temp:      {temp:.2f} C\n"
        f"  pH:        {ph:.2f}\n"
        f"  Turbidity: {turb:.2f} NTU\n\n"
        f"Problems Detected:\n{problems}\n\n"
        f"Safe Ranges:\n"
        f"  Temp: {TEMP_MIN}-{TEMP_MAX} C\n"
        f"  pH:   {PH_MIN}-{PH_MAX}\n"
        f"  Turb: 0-{TURB_MAX} NTU\n\n"
        f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Please check fish farm immediately!"
    )
    send_email('water', subject, body)

# ============================================================
# SENSOR THREAD
# ============================================================
def sensor_thread():
    global temp, ph, turb, arduino_status
    port = find_arduino_port()
    print(f"\nTrying Arduino on: {port}")
    while True:
        try:
            ar = serial.Serial(port, 9600, timeout=2)
            time.sleep(3)
            ar.flushInput()
            arduino_status = f"Connected: {port}"
            print(f"\nArduino connected: {port}")
            while True:
                try:
                    line = ar.readline().decode('utf-8').strip()
                    if line:
                        parts = line.split(',')
                        if len(parts) == 3:
                            t = float(parts[0]); p = float(parts[1]); u = float(parts[2])
                            if t != -127.0:
                                temp = t
                            ph   = p
                            turb = u
                except (serial.SerialException, OSError):
                    raise
                except Exception:
                    pass
        except Exception as e:
            arduino_status = f"Error: {str(e)[:30]}"
            print(f"\nArduino error: {e}\nRetrying in 5 seconds...")
            time.sleep(5)
            ports = serial.tools.list_ports.comports()
            if ports:
                port = ports[0].device

# ============================================================
# STREAM GRABBER THREAD
# ============================================================
def stream_grabber_thread():
    global raw_latest_frame, last_frame_time
    while True:
        print(f"\nConnecting to stream: {PI_STREAM}")
        cap = cv2.VideoCapture(PI_STREAM)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000)
        cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 4000)
        print(f"Read timeout (ms): {cap.get(cv2.CAP_PROP_READ_TIMEOUT_MSEC)}")
        while cap.isOpened():
            ret, frame = cap.read()
            if not ret or frame is None:
                print("\nStream read failed - forcing reconnect...")
                print("[RECONNECT]")
                add_event('stream', 'Stream reconnect')
                break
            with frame_lock:
                raw_latest_frame = frame
                last_frame_time  = time.time()
        cap.release()
        time.sleep(1.0)

# ============================================================
# DETECTION THREAD
# ============================================================
cycle_log = []

def detection_thread():
    global last_dets, status_msg, status_col, processed_frame
    print("Detection thread starting...")
    last_detect_time = 0

    while True:
        with frame_lock:
            frame = None if raw_latest_frame is None else raw_latest_frame.copy()
            ftime = last_frame_time
        if frame is None:
            time.sleep(0.05)
            continue

        try:
            oh, ow = frame.shape[:2]
            now = time.time()
            stream_lost = (now - ftime) > STREAM_LOST_SEC

            if stream_lost:
                status_msg = "Camera stream lost - reconnecting..."
                status_col = "#E74C3C"
                with lock:
                    last_dets = []

            elif now - last_detect_time >= DETECT_PAUSE:
                last_detect_time = now
                t_cycle = time.time()

                small = cv2.resize(frame, (DETECT_W, DETECT_H))
                sx = ow / DETECT_W
                sy = oh / DETECT_H
                pil = Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))

                res   = model_type(pil, verbose=False, conf=TYPE_CONF)
                boxes = res[0].boxes
                dets  = []

                if boxes is not None and len(boxes) > 0:
                    full_rgb = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                    for box in boxes:
                        cls_id = int(box.cls[0])
                        conf   = float(box.conf[0])
                        name   = model_type.names[cls_id]
                        x1, y1, x2, y2 = box.xyxy[0].tolist()
                        x1 *= sx; y1 *= sy; x2 *= sx; y2 *= sy
                        if (x2-x1) < ow*MIN_BOX or (y2-y1) < oh*MIN_BOX:
                            continue
                        pad  = 8
                        crop = full_rgb.crop((max(0, int(x1)-pad), max(0, int(y1)-pad),
                                              min(ow, int(x2)+pad), min(oh, int(y2)+pad)))
                        hr = model_health(crop, verbose=False)
                        hp = hr[0].probs
                        dets.append({
                            'type'  : name,
                            'tconf' : round(conf * 100),
                            'health': hr[0].names[hp.top1],
                            'hconf' : round(hp.top1conf.item() * 100),
                            'box'   : (int(x1), int(y1), int(x2), int(y2)),
                        })

                with lock:
                    last_dets = dets

                cycle_log.append((time.time() - t_cycle) * 1000)
                if len(cycle_log) % 50 == 0:
                    print(f"\n[timing] avg detection cycle (last 50): "
                          f"{sum(cycle_log[-50:])/50:.0f} ms")

                sick_c  = sum(1 for d in dets if d['health'] == 'sick')
                dead_c  = sum(1 for d in dets if d['health'] == 'dead')
                total_c = len(dets)

                if dead_c > 0:
                    status_msg = f"ALERT! DEAD FISH: {dead_c}"
                    status_col = "#E74C3C"
                    threading.Thread(target=send_fish_email,
                        args=(sick_c, dead_c), daemon=True).start()
                elif sick_c > 0:
                    status_msg = f"ALERT! SICK FISH: {sick_c}"
                    status_col = "#F39C12"
                    threading.Thread(target=send_fish_email,
                        args=(sick_c, 0), daemon=True).start()
                elif total_c > 0:
                    status_msg = f"All Fish Healthy ({total_c})"
                    status_col = "#2ECC71"
                else:
                    status_msg = "Scanning for fish..."
                    status_col = "#888888"

                if temp > 0:
                    walerts = []
                    if temp < TEMP_MIN:
                        walerts.append(f"Temp LOW: {temp:.1f}C (Min:{TEMP_MIN})")
                    elif temp > TEMP_MAX:
                        walerts.append(f"Temp HIGH: {temp:.1f}C (Max:{TEMP_MAX})")
                    if ph != 7.0:
                        if ph < PH_MIN:
                            walerts.append(f"pH LOW: {ph:.2f} (Min:{PH_MIN})")
                        elif ph > PH_MAX:
                            walerts.append(f"pH HIGH: {ph:.2f} (Max:{PH_MAX})")
                    if turb > TURB_MAX:
                        walerts.append(f"Turbidity HIGH: {turb:.0f} (Max:{TURB_MAX})")
                    if walerts:
                        threading.Thread(target=send_water_email,
                            args=(walerts,), daemon=True).start()

            with lock:
                current_dets = list(last_dets)

            draw = frame.copy()
            for det in current_dets:
                x1, y1, x2, y2 = det['box']
                hc = H_COLORS.get(det['health'], (255, 255, 255))
                cv2.rectangle(draw, (x1, y1), (x2, y2), hc, 2)

                lbl_t = f"{det['type'].upper()} {det['tconf']}%"
                (tw, th), _ = cv2.getTextSize(lbl_t, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
                ty = max(y1-4, th+4)
                cv2.rectangle(draw, (x1, ty-th-4), (x1+tw+8, ty+4), (0, 0, 0), -1)
                cv2.putText(draw, lbl_t, (x1+4, ty),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 230, 100), 2)

                lbl_h = f"{det['health'].upper()} {det['hconf']}%"
                (bw, bh), _ = cv2.getTextSize(lbl_h, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
                cv2.rectangle(draw, (x1, y2), (x1+bw+8, y2+bh+8), (0, 0, 0), -1)
                cv2.putText(draw, lbl_h, (x1+4, y2+bh+2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, hc, 2)

            cv2.rectangle(draw, (0, 0), (ow, 32), (0, 0, 0), -1)
            cv2.putText(draw,
                f"T:{temp:.1f}C  pH:{ph:.2f}  Turb:{turb:.0f}  |  "
                f"{datetime.now().strftime('%H:%M:%S')}",
                (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (100, 220, 255), 2)

            sc_map = {"#E74C3C": (60, 76, 231), "#F39C12": (18, 156, 243),
                      "#2ECC71": (46, 204, 113), "#888888": (128, 128, 128)}
            sc = sc_map.get(status_col, (128, 128, 128))
            cv2.rectangle(draw, (0, oh-32), (ow, oh), (0, 0, 0), -1)
            cv2.putText(draw, status_msg, (8, oh-10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, sc, 2)

            if stream_lost:
                msg = "STREAM LOST"
                (mw, mh), _ = cv2.getTextSize(msg, cv2.FONT_HERSHEY_SIMPLEX, 1.2, 3)
                cx = max(0, (ow - mw) // 2)
                cy = oh // 2
                cv2.rectangle(draw, (cx-12, cy-mh-12), (cx+mw+12, cy+12), (0, 0, 0), -1)
                cv2.putText(draw, msg, (cx, cy),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (60, 76, 231), 3)

            _, jpg = cv2.imencode('.jpg', draw, [cv2.IMWRITE_JPEG_QUALITY, 75])
            with processed_lock:
                processed_frame = jpg.tobytes()

            print(f"\rFish:{len(current_dets)} | T:{temp:.1f}C pH:{ph:.2f} "
                  f"Turb:{turb:.0f} | Arduino:{arduino_status[:15]} | "
                  f"Stream:{'LOST' if stream_lost else 'OK'}   ",
                  end='', flush=True)

        except Exception as e:
            print(f"\nDetection error: {e}")

        time.sleep(0.03)

# ============================================================
# FLASK ROUTES
# ============================================================
LOGIN_HTML = '''<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AquaGuard - Sign in</title>
<style>
:root{--bg:#F5F8F7;--surface:#fff;--border:#DCE6E3;--ink:#12201C;--muted:#6E7C78;--teal:#0E7C66;--teal-dark:#0A5C4C;--red:#A6362F}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:36px 34px 30px;width:330px;box-shadow:0 14px 36px -22px rgba(14,60,50,.28)}
h1{font-family:Georgia,serif;font-size:22px;font-weight:600;margin-bottom:4px}
.sub{font-size:12.5px;color:var(--muted);margin-bottom:26px}
label{font-size:12px;color:var(--muted);display:block;margin-bottom:6px}
input{width:100%;padding:11px 13px;border-radius:9px;border:1px solid var(--border);background:var(--bg);font-size:14.5px;outline:none}
input:focus{border-color:var(--teal);background:#fff}
button{width:100%;margin-top:16px;padding:11px;border:none;border-radius:9px;background:var(--teal);color:#fff;font-size:14.5px;font-weight:600;cursor:pointer}
button:hover{background:var(--teal-dark)}
.error{color:var(--red);font-size:12.5px;margin-top:14px;text-align:center}
.foot{margin-top:22px;text-align:center;font-size:11px;color:#9DA9A5}
</style></head><body>
<div class="card">
<h1>AquaGuard</h1>
<p class="sub">AI-assisted monitoring for the biofloc tank</p>
<form method="POST">
<label for="pw">Dashboard password</label>
<input id="pw" type="password" name="password" placeholder="Enter password" autofocus>
<button type="submit">Sign in</button>
</form>
{{ERROR}}
<p class="foot">MUET Jamshoro &mdash; Final Year Project 2026</p>
</div></body></html>'''

@app.route('/login', methods=['GET', 'POST'])
def login():
    error = ''
    if request.method == 'POST':
        if request.form.get('password') == DASHBOARD_PASSWORD:
            session['logged_in'] = True
            return redirect('/')
        error = '<p class="error">Wrong password. Please try again.</p>'
    return LOGIN_HTML.replace('{{ERROR}}', error)

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')

@app.route('/detection_stream')
def detection_stream():
    check = check_login()
    if check: return check
    def generate():
        while True:
            with processed_lock:
                fb = processed_frame
            if fb:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + fb + b'\r\n')
            time.sleep(0.05)
    return Response(generate(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/api/frame')
def api_frame():
    check = check_login()
    if check: return check
    with processed_lock:
        fb = processed_frame
    if not fb:
        return Response('no frame', status=503)
    return Response(fb, mimetype='image/jpeg')

def build_data():
    with lock:
        dets = list(last_dets)
    return {
        'temp'   : f"{temp:.1f}",
        'ph'     : f"{ph:.2f}",
        'turb'   : f"{turb:.0f}",
        'fish'   : len(dets),
        'status' : status_msg,
        'color'  : status_col,
        'time'   : datetime.now().strftime('%H:%M:%S'),
        'arduino': arduino_status,
        'dets'   : [{'type': d['type'], 'tconf': d['tconf'],
                     'health': d['health'], 'hconf': d['hconf']} for d in dets],
    }

@app.route('/data')
def data():
    check = check_login()
    if check: return check
    return jsonify(build_data())

@app.route('/api/snapshot')
def api_snapshot():
    check = check_login()
    if check: return check
    d = build_data()
    d['stream_ok'] = (time.time() - last_frame_time) <= STREAM_LOST_SEC
    d['timestamp'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    return jsonify(d)

@app.route('/history')
def history_route():
    check = check_login()
    if check: return check
    minutes = request.args.get('minutes', default=30, type=float)
    since   = time.time() - minutes * 60
    with hist_lock:
        rows = [r for r in history if r[0] >= since]
    # zyada points ho to downsample (max ~600 points)
    step = max(1, len(rows) // 600)
    rows = rows[::step]
    return jsonify({
        't': [r[0] for r in rows],
        'temp': [round(r[1], 2) for r in rows],
        'ph':   [round(r[2], 2) for r in rows],
        'turb': [round(r[3], 0) for r in rows],
    })

@app.route('/events')
@app.route('/api/events')
def events_route():
    check = check_login()
    if check: return check
    since_id = request.args.get('since', default=0, type=int)
    with hist_lock:
        out = [e for e in events if e['id'] > since_id]
    return jsonify(out)

@app.route('/')
def index():
    check = check_login()
    if check: return check
    e = html.escape
    return (DASHBOARD_HTML
            .replace('{{UNIVERSITY}}', e(UNIVERSITY))
            .replace('{{TITLE}}', e(PROJECT_TITLE))
            .replace('{{SUP}}', e(SUPERVISOR))
            .replace('{{COSUP}}', e(CO_SUPERVISOR))
            .replace('{{MEMBERS}}', '<br>'.join(e(m) for m in GROUP_MEMBERS)))

DASHBOARD_HTML = r'''<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AquaGuard</title>
<style>
:root{--bg:#F5F8F7;--surface:#fff;--border:#DCE6E3;--ink:#12201C;--muted:#6E7C78;--faint:#9DA9A5;
--teal:#0E7C66;--teal-fill:#E4F2EE;--teal-dark:#0A5C4C;--amber:#B8622A;--red:#A6362F;--r:14px;--rs:8px}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font-family:-apple-system,"Segoe UI",Roboto,Arial,sans-serif;padding:28px 24px 40px;min-height:100vh}
.wrap{max-width:1120px;margin:0 auto}
.proj{background:var(--surface);border:1px solid var(--border);border-top:4px solid var(--teal);border-radius:var(--r);padding:20px 24px;margin-bottom:22px;text-align:center;box-shadow:0 10px 28px -20px rgba(14,60,50,.35)}
.proj .uni{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
.proj .ptitle{font-family:Georgia,serif;font-size:21px;font-weight:600;line-height:1.3;color:var(--ink);max-width:820px;margin:0 auto 14px}
.proj .people{display:flex;justify-content:center;gap:34px;flex-wrap:wrap;border-top:1px solid var(--bg);padding-top:14px}
.proj .pb{font-size:13px;text-align:left}
.proj .pb .k{font-size:11px;color:var(--faint);text-transform:uppercase;letter-spacing:.05em;margin-bottom:3px}
.proj .pb .n{font-weight:600;color:var(--teal-dark);line-height:1.5}
.proj .pb .n.m{color:var(--ink)}
header{display:flex;align-items:flex-end;justify-content:space-between;margin-bottom:22px;flex-wrap:wrap;gap:14px}
h1{font-family:Georgia,serif;font-size:25px;font-weight:600;line-height:1.1}
.tag{font-size:12.5px;color:var(--muted);margin-top:2px}
.hr{display:flex;align-items:center;gap:16px}
.live{display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted)}
.live .dot{width:7px;height:7px;border-radius:50%;background:var(--teal);box-shadow:0 0 0 3px var(--teal-fill)}
.logout{font-size:12.5px;color:var(--muted);text-decoration:none;border:1px solid var(--border);border-radius:var(--rs);padding:6px 12px;background:var(--surface)}
.logout:hover{color:var(--red);border-color:var(--red)}
.grid{display:grid;grid-template-columns:1.55fr 1fr;gap:18px;align-items:start}
@media(max-width:860px){.grid{grid-template-columns:1fr}}
.video{background:#0B1210;border-radius:var(--r);overflow:hidden;border:1px solid var(--border)}
.video .frame{aspect-ratio:4/3;background:#0B1210}
.video img{width:100%;height:100%;object-fit:cover;display:block}
.cap{display:flex;justify-content:space-between;padding:10px 14px;font-size:12px;color:#B9CFC8;border-top:1px solid rgba(255,255,255,.08)}
.col{display:flex;flex-direction:column;gap:14px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:16px 20px}
.status{border-left:4px solid var(--teal)}
.lbl{font-size:12px;color:var(--muted);margin-bottom:4px}
.big{font-size:19px;font-weight:650;color:var(--teal-dark);line-height:1.25}
.small{font-size:11.5px;color:var(--faint);margin-top:6px}
.cards3{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.mini{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:12px 14px}
.mini .v{font-size:21px;font-weight:650;margin-top:2px}
.mini.bad .v{color:var(--red)}
.fish{display:flex;justify-content:space-between;align-items:center}
.fish .v{font-size:22px;font-weight:650}
.row{display:flex;justify-content:space-between;align-items:center;padding:10px 12px;border-radius:var(--rs);background:var(--bg);margin-bottom:8px;border-left:3px solid var(--teal)}
.row.sick{border-left-color:var(--amber)}.row.dead{border-left-color:var(--red)}
.row .who{font-size:13px;font-weight:600}.row .who span{font-weight:400;color:var(--muted)}
.row .cond{font-size:12.5px;font-weight:650;color:var(--teal-dark)}
.row.sick .cond{color:var(--amber)}.row.dead .cond{color:var(--red)}
.empty{font-size:12.5px;color:var(--faint);text-align:center;padding:14px 0}
.ev{font-size:12px;padding:6px 0;border-top:1px solid var(--bg);color:var(--muted)}
.ev b{color:var(--ink);font-weight:600}
.charts{margin-top:22px}
.chead{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:10px}
.chead h2{font-size:15px;font-weight:650}
.rng button{font-size:12px;border:1px solid var(--border);background:var(--surface);color:var(--muted);padding:5px 11px;border-radius:var(--rs);cursor:pointer;margin-left:4px}
.rng button.on{background:var(--teal);border-color:var(--teal);color:#fff}
.cgrid{display:grid;grid-template-columns:1fr;gap:14px}
.chart{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:14px 16px 10px}
.chart .t{display:flex;justify-content:space-between;font-size:13px;margin-bottom:6px}
.chart .t b{font-weight:650}.chart .t span{color:var(--muted);font-size:12px}
canvas{width:100%;height:190px;display:block}
footer{text-align:center;font-size:11.5px;color:var(--faint);margin-top:26px}
</style></head><body>
<div class="wrap">
<div class="proj">
<div class="uni">{{UNIVERSITY}}</div>
<div class="ptitle">{{TITLE}}</div>
<div class="people">
<div class="pb"><div class="k">Supervisor</div><div class="n">{{SUP}}</div></div>
<div class="pb"><div class="k">Co-Supervisor</div><div class="n">{{COSUP}}</div></div>
<div class="pb"><div class="k">Group Members</div><div class="n m">{{MEMBERS}}</div></div>
</div></div>
<header>
<div><h1>AquaGuard</h1><p class="tag">AI-assisted monitoring for the biofloc tank</p></div>
<div class="hr"><div class="live"><span class="dot"></span>Live</div><a href="/logout" class="logout">Log out</a></div>
</header>

<div class="grid">
<div class="video">
<div class="frame"><img src="/detection_stream" alt="Live tank feed"></div>
<div class="cap"><span id="vt">--:--:--</span><span id="va">Arduino: connecting...</span></div>
</div>
<div class="col">
<div class="card status" id="sc"><div class="lbl">Tank status</div>
<div class="big" id="st">Connecting...</div><div class="small" id="stt">Updated --:--:--</div></div>
<div class="cards3">
<div class="mini" id="mt"><div class="lbl">Temperature</div><div class="v" id="tv">--</div></div>
<div class="mini" id="mp"><div class="lbl">pH</div><div class="v" id="pv">--</div></div>
<div class="mini" id="mu"><div class="lbl">Turbidity</div><div class="v" id="uv">--</div></div>
</div>
<div class="card fish"><div class="lbl" style="margin:0">Fish detected</div><div class="v" id="fv">0</div></div>
<div class="card"><div class="lbl">Detection log</div><div id="dl"><div class="empty">Waiting...</div></div></div>
<div class="card"><div class="lbl">Recent alerts</div><div id="ev"><div class="empty">No alerts yet</div></div></div>
</div>
</div>

<div class="charts">
<div class="chead"><h2>Water quality history</h2>
<div class="rng" id="rng">
<button data-m="5">5 min</button><button data-m="30" class="on">30 min</button>
<button data-m="60">1 hour</button><button data-m="360">6 hours</button><button data-m="1440">24 hours</button>
</div></div>
<div class="cgrid">
<div class="chart"><div class="t"><b>Temperature (&deg;C)</b><span id="rt">safe 18 - 28</span></div><canvas id="ct"></canvas></div>
<div class="chart"><div class="t"><b>pH</b><span id="rp">safe 6.5 - 7.5</span></div><canvas id="cp"></canvas></div>
<div class="chart"><div class="t"><b>Turbidity (NTU)</b><span id="ru">safe 0 - 300</span></div><canvas id="cu"></canvas></div>
</div></div>

<footer>MUET Jamshoro &mdash; Final Year Project 2026</footer>
</div>

<script>
var CFG={
 t:{k:'temp',min:18,max:28,lo:10,hi:40,col:'#0E7C66'},
 p:{k:'ph',  min:6.0,max:7.5,lo:4,hi:10,col:'#2B6CB0'},
 u:{k:'turb',min:0, max:350,lo:0, hi:500,col:'#B8622A'}
};
var minutes=30;

function drawChart(id,cfg,ts,vals){
 var cv=document.getElementById(id), dpr=window.devicePixelRatio||1;
 var W=cv.clientWidth,H=cv.clientHeight;
 cv.width=W*dpr;cv.height=H*dpr;
 var g=cv.getContext('2d');g.scale(dpr,dpr);g.clearRect(0,0,W,H);
 var L=44,R=10,T=8,B=22,pw=W-L-R,ph=H-T-B;
 var lo=cfg.min,hi=cfg.max;
 if(vals.length){
  lo=Math.min(lo,Math.min.apply(null,vals));
  hi=Math.max(hi,Math.max.apply(null,vals));
 }
 var pad=(hi-lo)*0.12||1;lo-=pad;hi+=pad;
 if(cfg.k==='turb'&&lo<0)lo=0;
 function Y(v){return T+ph-((v-lo)/(hi-lo))*ph;}
 // safe band
 g.fillStyle='#E4F2EE';
 g.fillRect(L,Y(Math.min(cfg.max,hi)),pw,Y(Math.max(cfg.min,lo))-Y(Math.min(cfg.max,hi)));
 // grid + y labels
 g.strokeStyle='#E9EEEC';g.fillStyle='#6E7C78';g.font='11px sans-serif';g.lineWidth=1;
 for(var i=0;i<=4;i++){
  var v=lo+(hi-lo)*i/4,y=Y(v);
  g.beginPath();g.moveTo(L,y);g.lineTo(L+pw,y);g.stroke();
  g.textAlign='right';g.fillText(v.toFixed(hi-lo<20?1:0),L-6,y+4);
 }
 if(!ts.length){g.textAlign='center';g.fillStyle='#9DA9A5';
  g.fillText('No data yet',L+pw/2,T+ph/2);return;}
 var t0=ts[0],t1=ts[ts.length-1]; if(t1==t0)t1=t0+1;
 function X(t){return L+((t-t0)/(t1-t0))*pw;}
 // x labels
 g.textAlign='center';g.fillStyle='#6E7C78';
 for(var j=0;j<=4;j++){
  var tt=t0+(t1-t0)*j/4,d=new Date(tt*1000);
  g.fillText(d.toTimeString().substr(0,minutes<=30?8:5),X(tt),H-6);
 }
 // line
 g.strokeStyle=cfg.col;g.lineWidth=2;g.beginPath();
 for(var n=0;n<ts.length;n++){
  var x=X(ts[n]),y=Y(vals[n]);
  if(n==0)g.moveTo(x,y);else g.lineTo(x,y);
 }
 g.stroke();
 // last point
 var lx=X(ts[ts.length-1]),ly=Y(vals[vals.length-1]);
 var lv=vals[vals.length-1];
 g.fillStyle=(lv<cfg.min||lv>cfg.max)?'#A6362F':cfg.col;
 g.beginPath();g.arc(lx,ly,4,0,6.283);g.fill();
}

function loadHistory(){
 fetch('/history?minutes='+minutes).then(function(r){return r.json();}).then(function(h){
  drawChart('ct',CFG.t,h.t,h.temp);
  drawChart('cp',CFG.p,h.t,h.ph);
  drawChart('cu',CFG.u,h.t,h.turb);
 }).catch(function(e){console.warn(e);});
}

function setMini(id,val,cfg,text){
 var el=document.getElementById(id);
 el.querySelector('.v').textContent=text;
 var v=parseFloat(val);
 if(v<cfg.min||v>cfg.max)el.classList.add('bad');else el.classList.remove('bad');
}

function refresh(){
 fetch('/data').then(function(r){
  if(r.redirected){location.href='/login';return null;}return r.json();
 }).then(function(d){
  if(!d)return;
  document.getElementById('st').textContent=d.status;
  document.getElementById('stt').textContent='Updated '+d.time;
  document.getElementById('vt').textContent=d.time;
  document.getElementById('va').textContent='Arduino: '+d.arduino;
  var c=d.color==='#E74C3C'?'#A6362F':d.color==='#F39C12'?'#B8622A':'#0E7C66';
  document.getElementById('sc').style.borderLeftColor=c;
  document.getElementById('st').style.color=c;
  setMini('mt',d.temp,CFG.t,d.temp+' \u00B0C');
  setMini('mp',d.ph,CFG.p,d.ph);
  setMini('mu',d.turb,CFG.u,d.turb+' NTU');
  document.getElementById('fv').textContent=d.fish;
  var dl=document.getElementById('dl');
  if(!d.dets||!d.dets.length){dl.innerHTML='<div class="empty">No fish detected</div>';}
  else{dl.innerHTML='';d.dets.forEach(function(x,i){
   var r=document.createElement('div');r.className='row '+x.health;
   r.innerHTML='<div class="who">Fish '+(i+1)+' <span>'+x.type+' '+x.tconf+'%</span></div><div class="cond">'+x.health+' '+x.hconf+'%</div>';
   dl.appendChild(r);});}
 }).catch(function(e){console.warn(e);});
}

function loadEvents(){
 fetch('/events').then(function(r){return r.json();}).then(function(list){
  var el=document.getElementById('ev');
  var a=list.filter(function(e){return e.kind==='fish'||e.kind==='water'||e.kind==='stream';}).slice(-6).reverse();
  if(!a.length){el.innerHTML='<div class="empty">No alerts yet</div>';return;}
  el.innerHTML=a.map(function(e){return '<div class="ev"><b>'+e.time.substr(11)+'</b> &nbsp;'+e.message+'</div>';}).join('');
 }).catch(function(){});
}

document.getElementById('rng').addEventListener('click',function(e){
 if(e.target.tagName!=='BUTTON')return;
 minutes=parseFloat(e.target.getAttribute('data-m'));
 Array.prototype.forEach.call(this.children,function(b){b.classList.remove('on');});
 e.target.classList.add('on');loadHistory();
});
window.addEventListener('resize',loadHistory);
setInterval(refresh,2000);setInterval(loadHistory,5000);setInterval(loadEvents,5000);
window.onload=function(){refresh();loadHistory();loadEvents();};
</script></body></html>'''

# ============================================================
# MAIN
# ============================================================
if __name__ == '__main__':
    print("\n" + "="*50)
    print("   AquaGuard - AI Fish Monitoring System")
    print("="*50)
    for p in serial.tools.list_ports.comports():
        print(f"    {p.device} - {p.description}")

    try:
        ngrok.set_auth_token(NGROK_TOKEN)
        tunnel = ngrok.connect(5000)
        print(f"\n  PUBLIC URL : {tunnel.public_url}")
        print(f"  PASSWORD   : {DASHBOARD_PASSWORD}")
    except Exception as e:
        print(f"\n  Ngrok error: {e}\n  Local: http://localhost:5000")

    print(f"\n  Arduino    : {ARDUINO_PORT}")
    print(f"  Pi Stream  : {PI_STREAM}")
    print(f"  Logs (PC)  : {LOG_DIR}")
    print("="*50 + "\n")

    add_event('system', 'AquaGuard started')
    threading.Thread(target=sensor_thread, daemon=True).start()
    threading.Thread(target=stream_grabber_thread, daemon=True).start()
    threading.Thread(target=detection_thread, daemon=True).start()
    threading.Thread(target=sampler_thread, daemon=True).start()

    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)