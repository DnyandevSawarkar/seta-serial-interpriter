/*
 * ============================================================
 * Industrial Serial Monitoring System - ESP32 Test Simulator
 * ============================================================
 * Simulates 8-device displacement & voltage sensor data
 * Compatible with: ESP32 DevKit, NodeMCU-32S, ESP32-WROOM
 *
 * Protocol:
 *   TX (Displacement): S-BL1-D:040,060,080,000,000,000,000,000ZE
 *   TX (Voltage):      S-BL1-V:100,120,110,095,105,115,098,103ZE
 *   RX (GSM Config):   S-BL1-N:<phone_number>
 *
 * Baud Rate: 115200
 * ============================================================
 */

#include <Arduino.h>

// ─── Configuration ────────────────────────────────────────────
#define BAUD_RATE         115200
#define DISPLACEMENT_INTERVAL_MS  1000    // Send displacement every 1s
#define VOLTAGE_INTERVAL_MS       3000    // Send voltage every 3s
#define FRAGMENT_TEST_INTERVAL_MS 8000    // Send fragmented packet test every 8s
#define STATUS_INTERVAL_MS        10000   // Print status every 10s

// ─── Simulated Device State ────────────────────────────────────
struct DeviceState {
  float displacement[8];   // mm * 10 stored as int (e.g., 4.0mm → 040)
  float voltage[8];        // Volts * 10 stored as int (e.g., 12.0V → 120)
  float dispDrift[8];      // Direction of drift for each device
  float voltDrift[8];
};

DeviceState devices;

// ─── Timing ───────────────────────────────────────────────────
unsigned long lastDispTime   = 0;
unsigned long lastVoltTime   = 0;
unsigned long lastFragTime   = 0;
unsigned long lastStatusTime = 0;
unsigned long messageCount   = 0;
unsigned long errorCount     = 0;

// ─── GSM Number Storage ───────────────────────────────────────
char gsmNumber[20] = "";
bool gsmConfigured = false;

// ─── Test Mode ────────────────────────────────────────────────
enum TestMode {
  MODE_NORMAL,
  MODE_HIGH_FREQUENCY,
  MODE_BURST,
  MODE_CORRUPT           // Sends intentionally bad packets to test parser
};
TestMode currentMode = MODE_NORMAL;

// ─── Forward Declarations ─────────────────────────────────────
void initDevices();
void updateDeviceSimulation();
void sendDisplacement();
void sendVoltage();
void sendFragmented();
void sendCorruptPacket();
void processIncoming();
void parseGSMCommand(const String& cmd);
void printStatus();
String formatValue(float val);
void printHelp();
void handleSerialCommand(const String& cmd);

// ══════════════════════════════════════════════════════════════
void setup() {
  Serial.begin(BAUD_RATE);
  delay(500);  // Give serial time to settle

  initDevices();

  Serial.println(F("# ============================================"));
  Serial.println(F("# ESP32 Industrial Serial Monitor Simulator"));
  Serial.println(F("# Firmware v1.0 | Protocol: S-BL1-x:...ZE"));
  Serial.println(F("# ============================================"));
  Serial.println(F("# Commands (send over Serial):"));
  Serial.println(F("#   S-BL1-N:<number>  → Set GSM number"));
  Serial.println(F("#   MODE:NORMAL       → Normal rate (1s/3s)"));
  Serial.println(F("#   MODE:FAST         → Fast rate (200ms)"));
  Serial.println(F("#   MODE:BURST        → Burst 20 packets"));
  Serial.println(F("#   MODE:CORRUPT      → Send corrupt packets"));
  Serial.println(F("#   HELP              → Show this help"));
  Serial.println(F("# ============================================"));
  Serial.println(F("# Starting data stream..."));
  Serial.println();
}

// ══════════════════════════════════════════════════════════════
void loop() {
  unsigned long now = millis();

  // ── Process any incoming serial commands ──
  processIncoming();

  // ── Update simulated sensor values ──
  updateDeviceSimulation();

  // ── Send displacement based on mode ──
  uint32_t dispInterval = (currentMode == MODE_HIGH_FREQUENCY) ? 200 : DISPLACEMENT_INTERVAL_MS;
  if (now - lastDispTime >= dispInterval) {
    sendDisplacement();
    lastDispTime = now;
    messageCount++;
  }

  // ── Send voltage ──
  uint32_t voltInterval = (currentMode == MODE_HIGH_FREQUENCY) ? 600 : VOLTAGE_INTERVAL_MS;
  if (now - lastVoltTime >= voltInterval) {
    sendVoltage();
    lastVoltTime = now;
    messageCount++;
  }

  // ── Send fragmented packet every 8s (tests parser robustness) ──
  if (currentMode == MODE_NORMAL && (now - lastFragTime >= FRAGMENT_TEST_INTERVAL_MS)) {
    sendFragmented();
    lastFragTime = now;
  }

  // ── Print status ──
  if (now - lastStatusTime >= STATUS_INTERVAL_MS) {
    printStatus();
    lastStatusTime = now;
  }

  // ── Burst mode: send 20 packets fast ──
  if (currentMode == MODE_BURST) {
    Serial.println(F("# [BURST] Sending 20 displacement packets..."));
    for (int i = 0; i < 20; i++) {
      sendDisplacement();
      delay(50);
    }
    Serial.println(F("# [BURST] Done."));
    currentMode = MODE_NORMAL;
  }

  // ── Corrupt mode: send one bad packet ──
  if (currentMode == MODE_CORRUPT) {
    sendCorruptPacket();
    currentMode = MODE_NORMAL;
  }
}

// ══════════════════════════════════════════════════════════════
// Initialize device state with realistic starting values
// ══════════════════════════════════════════════════════════════
void initDevices() {
  // Displacement: 0.0 to 15.0 mm (stored as 000 to 150)
  float initDisp[8] = { 4.0, 6.0, 8.0, 0.0, 2.5, 5.5, 7.0, 3.0 };
  float initVolt[8] = { 12.0, 12.1, 11.9, 12.2, 11.8, 12.3, 12.0, 11.7 };

  for (int i = 0; i < 8; i++) {
    devices.displacement[i] = initDisp[i];
    devices.voltage[i]      = initVolt[i];
    devices.dispDrift[i]    = (i % 2 == 0) ? 0.1 : -0.1;  // Alternating drift
    devices.voltDrift[i]    = (i % 3 == 0) ? 0.05 : -0.02;
  }
}

// ══════════════════════════════════════════════════════════════
// Simulate realistic sensor changes
// ══════════════════════════════════════════════════════════════
void updateDeviceSimulation() {
  static unsigned long lastUpdate = 0;
  if (millis() - lastUpdate < 500) return;
  lastUpdate = millis();

  for (int i = 0; i < 8; i++) {
    // Add small random noise + drift
    float noise = ((float)random(-5, 6)) / 10.0;  // ±0.5 mm noise
    devices.displacement[i] += devices.dispDrift[i] + noise;

    // Reverse drift at boundaries (0 to 25.5 mm)
    if (devices.displacement[i] > 25.5 || devices.displacement[i] < 0.0) {
      devices.dispDrift[i] *= -1;
      devices.displacement[i] = constrain(devices.displacement[i], 0.0, 25.5);
    }

    // Voltage: 10.0 to 14.0 V with slow drift
    float vNoise = ((float)random(-2, 3)) / 100.0;
    devices.voltage[i] += devices.voltDrift[i] * 0.1 + vNoise;
    if (devices.voltage[i] > 14.0 || devices.voltage[i] < 10.0) {
      devices.voltDrift[i] *= -1;
      devices.voltage[i] = constrain(devices.voltage[i], 10.0, 14.0);
    }
  }
}

// ══════════════════════════════════════════════════════════════
// Format float as 3-digit string (val * 10, zero-padded)
// e.g., 4.0 → "040", 12.5 → "125", 0.0 → "000"
// ══════════════════════════════════════════════════════════════
String formatValue(float val) {
  int intVal = (int)(val * 10.0 + 0.5);  // Round to nearest
  intVal = constrain(intVal, 0, 999);
  char buf[4];
  snprintf(buf, sizeof(buf), "%03d", intVal);
  return String(buf);
}

// ══════════════════════════════════════════════════════════════
// Send Displacement Message: S-BL1-D:xxx,xxx,...ZE
// ══════════════════════════════════════════════════════════════
void sendDisplacement() {
  String msg = "S-BL1-D:";
  for (int i = 0; i < 8; i++) {
    msg += formatValue(devices.displacement[i]);
    if (i < 7) msg += ",";
  }
  msg += "ZE";
  Serial.println(msg);
}

// ══════════════════════════════════════════════════════════════
// Send Voltage Message: S-BL1-V:xxx,xxx,...ZE
// ══════════════════════════════════════════════════════════════
void sendVoltage() {
  String msg = "S-BL1-V:";
  for (int i = 0; i < 8; i++) {
    msg += formatValue(devices.voltage[i]);
    if (i < 7) msg += ",";
  }
  msg += "ZE";
  Serial.println(msg);
}

// ══════════════════════════════════════════════════════════════
// Send Fragmented Packet (split across two writes, tests buffering)
// ══════════════════════════════════════════════════════════════
void sendFragmented() {
  // Part 1: Send incomplete packet
  Serial.print(F("S-BL1-D:010,020,03"));
  delay(150);  // Simulate delay between fragments
  // Part 2: Complete the packet
  Serial.println(F("0,040,050,060,070,080ZE"));
}

// ══════════════════════════════════════════════════════════════
// Send intentionally corrupt packets (tests parser rejection)
// ══════════════════════════════════════════════════════════════
void sendCorruptPacket() {
  Serial.println(F("# [TEST] Sending corrupt packets..."));

  // 1. Missing ZE terminator
  Serial.println(F("S-BL1-D:010,020,030,040,050,060,070,080"));
  delay(100);

  // 2. Non-numeric values
  Serial.println(F("S-BL1-D:ABC,020,030,040,050,060,070,080ZE"));
  delay(100);

  // 3. Wrong number of values (only 5)
  Serial.println(F("S-BL1-D:010,020,030,040,050ZE"));
  delay(100);

  // 4. Garbled prefix
  Serial.println(F("X-BL1-D:010,020,030,040,050,060,070,080ZE"));
  delay(100);

  // 5. Empty message
  Serial.println(F("S-BL1-D:ZE"));
  delay(100);

  // 6. Values out of range (> 999)
  Serial.println(F("S-BL1-D:1000,020,030,040,050,060,070,080ZE"));
  delay(100);

  Serial.println(F("# [TEST] Corrupt packet test done. Parser should reject all above."));

  // Now send a valid packet to confirm parser recovers
  delay(200);
  sendDisplacement();
}

// ══════════════════════════════════════════════════════════════
// Process incoming serial commands
// ══════════════════════════════════════════════════════════════
void processIncoming() {
  static String inputBuffer = "";

  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (inputBuffer.length() > 0) {
        handleSerialCommand(inputBuffer);
        inputBuffer = "";
      }
    } else {
      inputBuffer += c;
      if (inputBuffer.length() > 64) {
        inputBuffer = "";  // Overflow protection
        errorCount++;
      }
    }
  }
}

// ══════════════════════════════════════════════════════════════
// Parse and execute incoming command
// ══════════════════════════════════════════════════════════════
void handleSerialCommand(const String& cmd) {
  // ── GSM Config Command ──
  if (cmd.startsWith("S-BL1-N:")) {
    parseGSMCommand(cmd);
    return;
  }

  // ── Test Mode Commands ──
  if (cmd == "MODE:NORMAL") {
    currentMode = MODE_NORMAL;
    Serial.println(F("# [ACK] Mode set to NORMAL (1s displacement, 3s voltage)"));
    return;
  }
  if (cmd == "MODE:FAST") {
    currentMode = MODE_HIGH_FREQUENCY;
    Serial.println(F("# [ACK] Mode set to FAST (200ms displacement, 600ms voltage)"));
    return;
  }
  if (cmd == "MODE:BURST") {
    currentMode = MODE_BURST;
    return;
  }
  if (cmd == "MODE:CORRUPT") {
    currentMode = MODE_CORRUPT;
    return;
  }
  if (cmd == "HELP") {
    printHelp();
    return;
  }
  if (cmd == "STATUS") {
    printStatus();
    return;
  }
  if (cmd == "RESET") {
    initDevices();
    Serial.println(F("# [ACK] Device state reset to initial values"));
    return;
  }

  // Unknown command
  Serial.print(F("# [WARN] Unknown command: "));
  Serial.println(cmd);
}

// ══════════════════════════════════════════════════════════════
// Parse GSM number command
// ══════════════════════════════════════════════════════════════
void parseGSMCommand(const String& cmd) {
  // Format: S-BL1-N:<number>
  int colonPos = cmd.indexOf(':', 5);  // Skip "S-BL1"
  if (colonPos < 0) {
    Serial.println(F("# [ERROR] Invalid GSM command format. Expected: S-BL1-N:<number>"));
    errorCount++;
    return;
  }

  String number = cmd.substring(colonPos + 1);
  number.trim();

  // Validate: must be 10 digits
  if (number.length() < 7 || number.length() > 15) {
    Serial.println(F("# [ERROR] GSM number must be 7-15 digits"));
    errorCount++;
    return;
  }
  for (unsigned int i = 0; i < number.length(); i++) {
    if (!isDigit(number[i])) {
      Serial.println(F("# [ERROR] GSM number must contain only digits"));
      errorCount++;
      return;
    }
  }

  number.toCharArray(gsmNumber, sizeof(gsmNumber));
  gsmConfigured = true;

  Serial.print(F("# [ACK] GSM number configured: "));
  Serial.println(gsmNumber);
}

// ══════════════════════════════════════════════════════════════
// Print runtime status
// ══════════════════════════════════════════════════════════════
void printStatus() {
  Serial.println(F("# ── Status ─────────────────────────────────"));
  Serial.print(F("#  Uptime:    ")); Serial.print(millis() / 1000); Serial.println(F("s"));
  Serial.print(F("#  Messages:  ")); Serial.println(messageCount);
  Serial.print(F("#  Errors:    ")); Serial.println(errorCount);
  Serial.print(F("#  Mode:      "));
  switch (currentMode) {
    case MODE_NORMAL:         Serial.println(F("NORMAL")); break;
    case MODE_HIGH_FREQUENCY: Serial.println(F("FAST")); break;
    case MODE_BURST:          Serial.println(F("BURST")); break;
    case MODE_CORRUPT:        Serial.println(F("CORRUPT")); break;
  }
  Serial.print(F("#  GSM:       "));
  Serial.println(gsmConfigured ? gsmNumber : "(not set)");

  // Print current device values
  Serial.println(F("#  Device  Disp(mm)  Volt(V)"));
  char names[] = "ABCDEFGH";
  for (int i = 0; i < 8; i++) {
    Serial.print(F("#    "));
    Serial.print(names[i]);
    Serial.print(F("      "));
    Serial.print(devices.displacement[i], 1);
    Serial.print(F("      "));
    Serial.println(devices.voltage[i], 1);
  }
  Serial.println(F("# ────────────────────────────────────────────"));
}

// ══════════════════════════════════════════════════════════════
// Print help
// ══════════════════════════════════════════════════════════════
void printHelp() {
  Serial.println(F("# ── Commands ────────────────────────────────"));
  Serial.println(F("#  S-BL1-N:<number>  Set GSM number"));
  Serial.println(F("#  MODE:NORMAL       Normal send rate"));
  Serial.println(F("#  MODE:FAST         200ms displacement rate"));
  Serial.println(F("#  MODE:BURST        Send 20 packets instantly"));
  Serial.println(F("#  MODE:CORRUPT      Send bad packets (parser test)"));
  Serial.println(F("#  STATUS            Print current status"));
  Serial.println(F("#  RESET             Reset device simulation"));
  Serial.println(F("#  HELP              Show this help"));
  Serial.println(F("# ────────────────────────────────────────────"));
}
