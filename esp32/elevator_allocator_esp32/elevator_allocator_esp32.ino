/*
 * Smart Elevator Allocation System — ESP32 Hardware-in-the-Loop (HIL) Controller
 * ==============================================================================
 * Arduino C++ firmware for ESP32 (ESP-WROOM-32 / ESP32-S3 / ESP32-C3).
 *
 * Connects to WiFi and exposes a lightweight HTTP+JSON API conforming strictly to
 * the shared class contract (`data/elevator-contract.schema.json`):
 *   - GET  /health   -> {"status":"ok","device":"esp32-elevator-allocator"}
 *   - POST /config   -> Accepts SimulationConfig JSON (`seed` + `building`)
 *   - POST /allocate -> Accepts {"request": Request, "states": [ElevatorState, ...]}
 *                       Returns strict contract Response:
 *                       {"request_id": "...", "elevator_id": "..."}
 *
 * Dependencies (Arduino Library Manager):
 *   - ESP32 Board Package (built-in WiFi.h, WebServer.h)
 *   - ArduinoJson v7 (by Benoit Blanchon)
 */

#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <ArduinoJson.h>
#include <math.h>
#include <vector>
#include <algorithm>

// ==================== WiFi Configuration ====================
static const char* WIFI_SSID     = "YOUR_WIFI_SSID";
static const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
static const uint16_t HTTP_PORT  = 80;

// ==================== Algorithm Constants ====================
static const double CAPACITY_OVERFLOW_PENALTY_S = 1000000.0;
static const double ZONE_SPECIALIZATION_WEIGHT_S = 12.0;
static const size_t MAX_PAIRWISE_QUEUE_LEN = 22;

// ==================== Data Structures ====================
struct ElevatorSpec {
    String id;
    std::vector<int> floors;  // Sorted unique floors served by this elevator
    int initial_floor = 0;
    int max_persons = 10;
    double door_open_s = 2.0;
    double door_close_s = 2.0;
    double max_speed = 1.0;
    double accel = 0.5;
    double boarding_mean_s = 1.0;

    bool canServe(int floor) const {
        return std::binary_search(floors.begin(), floors.end(), floor);
    }

    double travelTime(double dist) const {
        if (dist <= 0.0) return 0.0;
        double d_crit = (max_speed * max_speed) / accel;
        if (dist >= d_crit) {
            return (dist / max_speed) + (max_speed / accel);
        }
        return 2.0 * sqrt(dist / accel);
    }
};

struct ElevatorLiveState {
    String id;
    int floor = 0;
    int persons = 0;
    std::vector<int> queue;
};

static WebServer server(HTTP_PORT);
static String g_buildingName = "";
static std::vector<ElevatorSpec> g_elevators;
static bool g_configured = false;

// ==================== Helper Functions ====================
static std::vector<int> deduplicateConsecutive(const std::vector<int>& stops) {
    std::vector<int> out;
    out.reserve(stops.size());
    for (int f : stops) {
        if (out.empty() || out.back() != f) {
            out.push_back(f);
        }
    }
    return out;
}

static bool parseFloorsField(JsonVariantConst floorsVar, std::vector<int>& outFloors) {
    outFloors.clear();
    if (floorsVar.is<JsonObjectConst>()) {
        JsonObjectConst obj = floorsVar.as<JsonObjectConst>();
        if (!obj["min"].is<int>() || !obj["max"].is<int>()) return false;
        int fmin = obj["min"].as<int>();
        int fmax = obj["max"].as<int>();
        if (fmax < fmin) return false;
        outFloors.reserve(static_cast<size_t>(fmax - fmin + 1));
        for (int f = fmin; f <= fmax; ++f) {
            outFloors.push_back(f);
        }
        return true;
    }
    if (floorsVar.is<JsonArrayConst>()) {
        JsonArrayConst arr = floorsVar.as<JsonArrayConst>();
        if (arr.size() == 0) return false;
        outFloors.reserve(arr.size());
        for (JsonVariantConst item : arr) {
            if (!item.is<int>()) return false;
            outFloors.push_back(item.as<int>());
        }
        std::sort(outFloors.begin(), outFloors.end());
        outFloors.erase(std::unique(outFloors.begin(), outFloors.end()), outFloors.end());
        return !outFloors.empty();
    }
    return false;
}

/*
 * Estimate total completion time and marginal insertion cost for inserting (src, dst)
 * into an elevator's current stop queue using exact constant-acceleration kinematics.
 */
static double estimateQueueDuration(
    const ElevatorSpec& spec,
    int startFloor,
    const std::vector<int>& stops,
    int targetFloor,
    double& outTargetArrival
) {
    double t = 0.0;
    int pos = startFloor;
    outTargetArrival = -1.0;

    for (size_t i = 0; i < stops.size(); ++i) {
        int nextFloor = stops[i];
        double dist = fabs(static_cast<double>(nextFloor - pos));
        t += spec.travelTime(dist);
        t += spec.door_open_s;
        if (nextFloor == targetFloor && outTargetArrival < 0.0) {
            outTargetArrival = t;
        }
        t += spec.boarding_mean_s + spec.door_close_s;
        pos = nextFloor;
    }
    if (outTargetArrival < 0.0) {
        outTargetArrival = t;
    }
    return t;
}

static double evaluateElevatorCost(
    const ElevatorSpec& spec,
    const ElevatorLiveState& st,
    int src,
    int dst,
    size_t minCapableFloors
) {
    std::vector<int> base = deduplicateConsecutive(st.queue);
    double dummy = 0.0;
    double baseDuration = estimateQueueDuration(spec, st.floor, base, st.floor, dummy);

    double bestMarginal = 1e18;
    const size_t n = base.size();

    // Bounded pairwise insertion search (ESP32-friendly O(n^2) capped at MAX_PAIRWISE_QUEUE_LEN)
    if (n <= MAX_PAIRWISE_QUEUE_LEN) {
        for (size_t i = 0; i <= n; ++i) {
            for (size_t j = i + 1; j <= n + 1; ++j) {
                std::vector<int> cand = base;
                cand.insert(cand.begin() + static_cast<long>(i), src);
                cand.insert(cand.begin() + static_cast<long>(j), dst);
                std::vector<int> cleaned = deduplicateConsecutive(cand);

                double newPassengerDropoff = 0.0;
                double totalDur = estimateQueueDuration(
                    spec, st.floor, cleaned, dst, newPassengerDropoff
                );
                // Delay imposed on existing queued stops + new passenger's system time
                double addedExistingDelay = std::max(0.0, totalDur - baseDuration) * (1.0 + 0.35 * static_cast<double>(st.persons));
                double score = newPassengerDropoff + addedExistingDelay;
                if (score < bestMarginal) {
                    bestMarginal = score;
                }
            }
        }
    } else {
        // Fast O(n) append fallback for very long queues
        std::vector<int> cand = base;
        cand.push_back(src);
        cand.push_back(dst);
        std::vector<int> cleaned = deduplicateConsecutive(cand);
        double newPassengerDropoff = 0.0;
        double totalDur = estimateQueueDuration(spec, st.floor, cleaned, dst, newPassengerDropoff);
        bestMarginal = newPassengerDropoff + std::max(0.0, totalDur - baseDuration);
    }

    // Capacity awareness: heavily penalize cars already at or over max_persons
    if (st.persons >= spec.max_persons) {
        bestMarginal += CAPACITY_OVERFLOW_PENALTY_S * static_cast<double>(st.persons - spec.max_persons + 1);
    }

    // Zone specialization opportunity cost: prefer specialized local/express cars over broad connectors
    if (minCapableFloors > 0 && spec.floors.size() > minCapableFloors) {
        double extraRatio = static_cast<double>(spec.floors.size() - minCapableFloors)
                          / static_cast<double>(minCapableFloors);
        bestMarginal += extraRatio * ZONE_SPECIALIZATION_WEIGHT_S;
    }

    return bestMarginal;
}

// ==================== HTTP Route Handlers ====================
static void handleHealth() {
    JsonDocument doc;
    doc["status"] = "ok";
    doc["device"] = "esp32-elevator-allocator";
    doc["configured"] = g_configured;
    doc["elevators"] = g_elevators.size();

    String out;
    serializeJson(doc, out);
    server.send(200, "application/json", out);
}

static void handleConfig() {
    if (!server.hasArg("plain")) {
        server.send(400, "application/json", "{\"error\":\"Missing JSON body\"}");
        return;
    }

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, server.arg("plain"));
    if (err) {
        server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
        return;
    }

    JsonObjectConst building = doc["building"].as<JsonObjectConst>();
    if (building.isNull() || !building["elevators"].is<JsonArrayConst>()) {
        server.send(400, "application/json", "{\"error\":\"Invalid SimulationConfig\"}");
        return;
    }

    std::vector<ElevatorSpec> parsed;
    for (JsonObjectConst elObj : building["elevators"].as<JsonArrayConst>()) {
        ElevatorSpec spec;
        spec.id = elObj["id"].as<String>();
        if (spec.id.length() == 0) {
            server.send(400, "application/json", "{\"error\":\"Empty elevator id\"}");
            return;
        }
        if (!parseFloorsField(elObj["floors"], spec.floors)) {
            server.send(400, "application/json", "{\"error\":\"Invalid elevator floors\"}");
            return;
        }
        spec.initial_floor   = elObj["initial_floor"] | 0;
        spec.max_persons     = elObj["max_persons"] | 10;
        spec.door_open_s     = elObj["door_open_s"] | 2.0;
        spec.door_close_s    = elObj["door_close_s"] | 2.0;
        spec.max_speed       = elObj["max_speed_floors_per_s"] | 1.0;
        spec.accel           = elObj["acceleration_floors_per_s2"] | 0.5;
        spec.boarding_mean_s = elObj["boarding_time_s"]["mean"] | 1.0;
        parsed.push_back(spec);
    }

    g_buildingName = building["name"].as<String>();
    g_elevators = std::move(parsed);
    g_configured = true;

    Serial.printf("[CONFIG] Loaded building '%s' (%u elevators)\n",
                  g_buildingName.c_str(), static_cast<unsigned>(g_elevators.size()));

    JsonDocument resp;
    resp["status"] = "configured";
    resp["building"] = g_buildingName;
    resp["elevators"] = g_elevators.size();
    String out;
    serializeJson(resp, out);
    server.send(200, "application/json", out);
}

static void handleAllocate() {
    if (!g_configured) {
        server.send(409, "application/json", "{\"error\":\"Building config not loaded; POST /config first\"}");
        return;
    }
    if (!server.hasArg("plain")) {
        server.send(400, "application/json", "{\"error\":\"Missing JSON body\"}");
        return;
    }

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, server.arg("plain"));
    if (err) {
        server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
        return;
    }

    JsonObjectConst reqObj = doc["request"].as<JsonObjectConst>();
    JsonArrayConst statesArr = doc["states"].as<JsonArrayConst>();
    if (reqObj.isNull() || statesArr.isNull()) {
        server.send(400, "application/json", "{\"error\":\"Expected 'request' and 'states'\"}");
        return;
    }

    String reqId = reqObj["request_id"].as<String>();
    int src = reqObj["src"].as<int>();
    int dst = reqObj["dst"].as<int>();
    if (reqId.length() == 0 || src == dst) {
        server.send(400, "application/json", "{\"error\":\"Invalid Request fields\"}");
        return;
    }

    // Parse live ElevatorState snapshots
    std::vector<ElevatorLiveState> states;
    for (JsonObjectConst stObj : statesArr) {
        ElevatorLiveState st;
        st.id = stObj["elevator_id"].as<String>();
        st.floor = stObj["floor"] | 0;
        st.persons = stObj["persons"] | 0;
        if (stObj["queue"].is<JsonArrayConst>()) {
            for (JsonVariantConst qf : stObj["queue"].as<JsonArrayConst>()) {
                st.queue.push_back(qf.as<int>());
            }
        }
        states.push_back(std::move(st));
    }

    // Determine minimum floor-set size among capable elevators (Rule 8 filter)
    size_t minCapableFloors = SIZE_MAX;
    for (const auto& spec : g_elevators) {
        if (spec.canServe(src) && spec.canServe(dst)) {
            if (spec.floors.size() < minCapableFloors) {
                minCapableFloors = spec.floors.size();
            }
        }
    }

    if (minCapableFloors == SIZE_MAX) {
        server.send(422, "application/json", "{\"error\":\"No elevator serves both src and dst\"}");
        return;
    }

    // Select lowest-cost eligible elevator with deterministic tie-breaking
    String bestId = "";
    double bestCost = 1e30;
    size_t bestQueueLen = SIZE_MAX;

    for (const auto& spec : g_elevators) {
        if (!spec.canServe(src) || !spec.canServe(dst)) {
            continue;
        }
        ElevatorLiveState live;
        live.id = spec.id;
        live.floor = spec.initial_floor;
        for (const auto& st : states) {
            if (st.id == spec.id) {
                live = st;
                break;
            }
        }

        double cost = evaluateElevatorCost(spec, live, src, dst, minCapableFloors);
        bool better = false;
        if (bestId.length() == 0) {
            better = true;
        } else if (cost < bestCost - 1e-6) {
            better = true;
        } else if (fabs(cost - bestCost) <= 1e-6) {
            if (live.queue.size() < bestQueueLen) {
                better = true;
            } else if (live.queue.size() == bestQueueLen && spec.id < bestId) {
                better = true;
            }
        }

        if (better) {
            bestId = spec.id;
            bestCost = cost;
            bestQueueLen = live.queue.size();
        }
    }

    Serial.printf("[ALLOC] %s (%d -> %d) => %s (cost=%.2fs)\n",
                  reqId.c_str(), src, dst, bestId.c_str(), bestCost);

    // Emit STRICT contract Response JSON: {"request_id", "elevator_id"} (additionalProperties: false)
    JsonDocument resp;
    resp["request_id"] = reqId;
    resp["elevator_id"] = bestId;
    String out;
    serializeJson(resp, out);
    server.send(200, "application/json", out);
}

// ==================== Arduino Entry Points ====================
void setup() {
    Serial.begin(115200);
    delay(200);
    Serial.println("\n=== Smart Elevator ESP32 Allocator Starting ===");

    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    Serial.printf("Connecting to WiFi '%s'", WIFI_SSID);
    while (WiFi.status() != WL_CONNECTED) {
        delay(400);
        Serial.print(".");
    }
    Serial.println();
    Serial.print("ESP32 Allocator ready at: http://");
    Serial.println(WiFi.localIP());

    server.on("/health", HTTP_GET, handleHealth);
    server.on("/config", HTTP_POST, handleConfig);
    server.on("/allocate", HTTP_POST, handleAllocate);
    server.begin();
}

void loop() {
    server.handleClient();
}
