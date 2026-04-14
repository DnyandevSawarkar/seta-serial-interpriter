# Industrial Serial Monitoring System

## Files
```
esp32_simulator.ino   ← Flash to ESP32 (Arduino IDE or PlatformIO)
main.py               ← Run on PC (Python 3.10+)
requirements.txt      ← Python dependencies
```

---

## ESP32 Setup

### Requirements
- Arduino IDE 2.x or PlatformIO
- Board: ESP32 Dev Module (any variant)
- No extra libraries needed (uses built-in `Arduino.h`)

### Flash Steps
1. Open `esp32_simulator.ino` in Arduino IDE
2. Select board: **Tools → Board → ESP32 Dev Module**
3. Select your COM port
4. Upload

### What It Sends (auto, every 1s / 3s)
```
S-BL1-D:040,060,080,000,025,055,070,030ZE   ← Displacement
S-BL1-V:120,121,119,122,118,123,120,117ZE   ← Voltage
```

### Serial Commands (send from PC terminal or the app)
| Command | Effect |
|---|---|
| `S-BL1-N:9876543210` | Set GSM number (echoed back as ACK) |
| `MODE:NORMAL` | Default send rate (1s disp, 3s volt) |
| `MODE:FAST` | 200ms displacement rate |
| `MODE:BURST` | Send 20 packets instantly |
| `MODE:CORRUPT` | Send 6 intentionally broken packets |
| `STATUS` | Print device values + uptime |
| `RESET` | Reset simulation to initial values |
| `HELP` | Print command list |

### Fragmented Packet Test
Every 8 seconds the ESP32 automatically sends a packet split across two
Serial.print() calls with a 150ms gap — this validates the PC-side
stream buffer and parser.

### Corrupt Packet Tests (MODE:CORRUPT)
Sends these invalid frames to verify parser rejection:
1. Missing `ZE` terminator
2. Non-numeric field (`ABC`)
3. Only 5 values instead of 8
4. Wrong prefix (`X-BL1-D`)
5. Empty payload (`S-BL1-D:ZE`)
6. Value > 999 (`1000`)

After all corrupt packets a valid packet is sent to confirm parser recovery.

---

## Python App Setup

```bash
pip install -r requirements.txt
python main.py
```

### Tab 1 — Live Data Feed
- Select COM port → Baud 115200 → Start Listening
- Displacement and Voltage cards update in real time
- Send GSM number with the config panel
- Raw log shows all incoming bytes + parsed messages

### Tab 2 — History
- Auto-loads earliest → now on tab open
- Filter by Displacement or Voltage
- Export to CSV or Excel

### Tab 3 — Graph
- Auto-plots Device A on tab open
- Select device A–H and date range
- Export as PNG or PDF

---

## Protocol Reference
```
Incoming displacement : S-BL1-D:040,060,080,000,000,000,000,000ZE
Incoming voltage      : S-BL1-V:000,000,000,000,000,000,000,000ZE
Outgoing GSM config   : S-BL1-N:9876543210

Value conversion: int("040") / 10 = 4.0 mm
```

## Database
`sensor_data.db` is created automatically in the working directory.
```sql
CREATE TABLE readings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    type      TEXT,           -- 'D' or 'V'
    device_a  REAL, device_b REAL, device_c REAL, device_d REAL,
    device_e  REAL, device_f REAL, device_g REAL, device_h REAL
);
```
