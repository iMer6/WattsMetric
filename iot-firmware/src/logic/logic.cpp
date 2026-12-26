#include "logic.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

namespace WattsMetric {

constexpr int64_t SECONDS_PER_MINUTE = 60;
constexpr int64_t SECONDS_PER_HOUR = 3600;
constexpr int64_t SECONDS_PER_DAY = 86400;

bool calibrationValid(const SensorCalibration& sc) {
    const bool is_valid = (
        sc.voltage_scale > 0.0f &&
        sc.current_scale > 0.0f &&
        sc.min_lux_for_alert >= 0.0f &&
        sc.sampling_interval_s >= 1 &&
        sc.gap_multiplier >= 1.1f
    );
    return is_valid;
}

float instantPowerW(float voltage, float current) {
    const float power = voltage * current;
    return power > 0.0f ? power : 0.0f;
}

float expectedPowerW(float illumination_lux, float temperature_c, float nominal_w) {
    const bool is_valid_illumination = illumination_lux > 0.0f;
    const bool is_valid_nominal = nominal_w > 0.0f;
    if (!is_valid_illumination || !is_valid_nominal) { return 0.0f; }

    float irradiance_factor = illumination_lux / 1000.0f;
    if (irradiance_factor > 1.0f) { irradiance_factor = 1.0f; }

    const float temperature_coefficient = -0.004f; // typical temperature coefficient of the panel
    float temperature_factor = 1.0f + temperature_coefficient * (temperature_c - 25.0f);
    if (temperature_factor < 0.2f) { temperature_factor = 0.2f; }

    const float power = nominal_w * irradiance_factor * temperature_factor;
    return power;
}

bool isPowerDropAnomaly(
    float voltage,
    float current,
    float illumination_lux,
    float temperature_c,
    float threshold_pct,
    float min_lux
) {
    if (illumination_lux < min_lux) { return false; }

    const float expected_power = expectedPowerW(illumination_lux, temperature_c);
    if (expected_power <= 0.01f) { return false; }

    const float actual_power = instantPowerW(voltage, current);
    const float drop_pct = ((expected_power - actual_power) / expected_power) * 100.0f;

    const bool is_anomaly = drop_pct >= threshold_pct;
    return is_anomaly;
}

bool detectTimeGap(
    int64_t current_epoch,
    int64_t prev_epoch,
    uint16_t interval_s,
    float multiplier
) {
    const bool has_invalid_inputs = (
        current_epoch <= 0 ||
        prev_epoch <= 0 ||
        interval_s == 0
    );
    if (has_invalid_inputs) { return false; }

    const int64_t delta_time = current_epoch - prev_epoch;
    const bool is_non_monotonic = delta_time <= 0;
    if (is_non_monotonic) { return false; }

    const double limit = static_cast<double>(interval_s) * static_cast<double>(multiplier);
    const bool is_gap = static_cast<double>(delta_time) > limit;
    return is_gap;
}

void EnergyIntegrator::addSample(
    int64_t epoch_sec,
    float voltage,
    float current,
    bool is_gap
) {
    const float power_now = instantPowerW(voltage, current);
    if (!has_prev_) {
        has_prev_ = true;
        prev_epoch_ = epoch_sec;
        prev_power_w_ = power_now;
        prev_gap_ = is_gap;

        return;
    }

    const int64_t delta_time_s = epoch_sec - prev_epoch_;
    const bool can_accumulate_energy = (
        delta_time_s > 0 &&
        !is_gap &&
        !prev_gap_
    );
    if (can_accumulate_energy) {
        const double prev_power = static_cast<double>(prev_power_w_);
        const double current_power = static_cast<double>(power_now);
        const double delta_hours = static_cast<double>(delta_time_s) / 3600.0;

        const double avg_w = 0.5 * (prev_power + current_power);
        wh_ += avg_w * delta_hours;
    }

    prev_epoch_ = epoch_sec;
    prev_power_w_ = power_now;
    prev_gap_ = is_gap;
}

void EnergyIntegrator::reset() {
    has_prev_ = false;
    prev_epoch_ = 0;
    prev_power_w_ = 0.0f;
    prev_gap_ = false;
    wh_ = 0.0;
}

uint32_t backoffMs(std::size_t failures, uint32_t baseMs, uint32_t maxMs) {
    if (failures == 0) { return 0; }

    constexpr std::size_t MAX_SHIFT = 16;
    const std::size_t shift = (failures - 1) > MAX_SHIFT ? MAX_SHIFT : (failures - 1);
    
    const uint64_t scaled_delay_ms = static_cast<uint64_t>(baseMs) << shift;
    const uint32_t capped_delay_ms = (
        scaled_delay_ms > maxMs ? maxMs : static_cast<uint32_t>(scaled_delay_ms)
    );
    return capped_delay_ms;
}

/// @brief https://howardhinnant.github.io/date_algorithms.html
int64_t daysFromCivil(int y, int m, int d) {
    y -= m <= 2;
    const int64_t era = (y >= 0 ? y : y - 399) / 400;
    const int yoe = y - era * 400;
    const int doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    const int doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + doe - 719468;
}

/// @brief https://howardhinnant.github.io/date_algorithms.html
static void civilFromDays(int64_t z, int* y, int* m, int* d) {
    z += 719468;
    const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    const int doe = static_cast<int>(z - era * 146097);
    const int yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const int doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const int mp = (5 * doy + 2) / 153;
    *d = doy - (153 * mp + 2) / 5 + 1;
    *m = mp + (mp < 10 ? 3 : -9);
    *y = static_cast<int>(yoe + era * 400) + (*m <= 2);
}

bool parseFixedDigits(const char* p, int count, int* out) {
    int value = 0;
    for (int i = 0; i < count; ++i) {
        if (p[i] < '0' || p[i] > '9') { return false; }
        value = value * 10 + (p[i] - '0');
    }
    *out = value;
    return true;
}

bool isValidTimeRanges(int mo, int d, int h, int mi, int se) {
    const bool is_valid_ranges = (
        (1 <= mo && mo <= 12) &&
        (1 <= d && d <= 31) &&
        (0 <= h && h <= 23) &&
        (0 <= mi && mi <= 59) &&
        (0 <= se && se <= 60)
    );
    return is_valid_ranges;
}

const char* skipFractionalSeconds(const char* p) {
    if (*p != '.') { return p; }

    ++p;
    while (*p >= '0' && *p <= '9') { ++p; }

    return p;
}

bool parseTimezoneOffsetSeconds(const char* p, int64_t* offset_seconds) {
    const bool is_empty_or_UTC = (*p == '\0' || *p == 'Z');
    if (is_empty_or_UTC) {
        const bool has_trailing_after_z = (*p == 'Z' && p[1] != '\0');
        if (has_trailing_after_z) { return false; }

        *offset_seconds = 0;
        return true;
    }

    const bool has_valid_sign = (*p == '+' || *p == '-');
    if (!has_valid_sign) { return false; }

    const int sign = (*p == '-') ? -1 : 1;
    int oh = 0;
    int om = 0;

    const bool is_invalid_format = (
        !parseFixedDigits(p + 1, 2, &oh) ||
        p[3] != ':' ||
        !parseFixedDigits(p + 4, 2, &om) ||
        p[6] != '\0' ||
        oh > 23 ||
        om > 59
    );
    if (is_invalid_format) { return false; }

    *offset_seconds = sign * (oh * SECONDS_PER_HOUR + om * SECONDS_PER_MINUTE);
    return true;
}

bool parseISO8601(const char* str, int64_t* epoch) {
    const bool has_missing_input = (!str || !epoch);
    if (has_missing_input) { return false; }

    int y = 0, mo = 0, d = 0, h = 0, mi = 0, se = 0;
    const bool has_valid_date_time_format =
        parseFixedDigits(str, 4, &y) && str[4] == '-' &&
        parseFixedDigits(str + 5, 2, &mo) && str[7] == '-' &&
        parseFixedDigits(str + 8, 2, &d) && str[10] == 'T' &&
        parseFixedDigits(str + 11, 2, &h) && str[13] == ':' &&
        parseFixedDigits(str + 14, 2, &mi) && str[16] == ':' &&
        parseFixedDigits(str + 17, 2, &se);
    if (!has_valid_date_time_format) { return false; }

    const bool has_valid_ranges = isValidTimeRanges(mo, d, h, mi, se);
    if (!has_valid_ranges) { return false; }

    const char* tail = skipFractionalSeconds(str + 19);

    int64_t offset_seconds = 0;
    const bool has_valid_offset = parseTimezoneOffsetSeconds(tail, &offset_seconds);
    if (!has_valid_offset) { return false; }

    const int64_t days = daysFromCivil(y, mo, d);
    const int64_t local_seconds = h * SECONDS_PER_HOUR + mi * SECONDS_PER_MINUTE + se;
    *epoch = days * SECONDS_PER_DAY + local_seconds - offset_seconds;
    
    return true;
}

void formatISOUTC(int64_t epoch, char* buf, size_t n) {
    if (epoch < 0) epoch = 0;
    const int64_t days = epoch / 86400;
    const int32_t sec = static_cast<int32_t>(epoch - days * 86400);
    int y, m, d;
    civilFromDays(days, &y, &m, &d);
    snprintf(
        buf,
        n,
        "%04d-%02d-%02dT%02d:%02d:%02dZ",
        y, m, d,
        static_cast<int>(sec / 3600),
        static_cast<int>((sec / 60) % 60),
        static_cast<int>(sec % 60)
    );
}

int32_t parseTimeOfDay(const char* str) {
    if (!str) { return -1; }

    int h = 0, m = 0, sec = 0;
    const int n = sscanf(str, "%2d:%2d:%2d", &h, &m, &sec);

    const bool is_valid = (
        (n >= 2) && 
        (0 <= h && h <= 23) && 
        (0 <= m && m <= 59) && 
        (0 <= sec && sec <= 59)
    );
    if (!is_valid) { return -1; }

    int32_t seconds = h * 3600 + m * 60 + sec;
    return seconds;
}

int32_t parseDate(const char* str) {
    if (!str) { return -1; }

    int y = 0, m = 0, d = 0;
    const int parsed_count = sscanf(str, "%4d-%2d-%2d", &y, &m, &d);

    const bool is_valid = (
        (parsed_count == 3) && 
        (1 <= m && m <= 12) && 
        (1 <= d && d <= 31)
    );
    if (!is_valid) { return -1; }

    return y * 10000 + m * 100 + d;
}

}