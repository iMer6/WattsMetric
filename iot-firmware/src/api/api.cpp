#include "api.h"
#include "../settings/settings.h"

#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>

static int request(
    const char* method,
    const char* path,
    const String* body,
    String& res
) {
    bool is_invalid_url = (
        settings.baseUrl.isEmpty() || 
        WiFi.status() != WL_CONNECTED
    );
    if (is_invalid_url) {
        return API_OFFLINE;
    }

    WiFiClient plain;
    WiFiClientSecure secure;

    bool is_tls = settings.baseUrl.startsWith("https://");
    if (is_tls) {
        secure.setInsecure();
    }

    HTTPClient http;
    const String url = settings.baseUrl + path;

    const bool ok = is_tls ? http.begin(secure, url) : http.begin(plain, url);
    if(!ok) {
        return API_BEGIN_FAILED;
    }

    http.setConnectTimeout(5000);
    http.setTimeout(5000);

    bool has_token = !settings.bearerToken.isEmpty();
    if (has_token) {
        http.addHeader("Authorization", "Bearer " + settings.bearerToken);
    }

    bool has_mac = !settings.esp32Mac.isEmpty();
    if (has_mac) {
        http.addHeader("X-ESP32-MAC", settings.esp32Mac);
    }

    int code = -1;

    bool is_method_POST = strcmp(method, "POST") == 0;
    if (is_method_POST) {
        http.addHeader("Content-Type", "application/json");
        code = http.POST(body ? *body : String("{}"));
    } else {
        code = http.GET();
    }

    res = code > 0 ? http.getString() : String();
    
    http.end();
    return code;
}

int apiGet(const char* path, String& res) {
    return request("GET", path, nullptr, res);
}

int apiPost(const char* path, const String& body, String& res) {
    return request("POST", path, &body, res);
}