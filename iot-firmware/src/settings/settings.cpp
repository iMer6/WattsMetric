#include "settings.h"
#include "../logic/logic.h"

#include <ArduinoJson.h>
#include <Preferences.h>
#include <WiFi.h>

#if __has_include("../secrets.h")
#include "../secrets.h"
#endif

#ifndef WM_WIFI_SSID
#define WM_WIFI_SSID "Wokwi-GUEST"
#endif

#ifndef WM_WIFI_PASS
#define WM_WIFI_PASS ""
#endif

#ifndef WM_API_BASE_URL
#define WM_API_BASE_URL ""
#endif

#ifndef WM_SOURCE_ID
#define WM_SOURCE_ID ""
#endif

#ifndef WM_IOT_ID
#define WM_IOT_ID ""
#endif

#ifndef WM_BEARER_TOKEN
#define WM_BEARER_TOKEN ""
#endif

Settings settings;
static Preferences preferences;
static const char* NS = "wattsmetric";

static void defaults() {
    settings.ssid = WM_WIFI_SSID;
    settings.pass = WM_WIFI_PASS;
    settings.baseUrl = WM_API_BASE_URL;

    settings.sourceId = WM_SOURCE_ID;
    settings.iotId = WM_IOT_ID;
    settings.esp32Mac = WiFi.macAddress();
    settings.bearerToken = WM_BEARER_TOKEN;
    settings.tz = "EET-2EEST,M3.5.0/3,M10.5.0/4";
    
    settings.sampleS = 10;
    settings.sendS = 30;
    settings.batchSize = 100;
    settings.gapMultiplier = 2.0f;
    settings.voltageScale = 1.0f;
    settings.currentScale = 1.0f;
    settings.tempOffsetC = 0.0f;
    settings.minLuxAlert = 5000.0f;
    settings.nominalW = 12.0f;
}

void settingsLoad() {
    defaults();
    preferences.begin(NS, true);

    settings.ssid = preferences.getString("ssid", settings.ssid);
    settings.pass = preferences.getString("pass", settings.pass);
    settings.baseUrl = preferences.getString("url", settings.baseUrl);
    
    settings.sourceId = preferences.getString("source_id", settings.sourceId);
    settings.iotId = preferences.getString("iot_id", settings.iotId);
    settings.esp32Mac = preferences.getString("mac", settings.esp32Mac);
    settings.bearerToken = preferences.getString("token", settings.bearerToken);
    settings.tz = preferences.getString("tz", settings.tz);
    
    settings.sampleS = preferences.getUShort("sample_s", settings.sampleS);
    settings.sendS = preferences.getUShort("send_s", settings.sendS);
    settings.batchSize = preferences.getUShort("batch_size", settings.batchSize);
    settings.gapMultiplier = preferences.getFloat("gap_multiplier", settings.gapMultiplier);
    settings.voltageScale = preferences.getFloat("voltage_scale", settings.voltageScale);
    settings.currentScale = preferences.getFloat("current_scale", settings.currentScale);
    settings.tempOffsetC = preferences.getFloat("temperature_offset", settings.tempOffsetC);
    settings.minLuxAlert = preferences.getFloat("min_lux_alert", settings.minLuxAlert);
    settings.nominalW = preferences.getFloat("nominal_w", settings.nominalW);
    
    preferences.end();
}

void settingsSave() {
    preferences.begin(NS, false);
    
    preferences.putString("ssid", settings.ssid);
    preferences.putString("pass", settings.pass);
    preferences.putString("url", settings.baseUrl);

    preferences.putString("source_id", settings.sourceId);
    preferences.putString("iot_id", settings.iotId);
    preferences.putString("mac", settings.esp32Mac);
    preferences.putString("token", settings.bearerToken);
    preferences.putString("tz", settings.tz);
    
    preferences.putUShort("sample_s", settings.sampleS);
    preferences.putUShort("send_s", settings.sendS);
    preferences.putUShort("batch_size", settings.batchSize);
    preferences.putFloat("gap_multiplier", settings.gapMultiplier);
    preferences.putFloat("voltage_scale", settings.voltageScale);
    preferences.putFloat("current_scale", settings.currentScale);
    preferences.putFloat("temperature_offset", settings.tempOffsetC);
    preferences.putFloat("min_lux_alert", settings.minLuxAlert);
    preferences.putFloat("nominal_w", settings.nominalW);
    
    preferences.end();
}

void settingsReset() {
    preferences.begin(NS, false);
    preferences.clear();
    preferences.end();
    defaults();
}

struct NumKey {
    const char* key;
    float lo;
    float hi;
};

static const NumKey NUM_KEYS[]{
    {"sample_s", 1, 3600},
    {"send_s", 5, 3600},
    {"batch_size", 1, 1000},
    {"gap_multiplier", 1.1f, 10.0f},
    {"voltage_scale", 0.01f, 100.0f},
    {"current_scale", 0.01f, 100.0f},
    {"temperature_offset", -50.0f, 50.0f},
    {"min_lux_alert", 0.0f, 100000.0f},
    {"nominal_w", 0.1f, 5000.0f},
};

static uint16_t clampU16(float value) {
    if (value < 0.0f) { return 0; }
    if (value > 65535.0f) { return 65535; }

    return static_cast<uint16_t>(value);
}

static bool assignNum(const String& key, float value) {
    if (key == "sample_s") { settings.sampleS = clampU16(value); return true; }
    if (key == "send_s") { settings.sendS = clampU16(value); return true; }
    if (key == "batch_size") { settings.batchSize = clampU16(value); return true; }
    if (key == "gap_multiplier") { settings.gapMultiplier = value; return true; }
    if (key == "voltage_scale") { settings.voltageScale = value; return true; }
    if (key == "current_scale") { settings.currentScale = value; return true; }
    if (key == "temperature_offset") { settings.tempOffsetC = value; return true; }
    if (key == "min_lux_alert") { settings.minLuxAlert = value; return true; }
    if (key == "nominal_w") { settings.nominalW = value; return true; }
    return false;
}

bool settingsSet(
    const String& key,
    const String& value,
    String& error
) {
    if (key == "ssid") { settings.ssid = value; return true; }
    if (key == "pass") { settings.pass = value; return true; }
    if (key == "url") {
        bool is_valid_url = value.startsWith("http://") || value.startsWith("https://");
        if (value.length() && !is_valid_url) {
            error = "URL must starts with http:// or https://";
            return false;
        }
        
        settings.baseUrl = value;

        while (settings.baseUrl.endsWith("/")) {
            settings.baseUrl.remove(settings.baseUrl.length() - 1);
        }
        return true;
    }
    
    if (key == "source_id") { settings.sourceId = value; return true; }
    if (key == "iot_id") { settings.iotId = value; return true; }
    if (key == "esp32_mac") { settings.esp32Mac = value; return true; }
    if (key == "token") { settings.bearerToken = value; return true; }
    if (key == "tz") { settings.tz = value; return true; }

    for (const NumKey& k : NUM_KEYS) {
        if (key != k.key) continue;

        char* end = nullptr;
        const float v = strtof(value.c_str(), &end);
        if (end == value.c_str() || *end) {
            error = "number expected";
            return false;
        }
        if (v < k.lo || v > k.hi) {
            error = String("acceptable range (") + k.lo + ".." + k.hi + ")";
            return false;
        }
        assignNum(key, v);
        return true;
    }
    error = "unknown parameter";
    return false;
}

void settingsPrint(Stream& out) {
    const String masked = (
        settings.bearerToken.length() > 8 
        ? settings.bearerToken.substring(0, 6) + "…" 
        : (settings.bearerToken.length() ? "***" : "(empty)")
    );
    
    out.printf(
        "ssid=%s url=%s\n",
        settings.ssid.c_str(),
        settings.baseUrl.length() ? settings.baseUrl.c_str() : "(offline)"
    );
    out.printf(
        "source_id=%s iot_id=%s mac=%s token=%s\n",
        settings.sourceId.c_str(),
        settings.iotId.c_str(),
        settings.esp32Mac.c_str(),
        masked.c_str()
    );
    out.printf(
        "sample_s=%u send_s=%u batch_n=%u gap_mul=%.2f\n",
        settings.sampleS,
        settings.sendS,
        settings.batchSize,
        settings.gapMultiplier
    );
    out.printf(
        "v_scale=%.3f i_scale=%.3f t_off=%.2f min_lux=%.0f nom_w=%.1f\n",
        settings.voltageScale,
        settings.currentScale,
        settings.tempOffsetC,
        settings.minLuxAlert,
        settings.nominalW
    );
}

bool configLoad(WattsMetric::NodeConfig& cfg) {
    preferences.begin(NS, true);
    
    const size_t n = preferences.getBytesLength("sensor_cfg");
    const bool ok = (
        n == sizeof(WattsMetric::NodeConfig) && 
        preferences.getBytes("sensor_cfg", &cfg, n) == n && 
        cfg.version == 1 && 
        cfg.valid
    );
    
    preferences.end();
    if (!ok) memset(&cfg, 0, sizeof(cfg));
    
    return ok;
}

void configSave(const WattsMetric::NodeConfig& cfg) {
    preferences.begin(NS, false);
    preferences.putBytes("sensor_cfg", &cfg, sizeof(cfg));
    preferences.end();
}

bool configParse(
    const String& json,
    WattsMetric::NodeConfig& out,
    String& error,
    int64_t* serverTime
) {
    JsonDocument json_doc;
    const DeserializationError deser_err = deserializeJson(json_doc, json);
    if (deser_err) {
        error = String("JSON: ") + deser_err.c_str();
        return false;
    }

    WattsMetric::NodeConfig node_config{};
    node_config.version = 1;
    JsonObjectConst json_obj = json_doc["sensor_config"].as<JsonObjectConst>();
    node_config.sc.voltage_scale = json_obj["voltage_scale"] | settings.voltageScale;
    node_config.sc.current_scale = json_obj["current_scale"] | settings.currentScale;
    node_config.sc.temperature_offset_c = json_obj["temperature_offset_c"] | settings.tempOffsetC;
    node_config.sc.min_lux_for_alert = json_obj["min_lux_for_alert"] | settings.minLuxAlert;
    node_config.sc.sampling_interval_s = json_obj["sampling_interval_seconds"] | settings.sampleS;
    node_config.sc.gap_multiplier = json_doc["telemetry_gap_multiplier"] | settings.gapMultiplier;

    if (!WattsMetric::calibrationValid(node_config.sc)) {
        error = "incorrect senson configuration";
        return false;
    }

    if (serverTime) {
        int64_t ts = 0;
        *serverTime = WattsMetric::parseISO8601(json_doc["server_time"] | "", &ts) ? ts : 0;
    }

    node_config.valid = true;
    out = node_config;
    return true;
}

void configPrint(const WattsMetric::NodeConfig& cfg, Stream& out) {
    if (!cfg.valid) {
        out.println("No senson configuration");
        return;
    }

    out.printf(
        "v_scale=%.3f i_scale=%.3f t_off=%.2f sample_s=%u gap_mul=%.2f\n",
        cfg.sc.voltage_scale,
        cfg.sc.current_scale,
        cfg.sc.temperature_offset_c,
        cfg.sc.sampling_interval_s,
        cfg.sc.gap_multiplier
    );
}