#pragma once

#include <cstddef>
#include <cstdint>

namespace WattsMetric {

struct SensorCalibration {
    float voltage_scale; // voltage calibration coefficient
    float current_scale; // current calibration coefficient
    float temperature_offset_c; // correction DS18B20 (°C)
    float min_lux_for_alert; // illuminance threshold (lx)
    uint16_t sampling_interval_s; // polling interval (s)
    float gap_multiplier; // missed-check multiplier
};

struct TelemetrySample {
    int64_t epoch_sec;
    float voltage; // V (INA3221 / INA219)
    float current; // A
    float temperature; // C (DS18B20)
    int32_t illumination; // lux (BH1750)
    bool is_gap;
    bool time_valid;
};

struct NodeConfig {
    uint16_t version;
    bool valid;
    SensorCalibration sc;
};

struct LocalTime {
    int32_t date;
    int day_of_week;
    int32_t sec;
    int32_t prevDate;
    int prev_day_of_week;
};

bool calibrationValid(const SensorCalibration&);

float instantPowerW(float voltage, float current);

float expectedPowerW(float illumination_c, float temperature_c, float nominal_w = 12.0f);

bool isPowerDropAnomaly(
    float voltage,
    float current,
    float illumination_lux,
    float temperature_c,
    float threshold_pct = 25.0f, /// permissible % drop in power
    float min_lux = 5000.0f
);

bool detectTimeGap(
    int64_t current_epoch,
    int64_t prev_epoch,
    uint16_t interval_s,
    float multiplier = 2.0f
);

/**
 * @brief Exponential Moving Average (EMA) low-pass filter for streaming data.
 * 
 * Maintains a smoothed estimate of a scalar signal using the recurrence:
 * `yₜ = yₜ₋₁ + α · (xₜ - yₜ₋₁)`
 * 
 * On the first call after construction of reset(), the filter initialises
 * directly to the input sample to avoid startup bias from zero.
 * 
 * @note This class performs no validation or clamping on @p alpha or input 
 * samples (Nan or Inf) and is not thread-safe.
 */
class Ema {

public:
    /**
     * @brief Constructs an EMA filter with the given smoothing factor.
     *
     * @param alpha smoothing factor, typically in (0, 1]. Smaller values yield
     * stronger smoothing and slower response; values near 1 track changes more rapidly.
     */
    explicit Ema(float alpha) : alpha_(alpha) {}

    /**
     * @brief Updates the filter with a new sample and returns the smoothed value.
     *
     * Initializes the internal state to @p x on the first call after construction or reset().
     *
     * @param x new input sample.
     * 
     * @return Updated smoothed value.
     */
    float update(float x) {
        value_ = has_ ? value_ + alpha_ * (x - value_) : x;
        has_ = true;

        return value_;
    }

    /**
     * @brief Returns the current smoothed value.
     *
     * Returns 0.0f if update() has not been called since construction.
     * After reset(), returns the last stored value until the next update().
     *
     * @return Current filter output.
     */
    float value() const { return value_; }
    
    /**
     * @brief Resets initialization state so the next update() seeds from input.
     */
    void reset() { has_ = false; }

private:
    float alpha_; /// Smoothing factor applied to innovation.
    float value_ = 0.0f; /// Current smoothed output value.
    bool has_ = false; /// True once initialised by update().
};

/**
 * @brief Integrates electrical power samples over time into watt-hours (Wh).
 *
 * Feeds timestamped voltage and current samples using trapezoidal integration
 * between consecutive valid points.
 *
 * Set `is_gap` to `true` when telemetry is missing or discontinuous
 * so energy is not integrated across the outage.
 * 
 * @note A single sample initializes state and does not change `wh()`.
 * @note Not thread-safe; synchronize external access if shared.
 */
class EnergyIntegrator {

public:
    /** @brief Adds a telemetry sample and updates accumulated energy.
     *
     * @param epoch_sec Sample timestamp in Unix epoch seconds.
     * @param voltage Instantaneous voltage in volts (V).
     * @param current Instantaneous current in amperes (A).
     * @param is_gap True if a measurement gap precedes or invalidates this
     * interval; skips integration for the step.
     */
    void addSample(
        int64_t epoch_sec,
        float voltage,
        float current,
        bool is_gap
    );

    /**
     * @brief Returns the accumulated energy in watt-hours (Wh).
     *
     * @return Total integrated energy since construction or the last reset().
     */
    double wh() const { return wh_; }

    /**
     * @brief Clears accumulated energy and resets integration state.
     *
     * The next call to addSample() is treated as the first sample.
     */
    void reset();

private:
    bool has_prev_ = false; /// True after at least one sample has been seen.
    int64_t prev_epoch_ = 0; /// Timestamp of the previous sample (seconds).
    float prev_power_w_ = 0.0f; /// Power of the previous sample in watts (W).
    bool prev_gap_ = false; /// Gap flag from the previous sample.
    double wh_ = 0.0; /// Accumulated energy in watt-hours (Wh).
};

uint32_t backoffMs(std::size_t failures, uint32_t baseMs, uint32_t maxMs);

/**
 * @brief Fixed-capacity ring buffer that overwrites the oldest element on overflow.
 *
 * Stores up to @p N elements contiguously in a stack/member array. When full,
 * calling push() drops the oldest element and reports that a drop occurred.
 *
 * @tparam T element type; must be default-constructible and copy-assignable.
 * @tparam N maximum number of elements in the queue; must be greater than 0.
 *
 * @note Not thread-safe; synchronize external access if shared across threads.
 */
template<typename T, std::size_t N>
class RingQueue {
    static_assert(N > 0, "RingQueue capacity N must be greater than 0");

public:
    /**
     * @brief Appends an element to the back of the queue.
     *
     * If the queue is already full, the oldest element is discarded before
     * inserting @p value.
     *
     * @param value element to insert.
     * @return true if the oldest element was dropped to make room, false otherwise.
     */
    bool push(const T& value) {
        bool dropped = false;

        bool is_queue_full = count_ == N;
        if (is_queue_full) {
            head_ = (head_ + 1) % N;
            --count_;
            dropped = true;
        }

        buf_[(head_ + count_) % N] = value;
        count_++;

        return dropped;
    }

    /**
     * @brief Accesses the element at logical index @p i from the front.
     *
     * @param i zero-based index in `[0, size())`.
     * 
     * @return Const reference to the element at position @p i.
     */
    const T& at(std::size_t i) const { return buf_[(head_ + i) % N]; }

    /**
     * @brief Removes up to @p n oldest elements from the front of the queue.
     *
     * If @p n exceeds size(), all stored elements are removed.
     *
     * @param n number of elements to discard.
     */
    void pop (std::size_t n) {
        if (n > count_) { n = count_; }
        head_ = (head_ + n) % N;
        count_ -= n;
    }

    /**
     * @brief Returns the number of elements currently stored.
     *
     * @return Current element count in `[0, capacity())`.
     */
    std::size_t size() const { return count_; }

    /**
     * @brief Returns the maximum capacity of the queue.
     *
     * @return Compile-time capacity @p N.
     */
    constexpr std::size_t capacity() const { return N; }

private:
    T buf_[N]; /// Backing storage for queued elements.
    std::size_t head_ = 0; /// Index of the oldest element in buffer.
    std::size_t count_ = 0; /// Number of currently valid elements.
};

/**
 * @brief Converts a civil (Gregorian) calendar date into days since the epoch.
 *
 * Maps a year, month, and day to a linear day count (typically relative to
 * `1970-01-01`, matching Unix epoch conventions).
 *
 * @param year calendar year.
 * @param month month of year in `[1, 12]`.
 * @param day day of month in `[1, 31]`.
 * 
 * @return Number of days from the reference epoch to the given date.
 */
int64_t daysFromCivil(int year, int month, int day);

/**
 * @brief Parses an ISO 8601 timestamp string into Unix epoch seconds.
 *
 * @param str null-terminated C string containing an ISO 8601 date/time value.
 * @param epoch output pointer receiving the parsed Unix epoch timestamp in seconds.
 * Must not be null.
 * 
 * @return `true` if parsing succeeded, `false` on invalid input or null pointer.
 */
bool parseISO8601(const char* str, int64_t* epoch);

/**
 * @brief Formats Unix epoch seconds as an ISO 8601 UTC string into a buffer.
 *
 * Writes at most `n - 1` characters plus a null terminator when `n > 0`.
 *
 * @param epoch Unix epoch timestamp in seconds.
 * @param buf destination character buffer.
 * @param n size of @p buf in bytes (including space for the null terminator).
 */
void formatISOUTC(int64_t epoch, char* buf, std::size_t n);

/**
 * @brief Parses a time-of-day string into a compact signed representation.
 *
 * Typically returns seconds since `00:00:00`, or a negative error code if
 * parsing fails (verify exact error convention in the implementation).
 *
 * @param str null-terminated C string containing the time of day (`HH:MM:SS`).
 * 
 * @return Parsed time-of-day value, or a negative value on error.
 */
int32_t parseTimeOfDay(const char* str);

/**
 * @brief Parses a calendar date string into a compact integer representation.
 *
 * Exact encoding (such as `YYYYMMDD` or days relative to an epoch) and error
 * sentinel values depend on the implementation.
 *
 * @param str null-terminated C string containing a date (for example, `YYYY-MM-DD`).
 *
 * @return Encoded date value, or a negative/error value if invalid.
 */
int32_t parseDate(const char* str);

}