# AquaGuard: AI-Based Fish Health and Water Quality Monitoring System for Biofloc Tanks

A low-cost, integrated monitoring system for laboratory-scale biofloc tanks. It combines **water-quality sensing** (temperature, pH, turbidity) with **computer-vision fish health detection** (YOLOv8) and sends **automatic e-mail alerts** when something goes wrong, so a farmer does not have to rely on checking the tank once or twice a day.

> Final Year Project, Bachelor of Engineering in Electronics, Mehran University of Engineering & Technology (MUET), Jamshoro, 2026.

![System setup](images/system_setup.jpg)

## Why this project
Biofloc tanks hold many fish in little water, so water quality and fish health can deteriorate within hours. Most low-cost systems either monitor water quality *or* detect fish problems, not both. AquaGuard puts both in one system and alerts on either.

## Features
- Live monitoring of **temperature (DS18B20)**, **pH (SEN0161)** and **turbidity (SEN0189)** with a local 16×2 I2C LCD
- **Two-stage AI pipeline** on live video: fish species detection, then health classification of each cropped fish
- **Web dashboard** (Flask): annotated live video, sensor cards, detection results, history graphs with safe-range shading, alert log
- **E-mail alerts** (Gmail SMTP SSL) for out-of-range water parameters and sick/dead fish, with a per-alert-type cooldown
- **Password-protected dashboard** with optional remote access through an ngrok tunnel
- **Raspberry Pi logger**: stores sensor CSVs, an event log and alert snapshots on the Pi
- **Automatic feeder** driven by an SG90 servo on the Raspberry Pi (scheduled feeding)
- Robustness handling: invalid DS18B20 readings (-127 °C) are ignored, Arduino and camera stream reconnect automatically

## System architecture
Three hardware nodes, so that camera streaming and AI inference do not compete for the same CPU:

| Node | Role |
|------|------|
| **Arduino Uno** | Sensor hub: reads DS18B20, pH and turbidity, shows values on an LCD, sends `temperature,pH,turbidity` over serial at 9600 baud |
| **Raspberry Pi 4B** | Logitech C920 MJPEG stream (port 8080), SG90 feeder control, data logger |
| **Host PC / laptop** | YOLOv8 inference (CPU), Flask dashboard (port 5000), e-mail alerts |

<p align="center"><img src="images/architecture.png" alt="Architecture" width="420"></p>

### Two-stage vision pipeline
1. **Stage 1, species detection:** YOLOv8s finds every fish and labels the species (guppy, betta, goldfish).
2. **Stage 2, health classification:** each detected fish is cropped (removing tank background) and classified by YOLOv8m-cls as **healthy / sick / dead**.

![Two-stage pipeline](images/two_stage_pipeline.png)

Detections below 0.50 confidence or smaller than 8% of the frame are discarded to avoid false classifications.

## Hardware
| Component | Role |
|-----------|------|
| Arduino Uno | Sensor hub |
| Raspberry Pi 4B | Camera stream, feeder, logger |
| DS18B20 waterproof probe (+ 4.7 kΩ pull-up) | Temperature |
| DFRobot SEN0161 | pH |
| DFRobot SEN0189 | Turbidity |
| 16×2 I2C LCD | Local display |
| Logitech C920 webcam | Live video |
| SG90 servo + PVC drum reservoir | Automatic feeder |
| Glass aquarium 30 × 20 × 20 cm, ABS junction box | Tank and enclosure |

**Sensor conversions used in the Arduino sketch:** `pH = -5.70 × V + 21.34` (clamped to 0–14) and `Turbidity (NTU) = (1 − V / 5.0) × 800`.

<p align="center">
  <img src="images/wiring_schematic.png" alt="Wiring schematic" width="48%">
  <img src="images/hardware_enclosure.jpg" alt="Enclosure" width="30%">
</p>

![Tank](images/tank_setup.jpg)

## Dashboard
![Dashboard](images/dashboard.jpg)

## Alerts
E-mails are sent when a parameter leaves its safe range or when sick/dead fish are detected. Default thresholds:

| Parameter | Safe range |
|-----------|-----------|
| Temperature | 18.0 – 28.0 °C |
| pH | 6.5 – 7.5 |
| Turbidity | up to 300 NTU |

<p align="center">
  <img src="images/alert_email_fish.png" alt="Fish alert" width="45%">
  <img src="images/alert_email_water.png" alt="Water alert" width="40%">
</p>

## Results
Both models were trained on Google Colab (Tesla T4) with Ultralytics YOLOv8 for 50 epochs.

### Species detector (YOLOv8s), validation set: 534 images, 1,276 fish
| Class | Precision | Recall | mAP@0.5 | mAP@0.5:0.95 |
|-------|-----------|--------|---------|--------------|
| **All** | **0.949** | **0.929** | **0.950** | **0.752** |
| Guppy | 0.924 | 0.826 | 0.883 | 0.639 |
| Betta | 0.991 | 0.994 | 0.995 | 0.916 |
| Goldfish | 0.930 | 0.968 | 0.972 | 0.701 |

### Health classifier (YOLOv8m-cls), test set: 279 images
| Class | Precision | Recall | F1 | Images |
|-------|-----------|--------|----|--------|
| Healthy | 0.681 | 0.900 | 0.775 | 90 |
| Sick | 0.883 | 0.642 | 0.743 | 106 |
| Dead | 1.000 | 1.000 | 1.000 | 83 |
| **Overall accuracy** | **0.832** | | | 279 |

<p align="center"><img src="images/confusion_matrix.png" alt="Confusion matrix" width="420"></p>

### Integrated system test
Tested on 31 October 2026: 1,118 sensor samples logged at 2-second intervals (1,114 valid) across 6 continuous sessions. The full pipeline (sensing → detection → dashboard → e-mail alert → Pi logging) ran end to end. These results describe the behaviour of the monitoring system in the test arrangement, not the water quality of a production tank.

![Detection demo](images/detection_demo.png)

## Repository structure
```
AquaGuard/
├── arduino/
│   └── fish_sensors.ino      # Sensor sketch (DS18B20, pH, turbidity, LCD)
├── host_pc/
│   └── aquaguard_pc_3.py     # YOLOv8 inference, Flask dashboard, e-mail alerts
├── raspberry_pi/
│   └── pi_logger.py          # CSV / event / snapshot logger running on the Pi
├── images/                   # Figures used in this README
├── .env.example              # Template for secrets (copy to .env)
├── .gitignore
└── README.md
```
The Raspberry Pi camera-stream and feeder scripts are not included in this repository yet.

## Getting started
### 1. Hardware
Wire the sensors to the Arduino Uno (DS18B20 on a digital pin with a 4.7 kΩ pull-up, pH on A1, turbidity on A0, LCD on A4/A5) and upload `arduino/fish_sensors.ino`. Start the MJPEG stream on the Raspberry Pi and check it in a browser at `http://<Pi-IP>:8080/?action=stream`.

### 2. Host PC
```bash
pip install ultralytics opencv-python flask pyserial pillow pyngrok
```
- Put the trained model weights somewhere on the PC and set their paths in the settings block of `aquaguard_pc_3.py` (`MODEL_TYPE`, `MODEL_HEALTH`).
- Set `PI_STREAM` (Pi stream URL) and `ARDUINO_PORT` (for example `COM5`).
- Provide credentials through environment variables (see `.env.example`), **not** hard-coded in the file:

```python
import os
GMAIL_USER = os.getenv("GMAIL_USER")
GMAIL_PASS = os.getenv("GMAIL_PASS")          # Gmail App Password
ALERT_EMAIL = os.getenv("ALERT_EMAIL")
NGROK_TOKEN = os.getenv("NGROK_TOKEN")        # optional, for remote access
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD")
SECRET_KEY = os.getenv("SECRET_KEY")
API_KEY = os.getenv("API_KEY")
```
- Run `python aquaguard_pc_3.py` and open `http://localhost:5000`.

### 3. Raspberry Pi logger (optional)
```bash
pip3 install requests
export PC_URL="http://<PC-IP>:5000"
export API_KEY="<same key as the PC program>"
python3 raspberry_pi/pi_logger.py
```
Logs are written to `~/aquaguard_logs/` (`sensors_YYYY-MM-DD.csv`, `events.csv`, `snapshots/`, `pi_logger.log`).

## Limitations
Stated honestly, as in the project report:
- Tested in **short sessions** on **one laboratory-scale tank with one camera**; long-term reliability is not yet established.
- Sensor readings were **not benchmarked against reference instruments**; the pH and turbidity probes need proper calibration and validation.
- The health classifier was trained on goldfish images; the *sick* class has lower recall (0.642), and more dead-fish samples are needed.
- The detector was evaluated at 640×640 but runs at 320×240 in the live system; the effect on accuracy was not measured.
- Performance in real biofloc water (suspended flocs reduce image contrast) has not been verified.
- Dissolved oxygen and ammonia, the most critical biofloc parameters, are not measured.

## Future work
- Calibrate and validate sensors against a pH test kit, reference thermometer and lab turbidity meter; add dissolved-oxygen and ammonia sensors
- Moving-average/median filtering of analogue readings to reduce false alarms
- More species and fish per frame, goldfish-specific dead samples, and testing in real biofloc water
- Automatic actions on alerts (aerator, heater, fan, feeder), plus SMS/messaging alerts
- Edge deployment (Raspberry Pi with accelerator or Jetson) to remove the separate PC
- Long-term trial and replacing the free tunnelling service with a self-hosted solution

## Acknowledgements
Built with [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics) (AGPL-3.0), [OpenCV](https://opencv.org/), [Flask](https://flask.palletsprojects.com/) and public fish image datasets. Datasets and trained model weights are not redistributed in this repository.
