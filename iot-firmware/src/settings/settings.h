#pragma once

#include <Arduino.h>
#include "../logic/logic.h"

struct Settings {
    String ssid;
    String pass;
    String baseUrl;
    
    String sourceId; // UUID
    String iotId; // UUID
    String esp32Mac;
    String bearerToken; // JWT
    String tz; // POSIX TZ
    
    uint16_t sampleS; // measurement collection period (s)
    uint16_t sendS; // package dispatch period (s)
    uint16_t batchSize; // to 1000
    float gapMultiplier;
    float voltageScale;
    float currentScale;
    float tempOffsetC;
    float minLuxAlert;
    float nominalW;
};

extern Settings settings;

void settingsLoad();

void settingsSave();

void settingsReset();

bool settingsSet(const String& key, const String& value, String& err);

void settingsPrint(Stream& out);

bool configLoad(WattsMetric::NodeConfig& cfg);

void configSave(const WattsMetric::NodeConfig& cfg);

bool configParse(
    const String& json,
    WattsMetric::NodeConfig& out,
    String& err,
    int64_t* serverTime
);

void configPrint(const WattsMetric::NodeConfig& cfg, Stream& out);