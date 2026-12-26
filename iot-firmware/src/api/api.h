#pragma once

#include <Arduino.h>

constexpr int API_OFFLINE = -100;
constexpr int API_BEGIN_FAILED = -101;

int apiGet(const char* path, String& res);

int apiPost(const char* path, const String& body, String& res);