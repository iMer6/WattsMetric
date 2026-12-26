#include <Arduino.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <OneWire.h>
#include <esp_task_wdt.h>
#include <math.h>
#include <stdarg.h>
#include <string.h>
#include <time.h>

#include "api/api.h"
#include "logic/logic.h"
#include "settings/settings.h"

#ifndef ESP_ARDUINO_VERSION_MAJOR
#define ESP_ARDUINO_VERSION_MAJOR 2
#endif

const int PIN_DS18B20 = 4;
const int PIN_LED_SYNC = 2;
const int PIN_BTN_SIM_GAP = 15;
const int PIN_ADC_V = 34;
const int PIN_ADC_I = 35;

constexpr size_t QUEUE_CAPACITY = 360;
constexpr uint32_t BTN_DEBOUNCE_MS = 40;

WattsMetric::NodeConfig cfg{};
WattsMetric::RingQueue<WattsMetric::TelemetrySample, QUEUE_CAPACITY> queue;
WattsMetric::Ema voltage_filter(0.3f);
WattsMetric::Ema current_filter(0.3f);
WattsMetric::Ema temp_filter(0.3f);
WattsMetric::EnergyIntegrator energy;

OneWire one_wire(PIN_DS18B20);

float voltage_V = 0.0f;
float current_A = 0.0f;
float temperature_C = 0.0f;
int32_t illumination_Lux = 0;

bool btn_raw_prev = false;
bool btn_debounced_pressed = false;
uint32_t btn_debounce_at = 0;

int sim_gap = 0;
bool gap_pending = false;
bool last_sample_gap = false;
int64_t last_sample_epoch = 0;
uint32_t dropped_samples = 0;
uint32_t sent_batches = 0;

int net_failures = 0;
int last_http = 0;
uint32_t net_retry_at = 0;

uint32_t t_sensors = 0;
uint32_t t_sample = 0;
uint32_t t_send = 0;
uint32_t t_config = 0;
uint32_t t_wifi = 0;

bool config_due = true;
bool ntp_started = false;

void logMsg(const char *fmt, ...) {
    char buf[220];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    Serial.printf("[%7.1f] %s\n", millis() / 1000.0, buf);
}

bool timeSynced() { return time(nullptr) > 1700000000; }

void updateSimGapButton(uint32_t now_ms) {
    const bool pressed_now = digitalRead(PIN_BTN_SIM_GAP) == LOW;
    if (pressed_now != btn_raw_prev) {
        btn_raw_prev = pressed_now;
        btn_debounce_at = now_ms;
    }

    if ((now_ms - btn_debounce_at) >= BTN_DEBOUNCE_MS) {
        if (btn_debounced_pressed != pressed_now) {
            btn_debounced_pressed = pressed_now;
            if (btn_debounced_pressed) {
                gap_pending = true;
                logMsg("SIM_GAP button pressed");
            }
        }
    }

    sim_gap = btn_debounced_pressed || gap_pending ? 1 : 0;
}

bool readDS18B20(float &outC) {
    uint8_t addr[8];
    one_wire.reset_search();
    if (!one_wire.search(addr)) { return false; }
    if (OneWire::crc8(addr, 7) != addr[7]) { return false; }

    one_wire.reset();
    one_wire.select(addr);
    one_wire.write(0x44, 1);
    delay(30);

    one_wire.reset();
    one_wire.select(addr);
    one_wire.write(0xBE);

    uint8_t data[9];
    for (uint8_t i = 0; i < 9; i++) data[i] = one_wire.read();
    if (OneWire::crc8(data, 8) != data[8]) { return false; }

    const int16_t raw = (static_cast<int16_t>(data[1]) << 8) | data[0];
    outC = static_cast<float>(raw) / 16.0f;
    return true;
}

void readSensors() {
    const uint32_t now_ms = millis();
    const float phase = static_cast<float>(now_ms % 60000UL) / 60000.0f;

    float raw_voltage = 12.4f + 1.2f * sinf(phase * 6.2831853f);
    float raw_current = 0.42f + 0.18f * sinf(phase * 6.2831853f);
    if (analogRead(PIN_ADC_V) > 0) {
        raw_voltage = (analogRead(PIN_ADC_V) / 4095.0f) * 20.0f;
    }
    if (analogRead(PIN_ADC_I) > 0) {
        raw_current = (analogRead(PIN_ADC_I) / 4095.0f) * 5.0f;
    }

    float raw_temperature = 25.0f + 2.0f * cosf(phase * 6.2831853f);
    readDS18B20(raw_temperature);

    voltage_V = voltage_filter.update(raw_voltage * settings.voltageScale);
    current_A = current_filter.update(raw_current * settings.currentScale);
    temperature_C = temp_filter.update(raw_temperature + settings.tempOffsetC);
    illumination_Lux = static_cast<int32_t>(14000.0f + 7000.0f * sinf(phase * 6.2831853f));

    updateSimGapButton(now_ms);
}

void takeSample() {
    const int64_t epoch = timeSynced() ? static_cast<int64_t>(time(nullptr)) : 0;
    const bool time_ok = (epoch > 0);

    const bool time_gap = time_ok && WattsMetric::detectTimeGap(
        epoch,
        last_sample_epoch,
        settings.sampleS,
        settings.gapMultiplier
    );
    const bool is_gap = (sim_gap == 1) || gap_pending || time_gap;
    last_sample_gap = is_gap;
    gap_pending = false;
    sim_gap = btn_debounced_pressed ? 1 : 0;
    if (time_ok) { last_sample_epoch = epoch; }

    WattsMetric::TelemetrySample sample{
        epoch,
        voltage_V,
        current_A,
        temperature_C,
        static_cast<float>(illumination_Lux),
        is_gap,
        time_ok
    };

    if (queue.push(sample)) { dropped_samples++; }
    if (time_ok) { energy.addSample(epoch, voltage_V, current_A, is_gap); }
}

bool onHttp(int code) {
    last_http = code;
    const bool ok = (code > 0 && code < 500);
    if (ok) {
        net_failures = 0;
    } else {
        net_failures++;
        const uint32_t wait_ms = WattsMetric::backoffMs(net_failures, 5000, 300000);
        net_retry_at = millis() + wait_ms;
        digitalWrite(PIN_LED_SYNC, LOW);
        logMsg(
            "Server is unavaible now (code %d), retry after %lu seconds",
            code,
            static_cast<unsigned long>(wait_ms / 1000)
        );
    }

    if (code == 401 || code == 403) {
        logMsg("Authorisation error: (%d): chech your JWT token and source access", code);
    }
    return ok;
}

bool sendTelemetry() {
    if (queue.size() == 0) { return true; }

    if (settings.sourceId.isEmpty() || settings.iotId.isEmpty()) {
        logMsg("Not found source_id or iot_id -- sending failed");
        return false;
    }

    const size_t n = (
        queue.size() < settings.batchSize
        ? static_cast<size_t>(queue.size())
        : settings.batchSize
    );
    JsonDocument json_doc;
    JsonArray items = json_doc["measurements"].to<JsonArray>();
    char iso[32];

    for (size_t i = 0; i < n; i++) {
        const WattsMetric::TelemetrySample &s = queue.at(static_cast<int>(i));
        WattsMetric::formatISOUTC(s.epoch_sec, iso, sizeof iso);
        JsonObject json_obj = items.add<JsonObject>();
        json_obj["measured_at"] = iso;
        json_obj["voltage"] = serialized(String(s.voltage, 2));
        json_obj["current"] = serialized(String(s.current, 2));
        json_obj["temperature"] = serialized(String(s.temperature, 2));
        json_obj["illumination"] = s.illumination;
        json_obj["is_gap"] = s.is_gap;
    }

    String body, res;
    serializeJson(json_doc, body);

    const String path = (
        "/api/v1/telemetry/" + settings.sourceId +
        "/devices/" + settings.iotId +
        "/measurements/batch"
    );
    const int code = apiPost(path.c_str(), body, res);
    if (!onHttp(code)) { return false; }

    if (code == 200 || code == 201 || code == 422) {
        queue.pop(static_cast<int>(n));
        if (code == 200 || code == 201) {
            sent_batches++;
            digitalWrite(PIN_LED_SYNC, HIGH);
        }
        logMsg(
            "Telemetry: %u, HTTP %d, in queue %d",
            static_cast<unsigned>(n),
            code,
            queue.size()
        );
    }
    return true;
}

void fetchDeviceConfig() {
    if (settings.sourceId.isEmpty() || settings.iotId.isEmpty()) { return; }

    const String path = (
        "/api/v1/iot/" + settings.sourceId +
        "/devices/" + settings.iotId
    );
    String res, err;
    const int code = apiGet(path.c_str(), res);
    if (!onHttp(code) || code != 200) { return; }

    int64_t server_time = 0;
    WattsMetric::NodeConfig fresh{};
    if (!configParse(res, fresh, err, &server_time)) {
        logMsg("Sensor config rejected: %s", err.c_str());
        return;
    }

    if (!timeSynced() && server_time > 0) {
        struct timeval tv = {static_cast<time_t>(server_time), 0};
        settimeofday(&tv, nullptr);
        logMsg("Time synced with server");
    }

    if (memcmp(&fresh, &cfg, sizeof cfg) != 0) {
        cfg = fresh;
        configSave(cfg);
        settings.voltageScale = cfg.sc.voltage_scale;
        settings.currentScale = cfg.sc.current_scale;
        settings.tempOffsetC = cfg.sc.temperature_offset_c;
        settings.minLuxAlert = cfg.sc.min_lux_for_alert;
        settings.sampleS = cfg.sc.sampling_interval_s;
        settings.gapMultiplier = cfg.sc.gap_multiplier;
        logMsg("Sensor config updated in NVS");
    }
    config_due = false;
}

void wifiConnect() {
    if (settings.ssid.isEmpty()) { return; }

    WiFi.disconnect(true);
    delay(100);
    WiFi.mode(WIFI_STA);
    if (settings.ssid == "Wokwi-GUEST") {
        WiFi.begin(settings.ssid.c_str(), settings.pass.c_str(), 6);
    } else {
        WiFi.begin(settings.ssid.c_str(), settings.pass.c_str());
    }
    ntp_started = false;
}

void network() {
    const uint32_t now = millis();
    if (WiFi.status() != WL_CONNECTED) {
        if (now - t_wifi >= 30000) {
            t_wifi = now;
            wifiConnect();
        }
        return;
    }

    if (!ntp_started) {
        configTzTime(settings.tz.c_str(), "pool.ntp.org", "time.google.com");
        ntp_started = true;
    }

    if (settings.baseUrl.isEmpty() || static_cast<int32_t>(now - net_retry_at) < 0) { return; }

    if (config_due || (now - t_config >= 600000UL)) {
        fetchDeviceConfig();
        t_config = millis();
    }

    if (now - t_send >= static_cast<uint32_t>(settings.sendS) * 1000UL) {
        sendTelemetry();
        t_send = millis();
    }
}

void printDiag() {
    char ts[40] = "not syhced";
    if (timeSynced()) {
        WattsMetric::formatISOUTC(static_cast<int64_t>(time(nullptr)), ts, sizeof ts);
    }

    const float power = WattsMetric::instantPowerW(voltage_V, current_A);
    const bool anomaly = WattsMetric::isPowerDropAnomaly(
        voltage_V,
        current_A,
        static_cast<float>(illumination_Lux),
        temperature_C,
        25.0f,
        settings.minLuxAlert
    );

    Serial.printf(
        "UTC: %s | Wi-Fi: %s | HTTP: %d | Fails: %d\n",
        ts,
        WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-",
        last_http,
        net_failures
    );
    Serial.printf(
        "V=%.2f V, I=%.2f A, P=%.2f W, T=%.2f °C, lux=%ld, SIM_GAP=%d (last=%d)\n",
        voltage_V,
        current_A,
        power,
        temperature_C,
        static_cast<long>(illumination_Lux),
        sim_gap,
        last_sample_gap ? 1 : 0
    );
    Serial.printf(
        "Queue: %d/%d | lost: %lu | packages OK: %lu | E=%.4f Wh | alomaly=%d\n",
        queue.size(),
        queue.capacity(),
        static_cast<unsigned long>(dropped_samples),
        static_cast<unsigned long>(sent_batches),
        energy.wh(),
        anomaly ? 1 : 0
    );
}

void printHelp() {
    Serial.println(
        "help | show | set <key> <value> | save | reset | config | sync | diag | reboot\n"
        "Keys: ssid pass url source_id iot_id esp32_mac token tz\n"
        "      sample_s send_s batch_n gap_mul v_scale i_scale t_off min_lux nom_w"
    );
}

void handleConsole(String line) {
    line.trim();
    if (!line.length()) { return; }

    const int sp = line.indexOf(' ');
    const String cmd = sp < 0 ? line : line.substring(0, sp);
    String rest = sp < 0 ? "" : line.substring(sp + 1);
    rest.trim();

    if (cmd == "help") { printHelp(); return; }
    if (cmd == "show") { settingsPrint(Serial); return; }
    if (cmd == "set") {
        const int sp2 = rest.indexOf(' ');
        const String key = sp2 < 0 ? rest : rest.substring(0, sp2);
        const String val = sp2 < 0 ? "" : rest.substring(sp2 + 1);
        String err;
        if (settingsSet(key, val, err)) {
            Serial.printf("OK: %s (save in NVS)\n", key.c_str());
        } else {
            Serial.printf("Error: %s\n", err.c_str());
        }
        return;
    }
    if (cmd == "save") {
        settingsSave();
        configTzTime(settings.tz.c_str(), "pool.ntp.org", "time.google.com");
        net_failures = 0;
        net_retry_at = millis();
        config_due = true;
        Serial.println("WattsMetric settings saved in NVS");
        return;
    }
    if (cmd == "reset") {
        settingsReset();
        memset(&cfg, 0, sizeof cfg);
        energy.reset();
        Serial.println("Reset to factory settings");
        return;
    }
    if (cmd == "config") { configPrint(cfg, Serial); return; }
    if (cmd == "sync") {
        config_due = true;
        net_retry_at = millis();
        sendTelemetry();
        return;
    }
    if (cmd == "diag") { printDiag(); return; }
    if (cmd == "reboot") { ESP.restart(); return; }

    Serial.println("Unknown command, help?");
}

void readConsole() {
    static String line;
    while (Serial.available()) {
        const char ch = static_cast<char>(Serial.read());
        if (ch == '\r') { continue; }

        if (ch == '\n') {
            handleConsole(line);
            line = "";
        } else if (line.length() < 240) {
            line += ch;
        }
    }
}

void setup() {
    Serial.begin(115200);
    delay(200);
    Serial.println("\nWattsMetric ESP32 node -- help for reference");

    analogReadResolution(12);
    pinMode(PIN_LED_SYNC, OUTPUT);
    pinMode(PIN_BTN_SIM_GAP, INPUT_PULLUP);
    digitalWrite(PIN_LED_SYNC, LOW);

    esp_task_wdt_config_t wdt_config = {
        .timeout_ms = 30000,
        .trigger_panic = true
    };
    esp_task_wdt_init(&wdt_config);
    esp_task_wdt_add(nullptr);

    settingsLoad();
    if (configLoad(cfg)) {
        logMsg("Sensor configuration restored from NVS");
    } else {
        logMsg("No saved sensor configuration exists -- the local one is being used");
    }

    WiFi.mode(WIFI_STA);
    wifiConnect();
    configTzTime(settings.tz.c_str(), "pool.ntp.org", "time.google.com");
    settingsPrint(Serial);
}

void loop() {
    const uint32_t now = millis();
    esp_task_wdt_reset();
    readConsole();
    updateSimGapButton(now);

    if (now - t_sensors >= 500) {
        t_sensors = now;
        readSensors();
    }

    if (now - t_sample >= static_cast<uint32_t>(settings.sampleS) * 1000UL) {
        t_sample = now;
        takeSample();
    }

    network();
    delay(10);
}