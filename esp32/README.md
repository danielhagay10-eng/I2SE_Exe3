# ESP32 Hardware-in-the-Loop (HIL) Allocator

This directory provides the microcontroller-side implementation of the Smart Elevator Allocation Algorithm and a local PC HIL emulator speaking the exact same WiFi HTTP+JSON contract protocol.

## Wire Protocol (Contract-Compliant JSON)

All messages conform strictly to [`data/elevator-contract.schema.json`](../data/elevator-contract.schema.json):

| Endpoint | Method | Request Body | Response Body |
| :--- | :--- | :--- | :--- |
| `/health` | `GET` | *(empty)* | `{"status": "ok", "device": "...", "configured": bool, "elevators": int}` |
| `/config` | `POST` | Contract `SimulationConfig` (`{"seed", "building"}`) | `{"status": "configured", "building": "...", "elevators": int}` |
| `/allocate` | `POST` | `{"request": <Contract Request>, "states": [<Contract ElevatorState>, ...]}` | Strict contract `Response`: `{"request_id": "...", "elevator_id": "..."}` |

## 1. Option A — Arduino C++ Firmware (`elevator_allocator_esp32/elevator_allocator_esp32.ino`)

1. Open `esp32/elevator_allocator_esp32/elevator_allocator_esp32.ino` in **Arduino IDE** (with ESP32 board support installed).
2. Install **ArduinoJson v7** via the Library Manager.
3. Set `WIFI_SSID` and `WIFI_PASSWORD` at the top of the sketch and flash your ESP32.
4. Read the ESP32 IP address from the Serial Monitor (`115200` baud), e.g. `http://192.168.1.50`.
5. Run the PC simulator against the ESP32:
   ```bash
   python main.py --mode ESP32 --esp32-endpoint http://192.168.1.50 --num-calls 30
   ```

## 2. Option B — MicroPython Firmware (`micropython/main.py`)

1. Flash standard MicroPython onto the ESP32.
2. Edit `WIFI_SSID` and `WIFI_PASSWORD` in `esp32/micropython/main.py` and upload it to the board (`mpremote cp esp32/micropython/main.py :main.py`).
3. Reset the board, note its IP address, and run:
   ```bash
   python main.py --mode ESP32 --esp32-endpoint http://<ESP32_IP> --num-calls 30
   ```

## 3. Option C — Local PC HIL Emulator (No Hardware Required)

To verify the full WiFi HTTP+JSON protocol end-to-end without a physical board:

```bash
# Terminal 1 — Start the ESP32 HIL emulator
python esp32/esp32_mock_server.py --port 8080 --verbose

# Terminal 2 — Run the PC simulator (or GUI!) against the emulator
python main.py --mode ESP32 --esp32-endpoint http://127.0.0.1:8080 --num-calls 30
python main.py --gui --mode ESP32 --esp32-endpoint http://127.0.0.1:8080
```
