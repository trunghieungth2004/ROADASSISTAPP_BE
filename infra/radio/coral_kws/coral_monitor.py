import glob
import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import tflite_runtime.interpreter as tflite

MODEL = os.getenv(
    "RADIO_CORAL_MONITOR_MODEL",
    "/models/kws/model_edgetpu.tflite",
)
INTERVAL = float(os.getenv("RADIO_CORAL_MONITOR_INTERVAL", "5"))
PORT = int(os.getenv("RADIO_CORAL_MONITOR_PORT", "8092"))
LATENCIES: deque[float] = deque(maxlen=200)
STATE = {
    "status": "starting",
    "model": os.path.basename(MODEL),
    "runs": 0,
    "error": None,
    "lastAt": None,
    "device": None,
    "inputShape": None,
    "outputShape": None,
    "latencyMs": None,
    "p95LatencyMs": None,
}
LOCK = threading.Lock()


def device_info() -> dict:
    for vendor_path in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        base = os.path.dirname(vendor_path)
        try:
            vendor = open(vendor_path, encoding="utf-8").read().strip()
            product = open(os.path.join(base, "idProduct"), encoding="utf-8").read().strip()
        except OSError:
            continue
        if vendor == "18d1" and product == "9302":
            def read(name: str) -> str | None:
                try:
                    return open(os.path.join(base, name), encoding="utf-8").read().strip()
                except OSError:
                    return None
            return {
                "present": True,
                "vendor": vendor,
                "product": product,
                "bus": read("busnum"),
                "device": read("devnum"),
                "speed": read("speed"),
            }
    return {"present": False}


def run() -> None:
    interpreter = None
    input_detail = None
    output_detail = None
    try:
        interpreter = tflite.Interpreter(
            model_path=MODEL,
            experimental_delegates=[tflite.load_delegate("libedgetpu.so.1")],
        )
        interpreter.allocate_tensors()
        input_detail = interpreter.get_input_details()[0]
        output_detail = interpreter.get_output_details()[0]
        with LOCK:
            STATE["inputShape"] = [int(value) for value in input_detail["shape"]]
            STATE["outputShape"] = [int(value) for value in output_detail["shape"]]
            STATE["device"] = device_info()
            STATE["status"] = "online"
    except Exception as error:
        with LOCK:
            STATE["status"] = "error"
            STATE["error"] = str(error)[:500]
            STATE["device"] = device_info()
        return
    rng = np.random.default_rng(42)
    while True:
        try:
            shape = tuple(int(value) for value in input_detail["shape"])
            if input_detail["dtype"] == np.uint8:
                value = rng.integers(0, 256, shape, dtype=np.uint8)
            else:
                value = np.zeros(shape, dtype=input_detail["dtype"])
            interpreter.set_tensor(input_detail["index"], value)
            started = time.perf_counter()
            interpreter.invoke()
            latency = (time.perf_counter() - started) * 1000
            with LOCK:
                LATENCIES.append(latency)
                STATE["runs"] += 1
                STATE["lastAt"] = time.time()
                STATE["latencyMs"] = round(float(np.mean(LATENCIES)), 3)
                STATE["p95LatencyMs"] = round(float(np.percentile(LATENCIES, 95)), 3)
                STATE["error"] = None
        except Exception as error:
            with LOCK:
                STATE["status"] = "error"
                STATE["error"] = str(error)[:500]
        time.sleep(max(0.5, INTERVAL))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self.send_response(404)
            self.end_headers()
            return
        with LOCK:
            payload = dict(STATE)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args) -> None:
        return


def main() -> None:
    threading.Thread(target=run, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(json.dumps({"started": True, "port": PORT, "model": MODEL}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
