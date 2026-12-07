// me193_elf (AirFour): track yaw with the MPU-6050, scroll text on the LED
// matrix and turn the elf with a micro servo when Python asks.
//
// Servo: signal D9, power 5V, ground GND. It spins the whole elf, so every move
// eases in and out: the speed ramps up at SERVO_ACCEL_DPS2 to at most
// SERVO_MAX_DEG_PER_S and back down before the target. The position is updated
// once per servo pulse (every 20 ms, the fastest a servo can take a new
// position) by at most 1 degree, with fractions of a degree while speeding up
// and slowing down (writeMicroseconds; the Zephyr Servo times pulses in 4 us
// ticks, ~0.4 degree). Angles stay 0..180 with 90 = forward.
// At boot it goes to 90 (centered) BEFORE the gyro bias is measured, so the
// centering move can't spoil the bias. Angles are clamped to 0..180.
// The servo is only driven while it moves: SERVO_HOLD_MS after it arrives it is
// detached, so it can't quiver while idle (this core makes the pulses in software,
// and they jitter when the board is busy) and its buzz can't disturb the yaw. The
// next move re-attaches it at the angle it was left at. At boot it creeps to 90
// with short bursts of pulses (servoSoftStart), because where it starts is unknown.
//
// IMU: MPU-6050 at 0x68 (or 0x69 if AD0 is high), 100 kHz, on whichever bus
// it answers: Wire (i2c2, the labeled SDA/SCL header pins) is tried first, then
// Wire1 (i2c4, the Qwiic connector). Both buses are scanned at boot and every
// I2C_SCAN_MS while the IMU is missing.
// Yaw: integral of the sensor's Z gyro (Z as printed on the board, no remap:
// with the board lying flat, Z is vertical and yaw is the heading). It starts at
// 0. The gyro Z bias is measured over the first CAL_MS after boot, so the board
// must sit still while it starts. Yaw is unwrapped here (720 = two turns left);
// python/main.py wraps it for the status.
//
// Links to python/main.py:
//   Bridge.notify("imu_yaw", yaw_deg, gz_dps, bias_dps, cal_std_dps, state)
//       every YAW_NOTIFY_MS. gz is bias-corrected; cal_std is -1 until the
//       bias has been measured. state: 0 = calibrating,
//       1 = tracking, 2 = sensor not responding (yaw frozen, retrying).
//   Bridge.notify("imu_motion", ax, ay, az, gx, gy, gxy_peak, adev_peak, servo_moving)
//       every MOTION_NOTIFY_MS, for guard mode: accel in g and x/y gyro in deg/s
//       (sensor axes, not bias-corrected), averaged over the window; gxy_peak =
//       largest sqrt(gx^2 + gy^2) and adev_peak = largest | |accel| - 1 g | of any
//       100 Hz sample in the window, so a short shake isn't lost between messages;
//       servo_moving = 1 while the servo is being driven (moving or holding).
//   Bridge.notify("i2c_scan", wire, wire1, imu_bus, imu_addr) every I2C_SCAN_MS.
//       wire / wire1: addresses that ACKed, e.g. "0x3C 0x68" ("" = none).
//       imu_bus: "Wire", "Wire1" or "" (IMU not found); imu_addr 0 if not found.
//   Bridge.notify("elf_status", text)   log lines (also '#' lines on Monitor)
//   Bridge.provide("scroll_text", text) scroll text once across the matrix
//   Bridge.notify("scroll_done", n_cols) when that text has left the matrix
//   Bridge.provide("matrix_clear")      stop any scroll and blank the matrix ("stop")
//   Bridge.provide("servo_to", angle)   start moving the servo to angle (clamped 0..180)
//   Bridge.provide("servo_stop")        stop the servo where it is now ("stop")
//   Bridge.provide("servo_raw", angle)  debug: ONE write of angle, no easing or steps
//                                       (the servo jumps at its own speed), held
//                                       SERVO_RAW_HOLD_MS, then servo_done like a move
//   Bridge.notify("servo_done", angle)  the servo has reached its target (or stopped)
//                                       and been released, so it is idle and still
//
// Libraries: Arduino_RouterBridge, Adafruit MPU6050 (+ Adafruit Unified Sensor
// and Adafruit BusIO), Servo. Arduino_LED_Matrix comes with the board package.

#include <Arduino_RouterBridge.h>
#include <Wire.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include <Arduino_LED_Matrix.h>
#include <Servo.h>

const uint8_t MPU_ADDRS[2] = {0x68, 0x69};
uint8_t mpuAddr = 0;                // the address that answered (0 = none)
TwoWire *imuWire = nullptr;         // the bus it answered on
const char *imuBusName = "";
const uint32_t I2C_SCAN_MS = 5000;
const uint32_t I2C_HZ = 100000;
const uint32_t SAMPLE_US = 10000;              // 100 Hz
const uint32_t CAL_MS = 2000;                  // gyro bias measurement at boot
const float CAL_STILL_STD_DPS = 0.5f;          // above this, warn that it moved while calibrating
const uint32_t YAW_NOTIFY_MS = 100;
const uint32_t MOTION_NOTIFY_MS = 50;          // 20 Hz to Python for guard mode
const float G_MS2 = 9.80665f;
const uint32_t REINIT_PERIOD_MS = 500;
const uint32_t SCROLL_STEP_MS = 80;            // one column per step
const bool MATRIX_FLIP = false;                // true: rotate everything 180 degrees
const int SERVO_PIN = 9;
const int SERVO_HOME = 90;                     // centered: attach the horn here
const uint32_t SERVO_TICK_MS = 20;             // one position update per servo pulse
const float SERVO_MAX_DEG_PER_S = 50.0f;       // = 1 degree per 20 ms pulse; 0->180 takes ~4 s
const float SERVO_ACCEL_DPS2 = 150.0f;         // ease in/out: full speed after 0.33 s and 8 degrees
const float SERVO_MIN_DEG_PER_S = 4.0f;        // slowest creep at the very end, so it always arrives
const int SERVO_MIN_US = 544, SERVO_MAX_US = 2400;   // Servo.write's 0..180 mapping
const uint32_t SERVO_RAW_HOLD_MS = 1000;       // servo_raw: a full jump takes the servo itself ~0.5 s
const uint32_t SERVO_HOLD_MS = 300;            // keep driving this long after arriving, then detach
const int SERVO_BOOT_BURSTS = 16;              // boot soft start: bursts of 1-4 pulses...
const uint32_t SERVO_BOOT_REST_MS = 100;       // ...with this rest between them

// Types used by function signatures: declared before any function, because the
// Arduino builder puts its generated prototypes above the first function.
struct Glyph { uint8_t cols[5]; };
struct Bus { TwoWire *wire; const char *name; char found[96]; };

// ---------- 5x7 font, ASCII 32..126: 5 columns per glyph, bit 0 = top row ----------
const Glyph FONT[95] = {
  {{0x00,0x00,0x00,0x00,0x00}}, {{0x00,0x00,0x5F,0x00,0x00}}, {{0x00,0x07,0x00,0x07,0x00}}, // space ! "
  {{0x14,0x7F,0x14,0x7F,0x14}}, {{0x24,0x2A,0x7F,0x2A,0x12}}, {{0x23,0x13,0x08,0x64,0x62}}, // # $ %
  {{0x36,0x49,0x55,0x22,0x50}}, {{0x00,0x05,0x03,0x00,0x00}}, {{0x00,0x1C,0x22,0x41,0x00}}, // & ' (
  {{0x00,0x41,0x22,0x1C,0x00}}, {{0x08,0x2A,0x1C,0x2A,0x08}}, {{0x08,0x08,0x3E,0x08,0x08}}, // ) * +
  {{0x00,0x50,0x30,0x00,0x00}}, {{0x08,0x08,0x08,0x08,0x08}}, {{0x00,0x60,0x60,0x00,0x00}}, // , - .
  {{0x20,0x10,0x08,0x04,0x02}},                                                             // /
  {{0x3E,0x51,0x49,0x45,0x3E}}, {{0x00,0x42,0x7F,0x40,0x00}}, {{0x42,0x61,0x51,0x49,0x46}}, // 0 1 2
  {{0x21,0x41,0x45,0x4B,0x31}}, {{0x18,0x14,0x12,0x7F,0x10}}, {{0x27,0x45,0x45,0x45,0x39}}, // 3 4 5
  {{0x3C,0x4A,0x49,0x49,0x30}}, {{0x01,0x71,0x09,0x05,0x03}}, {{0x36,0x49,0x49,0x49,0x36}}, // 6 7 8
  {{0x06,0x49,0x49,0x29,0x1E}},                                                             // 9
  {{0x00,0x36,0x36,0x00,0x00}}, {{0x00,0x56,0x36,0x00,0x00}}, {{0x08,0x14,0x22,0x41,0x00}}, // : ; <
  {{0x14,0x14,0x14,0x14,0x14}}, {{0x00,0x41,0x22,0x14,0x08}}, {{0x02,0x01,0x51,0x09,0x06}}, // = > ?
  {{0x32,0x49,0x79,0x41,0x3E}},                                                             // @
  {{0x7E,0x11,0x11,0x11,0x7E}}, {{0x7F,0x49,0x49,0x49,0x36}}, {{0x3E,0x41,0x41,0x41,0x22}}, // A B C
  {{0x7F,0x41,0x41,0x22,0x1C}}, {{0x7F,0x49,0x49,0x49,0x41}}, {{0x7F,0x09,0x09,0x01,0x01}}, // D E F
  {{0x3E,0x41,0x41,0x51,0x32}}, {{0x7F,0x08,0x08,0x08,0x7F}}, {{0x00,0x41,0x7F,0x41,0x00}}, // G H I
  {{0x20,0x40,0x41,0x3F,0x01}}, {{0x7F,0x08,0x14,0x22,0x41}}, {{0x7F,0x40,0x40,0x40,0x40}}, // J K L
  {{0x7F,0x02,0x04,0x02,0x7F}}, {{0x7F,0x04,0x08,0x10,0x7F}}, {{0x3E,0x41,0x41,0x41,0x3E}}, // M N O
  {{0x7F,0x09,0x09,0x09,0x06}}, {{0x3E,0x41,0x51,0x21,0x5E}}, {{0x7F,0x09,0x19,0x29,0x46}}, // P Q R
  {{0x46,0x49,0x49,0x49,0x31}}, {{0x01,0x01,0x7F,0x01,0x01}}, {{0x3F,0x40,0x40,0x40,0x3F}}, // S T U
  {{0x1F,0x20,0x40,0x20,0x1F}}, {{0x7F,0x20,0x18,0x20,0x7F}}, {{0x63,0x14,0x08,0x14,0x63}}, // V W X
  {{0x03,0x04,0x78,0x04,0x03}}, {{0x61,0x51,0x49,0x45,0x43}},                               // Y Z
  {{0x00,0x7F,0x41,0x41,0x00}}, {{0x02,0x04,0x08,0x10,0x20}}, {{0x00,0x41,0x41,0x7F,0x00}}, // [ \ ]
  {{0x04,0x02,0x01,0x02,0x04}}, {{0x40,0x40,0x40,0x40,0x40}}, {{0x00,0x01,0x02,0x04,0x00}}, // ^ _ `
  {{0x20,0x54,0x54,0x54,0x78}}, {{0x7F,0x48,0x44,0x44,0x38}}, {{0x38,0x44,0x44,0x44,0x20}}, // a b c
  {{0x38,0x44,0x44,0x48,0x7F}}, {{0x38,0x54,0x54,0x54,0x18}}, {{0x08,0x7E,0x09,0x01,0x02}}, // d e f
  {{0x0C,0x52,0x52,0x52,0x3E}}, {{0x7F,0x08,0x04,0x04,0x78}}, {{0x00,0x44,0x7D,0x40,0x00}}, // g h i
  {{0x20,0x40,0x44,0x3D,0x00}}, {{0x7F,0x10,0x28,0x44,0x00}}, {{0x00,0x41,0x7F,0x40,0x00}}, // j k l
  {{0x7C,0x04,0x18,0x04,0x78}}, {{0x7C,0x08,0x04,0x04,0x78}}, {{0x38,0x44,0x44,0x44,0x38}}, // m n o
  {{0x7C,0x14,0x14,0x14,0x08}}, {{0x08,0x14,0x14,0x18,0x7C}}, {{0x7C,0x08,0x04,0x04,0x08}}, // p q r
  {{0x48,0x54,0x54,0x54,0x20}}, {{0x04,0x3F,0x44,0x40,0x20}}, {{0x3C,0x40,0x40,0x20,0x7C}}, // s t u
  {{0x1C,0x20,0x40,0x20,0x1C}}, {{0x3C,0x40,0x30,0x40,0x3C}}, {{0x44,0x28,0x10,0x28,0x44}}, // v w x
  {{0x0C,0x50,0x50,0x50,0x3C}}, {{0x44,0x64,0x54,0x4C,0x44}},                               // y z
  {{0x00,0x08,0x36,0x41,0x00}}, {{0x00,0x00,0x7F,0x00,0x00}}, {{0x00,0x41,0x36,0x08,0x00}}, // { | }
  {{0x10,0x08,0x08,0x10,0x08}},                                                             // ~
};

Arduino_LED_Matrix matrix;
Adafruit_MPU6050 mpu;

// ---------- LED matrix ----------
uint8_t frame[8][13];

void show() {
  if (!MATRIX_FLIP) {
    matrix.renderBitmap(frame, 8, 13);
    return;
  }
  static uint8_t rotated[8][13];
  for (int r = 0; r < 8; r++)
    for (int c = 0; c < 13; c++) rotated[r][c] = frame[7 - r][12 - c];
  matrix.renderBitmap(rotated, 8, 13);
}

// Scrolling text, one pass, non-blocking. The columns of the whole text are
// built once; the text enters from the right edge and is done when its last
// column has left on the left.
const int MAX_COLS = 600;
uint8_t scrollCols[MAX_COLS];
int scrollLen = 0;
int scrollPos = -1;            // -1 = not scrolling
uint32_t lastScrollMs = 0;

// scroll_text runs on the Bridge thread, so it only hands the text over;
// loop() builds the columns and draws.
const int MAX_TEXT = 100;
char pendingText[MAX_TEXT + 1];
volatile bool textPending = false;
volatile bool clearPending = false;

// Glyph columns with the empty ones at the sides trimmed (narrow letters like
// 'i' stay narrow); a space keeps 3 columns.
int appendGlyph(char ch, uint8_t *out, int room) {
  if (ch < 32 || ch > 126) ch = '?';
  const uint8_t *g = FONT[ch - 32].cols;
  if (ch == ' ') {
    int n = 0;
    while (n < 3 && n < room) out[n++] = 0;
    return n;
  }
  int first = 0, last = 4;
  while (first < 4 && g[first] == 0) first++;
  while (last > first && g[last] == 0) last--;
  int n = 0;
  for (int i = first; i <= last && n < room; i++) out[n++] = g[i];
  if (n < room) out[n++] = 0;                     // 1-column gap after each letter
  return n;
}

void startScroll(const char *text) {
  scrollLen = 0;
  for (const char *p = text; *p && scrollLen < MAX_COLS; p++) {
    scrollLen += appendGlyph(*p, scrollCols + scrollLen, MAX_COLS - scrollLen);
  }
  scrollPos = 0;
  lastScrollMs = millis();
}

// Text column shown at matrix column c: the text starts just off the right edge.
void drawScroll() {
  memset(frame, 0, sizeof(frame));
  for (int c = 0; c < 13; c++) {
    int i = scrollPos + c - 13;
    if (i < 0 || i >= scrollLen) continue;
    for (int r = 0; r < 7; r++) frame[r][c] = (scrollCols[i] >> r) & 1;
  }
  show();
}

void scroll_text(String text) {
  if (textPending) return;                       // the last one hasn't been picked up yet
  strncpy(pendingText, text.c_str(), MAX_TEXT);
  pendingText[MAX_TEXT] = '\0';
  textPending = true;
}

void matrix_clear() {
  clearPending = true;
}

void updateScroll() {
  if (clearPending) {
    clearPending = false;
    textPending = false;
    scrollPos = -1;
    memset(frame, 0, sizeof(frame));
    show();
    return;
  }
  if (textPending) {
    startScroll(pendingText);
    textPending = false;
    drawScroll();
    return;
  }
  if (scrollPos < 0 || millis() - lastScrollMs < SCROLL_STEP_MS) return;
  lastScrollMs += SCROLL_STEP_MS;
  scrollPos++;
  if (scrollPos >= scrollLen + 13) {             // last column has left the matrix
    scrollPos = -1;
    memset(frame, 0, sizeof(frame));
    show();
    Bridge.notify("scroll_done", scrollLen);
    return;
  }
  drawScroll();
}

// ---------- Servo ----------
// servo_to / servo_stop run on the Bridge thread, so they only set the target (or
// ask for a stop); loop() runs the eased move one pulse at a time, holds
// SERVO_HOLD_MS at the target, then releases the servo and reports servo_done.
Servo elfServo;
int servoPos = SERVO_HOME;                     // where the servo is, rounded (reported)
float servoPosF = SERVO_HOME;                  // where it is, exactly (written)
float servoVel = 0;                            // deg/s, signed
volatile int servoTarget = SERVO_HOME;
volatile bool servoMoving = false;
volatile bool servoStopReq = false;
volatile int servoRawReq = -1;                 // servo_raw angle waiting for loop(), -1 = none
uint32_t servoHoldMs = SERVO_HOLD_MS;          // this hold's length (longer after servo_raw)
bool servoHolding = false;                     // arrived, still driven until SERVO_HOLD_MS
uint32_t lastServoStepMs = 0;
uint32_t servoArrivedMs = 0;

// Wait for the end of the next pulse on the servo pin (20 ms period, 0.5-2.5 ms high).
// Times out after 30 ms in case the pin can't be read back.
void waitPulseEnd() {
  uint32_t t0 = micros();
  while (digitalRead(SERVO_PIN) == LOW && micros() - t0 < 25000) {}
  while (digitalRead(SERVO_PIN) == HIGH && micros() - t0 < 30000) {}
}

void servoWriteDeg(float deg) {
  elfServo.writeMicroseconds(SERVO_MIN_US + (int)lroundf(deg * (SERVO_MAX_US - SERVO_MIN_US) / 180.0f));
}

void servoAttach(float deg) {
  if (!elfServo.attached()) elfServo.attach(SERVO_PIN);
  servoWriteDeg(deg);
}

// Stop driving the servo. Released just after a pulse ends, so no pulse is cut short
// (a short pulse would twitch it), with interrupts off because the pulse interrupt
// reads the servo record that detach() frees. The pin is left LOW.
void servoRelease() {
  if (!elfServo.attached()) return;
  waitPulseEnd();
  noInterrupts();
  elfServo.detach();
  digitalWrite(SERVO_PIN, LOW);
  interrupts();
}

// Boot: the servo's position is unknown, so instead of one jump to 90 it gets short
// bursts of pulses (1 to 4, 20 ms each) with rests in between, and creeps there.
void servoSoftStart() {
  for (int i = 0; i < SERVO_BOOT_BURSTS; i++) {
    servoAttach(SERVO_HOME);
    for (int p = 1; p < 1 + i * 4 / SERVO_BOOT_BURSTS; p++) waitPulseEnd();
    servoRelease();                              // ends after one more pulse
    delay(SERVO_BOOT_REST_MS);
  }
  servoAttach(SERVO_HOME);                       // then hold it there briefly
  delay(SERVO_HOLD_MS + 200);
  servoRelease();
  servoPos = SERVO_HOME;
  servoPosF = SERVO_HOME;
  servoVel = 0;
}

void servo_to(int angle) {
  servoTarget = constrain(angle, 0, 180);
  servoMoving = true;
}

void servo_stop() {
  servoStopReq = true;                           // loop() stops where it is
  servoMoving = true;                            // reports servo_done at once
}

void servo_raw(int angle) {
  servoRawReq = constrain(angle, 0, 180);
}

void servoArrive() {
  servoMoving = false;
  servoVel = 0;
  if (elfServo.attached()) {                     // hold a moment, then release
    servoHolding = true;
    servoArrivedMs = millis();
    servoHoldMs = SERVO_HOLD_MS;
  } else {                                       // nothing to do (already there)
    Bridge.notify("servo_done", servoPos);
  }
}

// One pulse's worth of an eased move: speed up at SERVO_ACCEL_DPS2 to
// SERVO_MAX_DEG_PER_S, and slow down once the distance left is the braking
// distance v^2 / 2a. If the target changes mid-move toward the other side, it
// brakes first, so it never reverses abruptly. At most 1 degree per pulse.
void updateServo() {
  if (servoRawReq >= 0) {                        // debug jump: one write, nothing in between
    int angle = servoRawReq;
    servoRawReq = -1;
    servoMoving = false;
    servoStopReq = false;
    servoVel = 0;
    servoTarget = angle;
    servoPosF = angle;
    servoPos = angle;
    servoAttach(servoPosF);                      // attach (if released) + the single write
    servoHolding = true;
    servoArrivedMs = millis();
    servoHoldMs = SERVO_RAW_HOLD_MS;
    return;
  }
  if (servoMoving) {
    if (millis() - lastServoStepMs < SERVO_TICK_MS) return;
    const float dt = SERVO_TICK_MS / 1000.0f;   // one pulse
    lastServoStepMs = millis();
    if (servoStopReq) {                          // "stop": stay where it is now
      servoStopReq = false;
      servoTarget = servoPos;
      servoPosF = servoPos;
      if (elfServo.attached()) servoWriteDeg(servoPosF);
      servoArrive();
      return;
    }
    float err = servoTarget - servoPosF;
    if (fabsf(err) < 0.01f) {                    // landed exactly on the last step
      servoPosF = servoTarget;
      servoPos = servoTarget;
      servoArrive();
      return;
    }
    servoHolding = false;
    if (!elfServo.attached()) servoAttach(servoPosF);   // pick up where it was left
    float dir = err > 0 ? 1.0f : -1.0f;
    float speed = servoVel * dir;                // > 0: already moving toward the target
    if (speed < 0) {
      speed = min(0.0f, speed + SERVO_ACCEL_DPS2 * dt);           // brake the wrong way first
    } else if (fabsf(err) <= speed * speed / (2 * SERVO_ACCEL_DPS2)) {
      speed = max(SERVO_MIN_DEG_PER_S, speed - SERVO_ACCEL_DPS2 * dt);   // ease out
    } else {
      speed = min(SERVO_MAX_DEG_PER_S, max(SERVO_MIN_DEG_PER_S, speed + SERVO_ACCEL_DPS2 * dt));  // ease in
    }
    servoVel = speed * dir;
    float step = servoVel * dt;
    if (step > 1.0f) step = 1.0f;                // never more than 1 degree per pulse
    if (step < -1.0f) step = -1.0f;
    if (fabsf(step) >= fabsf(err) && speed >= 0) {
      servoPosF = servoTarget;                   // last step lands exactly
    } else {
      servoPosF += step;
    }
    servoPosF = constrain(servoPosF, 0.0f, 180.0f);
    servoPos = (int)lroundf(servoPosF);
    servoWriteDeg(servoPosF);
    return;
  }
  if (servoHolding && millis() - servoArrivedMs >= servoHoldMs) {
    servoHolding = false;
    servoRelease();
    Bridge.notify("servo_done", servoPos);
  }
}

// ---------- IMU and yaw ----------
enum : int { YAW_CALIBRATING = 0, YAW_TRACKING = 1, YAW_SENSOR_DOWN = 2 };

bool sensorOk = false;
bool reportedDown = false;
uint32_t lastReinitMs = 0;
uint32_t nextUs = 0;
uint32_t lastSampleUs = 0;
bool haveLastSample = false;

uint32_t calStartMs = 0;
bool calibrated = false;
double calSum = 0, calSumSq = 0;
uint32_t calN = 0;
float biasDps = 0, calStdDps = -1;   // -1 = not measured yet

double yawDeg = 0;
float gzDps = 0;
uint32_t lastNotifyMs = 0;

// Guard-mode motion window (reset at every imu_motion notify)
double mSumAx = 0, mSumAy = 0, mSumAz = 0, mSumGx = 0, mSumGy = 0;
uint32_t mN = 0;
float mGxyPeak = 0, mAdevPeak = 0;
uint32_t lastMotionMs = 0;

void status(const char *msg) {
  Monitor.print("# ");
  Monitor.println(msg);
  Bridge.notify("elf_status", msg);
}

// printf's %f isn't reliably supported on this core, so format by hand.
void fmtFixed(char *buf, size_t size, float v, int decimals) {
  long scale = 1;
  for (int i = 0; i < decimals; i++) scale *= 10;
  long q = lroundf(v * scale);
  snprintf(buf, size, "%s%ld.%0*ld", q < 0 ? "-" : "", labs(q) / scale, decimals, labs(q) % scale);
}

// ---------- I2C buses and scan ----------
Bus BUSES[2] = {{&Wire, "Wire", ""}, {&Wire1, "Wire1", ""}};
uint32_t lastScanMs = 0;
bool scannedOnce = false;

void scanBus(Bus &b) {
  b.wire->begin();
  b.wire->setClock(I2C_HZ);
  int len = 0;
  b.found[0] = '\0';
  for (uint8_t a = 1; a < 127; a++) {
    b.wire->beginTransmission(a);
    if (b.wire->endTransmission() == 0 && len < (int)sizeof(b.found) - 6) {
      len += snprintf(b.found + len, sizeof(b.found) - len, "%s0x%02X", len ? " " : "", a);
    }
  }
}

// Rescan while the IMU is missing (wiring being fixed); once it works, keep
// resending the last scan so Python, which may start after the sketch, gets it.
void updateScan() {
  if (scannedOnce && millis() - lastScanMs < I2C_SCAN_MS) return;
  lastScanMs = millis();
  if (!scannedOnce || !sensorOk) {
    for (Bus &b : BUSES) scanBus(b);
    if (!scannedOnce) {
      char line[220];
      snprintf(line, sizeof(line), "I2C scan: Wire [%s], Wire1 [%s]", BUSES[0].found, BUSES[1].found);
      status(line);
    }
    scannedOnce = true;
  }
  Bridge.notify("i2c_scan", BUSES[0].found, BUSES[1].found, imuBusName, (int)mpuAddr);
}

// ---------- IMU ----------
bool initSensor() {
  bool found = false;
  for (Bus &b : BUSES) {
    b.wire->begin();
    for (uint8_t addr : MPU_ADDRS) {
      if (mpu.begin(addr, b.wire)) {
        mpuAddr = addr;
        imuWire = b.wire;
        imuBusName = b.name;
        found = true;
        break;
      }
    }
    if (found) break;
  }
  if (!found) {
    mpuAddr = 0;
    imuWire = nullptr;
    imuBusName = "";
    return false;
  }
  imuWire->setClock(I2C_HZ);                     // after begin(), which may reset the bus clock
  mpu.setAccelerometerRange(MPU6050_RANGE_4_G);
  mpu.setGyroRange(MPU6050_RANGE_500_DEG);       // an elf being turned by hand, not running
  mpu.setFilterBandwidth(MPU6050_BAND_21_HZ);
  return true;
}

// One sample: Z gyro in deg/s (for yaw), and accel (g) and x/y gyro (deg/s) for
// guard mode; sensor axes. getEvent() doesn't report I2C errors, so also check
// that the sensor still ACKs and the data isn't a stuck-bus pattern.
bool readImu(float &gz, float &ax, float &ay, float &az, float &gx, float &gy) {
  sensors_event_t a, g, temp;
  mpu.getEvent(&a, &g, &temp);
  imuWire->beginTransmission(mpuAddr);
  if (imuWire->endTransmission() != 0) return false;
  if (g.gyro.x == g.gyro.y && g.gyro.y == g.gyro.z &&
      a.acceleration.x == a.acceleration.y && a.acceleration.y == a.acceleration.z) return false;
  gz = g.gyro.z * RAD_TO_DEG;
  gx = g.gyro.x * RAD_TO_DEG;
  gy = g.gyro.y * RAD_TO_DEG;
  ax = a.acceleration.x / G_MS2;
  ay = a.acceleration.y / G_MS2;
  az = a.acceleration.z / G_MS2;
  return true;
}

void addMotion(float ax, float ay, float az, float gx, float gy) {
  mSumAx += ax; mSumAy += ay; mSumAz += az; mSumGx += gx; mSumGy += gy;
  mN++;
  float gxy = sqrtf(gx * gx + gy * gy);
  float adev = fabsf(sqrtf(ax * ax + ay * ay + az * az) - 1.0f);
  if (gxy > mGxyPeak) mGxyPeak = gxy;
  if (adev > mAdevPeak) mAdevPeak = adev;
}

void finishCalibration() {
  biasDps = calSum / calN;
  double var = calSumSq / calN - (double)biasDps * biasDps;
  calStdDps = var > 0 ? sqrt(var) : 0;
  calibrated = true;
  yawDeg = 0;
  char b[16], s[16], line[96];
  fmtFixed(b, sizeof(b), biasDps, 3);
  fmtFixed(s, sizeof(s), calStdDps, 3);
  snprintf(line, sizeof(line), "gyro z bias %s deg/s (std %s, %lu samples)%s", b, s,
           (unsigned long)calN, calStdDps > CAL_STILL_STD_DPS ? ": MOVED while calibrating?" : "");
  status(line);
}

void updateImu() {
  uint32_t now = micros();
  if ((int32_t)(now - nextUs) < 0) return;
  nextUs += SAMPLE_US;
  if ((int32_t)(now - nextUs) > 0) nextUs = now + SAMPLE_US;   // fell behind: don't burst

  if (!sensorOk) {
    haveLastSample = false;                      // yaw is frozen while the sensor is down
    if (millis() - lastReinitMs >= REINIT_PERIOD_MS) {
      lastReinitMs = millis();
      sensorOk = initSensor();
      if (sensorOk) {
        char line[64];
        snprintf(line, sizeof(line), "MPU-6050 found on %s at 0x%02X", imuBusName, mpuAddr);
        status(line);
      } else if (!reportedDown) {               // say it once, not every retry
        status("MPU-6050 not responding (no ACK at 0x68/0x69 on Wire or Wire1), retrying every 0.5 s");
      }
      reportedDown = !sensorOk;
    }
    return;
  }

  float gz, ax, ay, az, gx, gy;
  if (!readImu(gz, ax, ay, az, gx, gy)) {
    sensorOk = false;
    lastReinitMs = millis() - REINIT_PERIOD_MS;
    status("MPU-6050 read failed, re-initializing");
    return;
  }
  addMotion(ax, ay, az, gx, gy);

  if (!calibrated) {
    if (calN == 0) calStartMs = millis();
    calSum += gz;
    calSumSq += (double)gz * gz;
    calN++;
    if (millis() - calStartMs >= CAL_MS) finishCalibration();
    lastSampleUs = now;
    haveLastSample = true;
    return;
  }

  gzDps = gz - biasDps;
  if (haveLastSample) {
    float dt = (now - lastSampleUs) * 1e-6f;
    if (dt > 0 && dt < 0.1f) yawDeg += gzDps * dt;   // skip a long gap instead of guessing
  }
  lastSampleUs = now;
  haveLastSample = true;
}

void notifyYaw() {
  if (millis() - lastNotifyMs < YAW_NOTIFY_MS) return;
  lastNotifyMs = millis();
  int state = !sensorOk ? YAW_SENSOR_DOWN : (calibrated ? YAW_TRACKING : YAW_CALIBRATING);
  Bridge.notify("imu_yaw", (float)yawDeg, gzDps, biasDps, calStdDps, state);
}

void notifyMotion() {
  if (millis() - lastMotionMs < MOTION_NOTIFY_MS) return;
  lastMotionMs = millis();
  if (mN == 0) return;                           // no samples (sensor down)
  int moving = (servoMoving || servoHolding) ? 1 : 0;
  Bridge.notify("imu_motion", (float)(mSumAx / mN), (float)(mSumAy / mN), (float)(mSumAz / mN),
                (float)(mSumGx / mN), (float)(mSumGy / mN), mGxyPeak, mAdevPeak, moving);
  mSumAx = mSumAy = mSumAz = mSumGx = mSumGy = 0;
  mN = 0;
  mGxyPeak = mAdevPeak = 0;
}

void setup() {
  Bridge.begin();
  Monitor.begin();
  matrix.begin();
  memset(frame, 0, sizeof(frame));
  show();
  Bridge.provide("scroll_text", scroll_text);
  Bridge.provide("matrix_clear", matrix_clear);
  Bridge.provide("servo_to", servo_to);
  Bridge.provide("servo_stop", servo_stop);
  Bridge.provide("servo_raw", servo_raw);

  servoSoftStart();                              // center (and release) first, then measure the gyro bias

  sensorOk = initSensor();
  lastReinitMs = millis();
  reportedDown = !sensorOk;
  if (sensorOk) {
    char line[96];
    snprintf(line, sizeof(line), "MPU-6050 ready on %s at 0x%02X, measuring gyro bias: keep the board still",
             imuBusName, mpuAddr);
    status(line);
  } else {
    status("MPU-6050 not found (no ACK at 0x68/0x69 on Wire or Wire1), will keep retrying");
  }
  nextUs = micros();
}

void loop() {
  updateImu();
  updateScan();
  updateScroll();
  updateServo();
  notifyYaw();
  notifyMotion();
}
