# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import math
import json
import logging
import pickle # nosec B403 - loads trusted model file from operator-configured MODEL_PATH, not untrusted input
import re
import time
from datetime import timedelta
from urllib.request import Request, urlopen

import numpy as np
from sklearnex import config_context, patch_sklearn

logging.getLogger("sklearnex").setLevel(logging.INFO)
patch_sklearn()

MODEL_CACHE = {}
POINTS_RECEIVED = {}
INPUT_TABLE = "wind-turbine-data"
OUTPUT_TABLE = "wind-turbine-anomaly-data"


def _batch_window_delta(args):
    batch_window = str((args or {}).get("batch_window", "3m")).strip()
    match = re.fullmatch(r"([1-9][0-9]*)([smhd])", batch_window)
    if not match:
        raise ValueError("batch_window must be a positive duration in seconds, minutes, hours, or days")
    value, unit = match.groups()
    unit_name = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[unit]
    return timedelta(**{unit_name: int(value)})


class _BatchLines:
    def __init__(self, line_builders):
        self._line_builders = list(line_builders)
        self._built = None

    def build(self):
        if self._built is None:
            lines = [str(line.build()) for line in self._line_builders]
            if not lines:
                raise ValueError("Cannot build an empty line protocol batch")
            self._built = "\n".join(lines)
        return self._built


def _load_model(args):
    model_path = args.get("model_path") if args else None
    if not model_path:
        raise ValueError("model_path is required in trigger arguments")
    if model_path not in MODEL_CACHE:
        with open(model_path, "rb") as model_file:
            MODEL_CACHE[model_path] = pickle.load(model_file)  # nosec B301 - trusted model artifact from operator-configured MODEL_PATH
    return MODEL_CACHE[model_path]


def _should_predict(wind_speed, actual_power):
    if not math.isfinite(float(wind_speed)) or not math.isfinite(float(actual_power)):
        return False
    if wind_speed <= 3 or (wind_speed > 3 and actual_power < 50) or wind_speed > 14:
        return False
    return True


def _anomaly_status(predicted_power, actual_power):
    if predicted_power <= 0:
        return 0.0
    error = np.float32((predicted_power - actual_power) / predicted_power)
    if error <= np.float32(0.1):
        return 0.0
    if error < np.float32(0.3):
        return 0.3
    if error < np.float32(0.6):
        return 0.6
    return 1.0


def _publish_alerts(influxdb3_local, args, messages):
    if not messages or not args:
        return
    for message in messages:
        influxdb3_local.info("Anomaly detected", message)
    if args.get("mqtt_host"):
        client = None
        try:
            import paho.mqtt.client as mqtt

            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            if args.get("mqtt_tls_ca"):
                client.tls_set(ca_certs=args["mqtt_tls_ca"])
            client.connect(args["mqtt_host"], int(args.get("mqtt_port", "1883")), keepalive=10)
            client.loop_start()
            pending = [
                client.publish(
                    args.get("mqtt_topic", "alerts/wind_turbine"),
                    message,
                    qos=int(args.get("mqtt_qos", "1")),
                )
                for message in messages
            ]
            for publish_result, message in zip(pending, messages):
                if publish_result.rc != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError("MQTT publication failed")
                publish_result.wait_for_publish(timeout=5)
                if not publish_result.is_published():
                    raise TimeoutError("MQTT publication did not complete")
                influxdb3_local.info(
                    "ALERT " + args.get("mqtt_topic", "alerts/wind_turbine"), message
                )
        except Exception as error:
            influxdb3_local.warn("Unable to publish Wind Turbine MQTT alert:", error)
        finally:
            if client is not None:
                client.loop_stop()
                client.disconnect()
    if args.get("opcua_url"):
        for message in messages:
            try:
                from urllib.parse import urlsplit
                if urlsplit(args["opcua_url"]).scheme.lower() not in ("http", "https"):
                    raise ValueError("OPC UA alert URL must use HTTP or HTTPS")
                request = Request(
                    args["opcua_url"],
                    data=json.dumps({"alert": message}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=5) as response: # nosec B310 - URL scheme is validated as HTTP or HTTPS
                    if response.status >= 400:
                        raise RuntimeError(f"OPC UA alert API returned HTTP {response.status}")
                influxdb3_local.info("ALERT sent to OPC UA server:", message)
            except Exception as error:
                influxdb3_local.warn("Unable to forward Wind Turbine OPC UA alert:", error)


def _process_rows(influxdb3_local, rows, args):
    if not rows:
        return

    benchmark_total_pts = int((args or {}).get("benchmark_total_pts", 0))
    eligible = []
    point_info = []
    for row in rows:
        if benchmark_total_pts > 0:
            source = row.get("source")
            source_points = POINTS_RECEIVED.get(source, 0)
            if source_points >= benchmark_total_pts:
                continue
            POINTS_RECEIVED[source] = source_points + 1

        wind_speed = row.get("wind_speed")
        actual_power = row.get("grid_active_power")
        analytic = wind_speed is not None and actual_power is not None
        should_predict = analytic and _should_predict(wind_speed, actual_power)
        point_info.append((row, analytic, should_predict))
        if should_predict:
            eligible.append([np.float32(wind_speed)])

    predictions = []
    inference_ns_per_point = 0
    if eligible:
        inference_start_ns = time.time_ns()
        device = (args or {}).get("device", "auto")
        if isinstance(device, str):
            device = device.strip().lower()
            if device == "gpu":
                import dpctl

                device = dpctl.SyclQueue("gpu")
        with config_context(
            target_offload=device,
            allow_fallback_to_host=True,
        ):
            predictions = _load_model(args).predict(np.asarray(eligible, dtype=np.float32))
        inference_ns_per_point = (time.time_ns() - inference_start_ns) / len(eligible)

    prediction_index = 0
    alert_messages = []
    output_lines = []
    for row, analytic, should_predict in point_info:
        point_start_ns = time.time_ns()
        anomaly_status = 0.0
        predicted_power = None
        if should_predict:
            predicted_power = np.float32(predictions[prediction_index])
            prediction_index += 1
            anomaly_status = _anomaly_status(
                predicted_power,
                np.float32(row["grid_active_power"]),
            )

        result = LineBuilder(OUTPUT_TABLE)
        if row.get("source") is not None:
            result.tag("source", row["source"])
        for field in ("wind_speed", "grid_active_power"):
            if row.get(field) is not None:
                result.float64_field(field, float(row[field]))
        result.bool_field("analytic", analytic)
        result.float64_field("anomaly_status", anomaly_status)
        now_ns = time.time_ns()
        result.float64_field(
            "processing_time",
            float(now_ns - point_start_ns + inference_ns_per_point),
        )
        if row.get("time") is not None:
            result.float64_field("end_end_time", float(now_ns - int(row["time"])))
            result.time_ns(int(row["time"]))
        if predicted_power is not None:
            result.float64_field("poc_predicted_power", float(predicted_power))
        output_lines.append(result)
        if anomaly_status > 0:
            alert_messages.append(
                f"Anomaly detected for wind speed: {row.get('wind_speed')} "
                f"Grid Active Power: {row.get('grid_active_power')} "
                f"Anomaly Status: {anomaly_status}"
            )

    if output_lines:
        influxdb3_local.write_sync(_BatchLines(output_lines), no_sync=True)

    _publish_alerts(influxdb3_local, args, alert_messages)


def process_writes(influxdb3_local, table_batches, args=None):
    for table_batch in table_batches:
        if table_batch["table_name"] == INPUT_TABLE:
            _process_rows(influxdb3_local, table_batch["rows"], args)


def process_scheduled_call(influxdb3_local, schedule_time, args=None):
    window_end = schedule_time
    window_start = window_end - _batch_window_delta(args)
    window_start = window_start.strftime("%Y-%m-%d %H:%M:%S")
    window_end = window_end.strftime("%Y-%m-%d %H:%M:%S")
    rows = influxdb3_local.query(
        f'SELECT * FROM "{INPUT_TABLE}" '
        f"WHERE time >= '{window_start}'::TIMESTAMP "
        f"AND time < '{window_end}'::TIMESTAMP ORDER BY time"
    )
    influxdb3_local.info("Processing Wind Turbine window", window_start, window_end, "rows", len(rows))
    _process_rows(influxdb3_local, rows, args)
