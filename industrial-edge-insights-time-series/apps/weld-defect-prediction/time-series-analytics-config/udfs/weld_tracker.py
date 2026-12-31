# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Weld tracking, feature extraction, and prediction logic for early weld defect prediction.

The training script, the Kapacitor UDF, and the inference sample all import
this module, so that the live stream is segmented, summarized, and scored in
exactly the same way as the training data.
"""

import csv
from collections import deque

import numpy as np

# Order of the sensor values in each reading.
SENSORS = (
    "Pressure",
    "CO2 Weld Flow",
    "Feed",
    "Primary Weld Current",
    "Wire Consumed",
    "Secondary Weld Voltage",
)
_PRESSURE, _CURRENT, _WIRE, _VOLTAGE = 0, 3, 4, 5
# Sensors that are summarized over the window. Wire Consumed is a running
# total, so only its rate is used.
_SIGNALS = (0, 1, 2, 3, 5)

SAMPLE_RATE_HZ = 10
ARC_ON_CURRENT = 50.0       # A; at or above this the arc is on
ARC_START_READINGS = 3      # consecutive arc-on readings that confirm ignition
WELD_END_READINGS = 20      # consecutive arc-off readings that end a weld
PRE_ARC_READINGS = 20       # idle readings before ignition used by the gas check
CHECKPOINTS = (10, 20, 30, 50)  # arc-on readings at which a prediction is made

PRE_ARC_FEATURE_NAMES = ("pre_arc_pressure_mean", "pre_arc_pressure_min")
_STATS = ("mean", "std", "min", "max", "slope")
CHECKPOINT_FEATURE_NAMES = tuple(
    f"{SENSORS[i]}_{stat}" for i in _SIGNALS for stat in _STATS
) + (
    "wire_rate",
    "power_mean",
    "voltage_per_amp_mean",
    "arc_dropout_fraction",
) + PRE_ARC_FEATURE_NAMES


def read_csv(path):
    """Read a sensor CSV file into readings, each a list of floats in SENSORS order."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = [name.strip() for name in next(reader)]
        columns = [header.index(name) for name in SENSORS]
        return [[float(row[i]) for i in columns] for row in reader if row]


def pre_arc_features(idle_rows):
    """Summarize gas pressure over the idle readings just before ignition."""
    pressure = np.asarray(idle_rows, dtype=np.float64)[:, _PRESSURE]
    return np.array([pressure.mean(), pressure.min()], dtype=np.float32)


def checkpoint_features(arc_rows, elapsed_readings, pre_arc):
    """Summarize the arc-on readings seen so far in a weld.

    arc_rows: arc-on readings since ignition, oldest first.
    elapsed_readings: all readings since ignition, including arc dropouts.
    pre_arc: output of pre_arc_features() for this weld.
    """
    rows = np.asarray(arc_rows, dtype=np.float64)
    count = rows.shape[0]
    signals = rows[:, _SIGNALS]
    steps = np.arange(count, dtype=np.float64)
    steps -= steps.mean()
    slope = steps @ (signals - signals.mean(axis=0)) / (steps @ steps)
    stats = np.stack(
        [signals.mean(axis=0), signals.std(axis=0), signals.min(axis=0),
         signals.max(axis=0), slope],
        axis=1,
    ).ravel()
    current = rows[:, _CURRENT]
    voltage = rows[:, _VOLTAGE]
    extra = [
        (rows[-1, _WIRE] - rows[0, _WIRE]) / count,
        (current * voltage).mean(),
        (voltage / current).mean(),
        1.0 - count / float(elapsed_readings),
    ]
    return np.concatenate([stats, extra, pre_arc]).astype(np.float32)


class WeldTracker:  # pylint: disable=too-few-public-methods
    """Follow one sensor stream and report weld events reading by reading.

    update() returns a list of events for the reading it receives:
      ("arc_start", pre_arc_features)       ignition is confirmed
      ("checkpoint", arc_readings, features) a prediction point is reached
      ("weld_end",)                          the weld is over
    A weld that starts before enough idle readings were seen reports no
    arc_start or checkpoint events, because its ignition was not observed.
    """

    def __init__(self):
        self._idle = deque(maxlen=PRE_ARC_READINGS + ARC_START_READINGS)
        self.welding = False
        self.arc_readings = 0
        # Consecutive arc-on readings while idle, or arc-off readings while welding.
        self._run = 0
        self._elapsed = 0
        self._arc_rows = []
        self._pre_arc = None

    def update(self, reading):
        """Process one reading, given in SENSORS order."""
        arc_on = reading[_CURRENT] >= ARC_ON_CURRENT
        if self.welding:
            return self._update_welding(reading, arc_on)
        self._idle.append(reading)
        self._run = self._run + 1 if arc_on else 0
        if self._run < ARC_START_READINGS:
            return []
        return self._start_weld()

    def _start_weld(self):
        rows = list(self._idle)
        idle_rows = rows[:-ARC_START_READINGS]
        self._idle.clear()
        self.welding = True
        self._run = 0
        self.arc_readings = ARC_START_READINGS
        self._elapsed = ARC_START_READINGS
        self._arc_rows = rows[-ARC_START_READINGS:]
        if len(idle_rows) < PRE_ARC_READINGS:
            self._pre_arc = None
            return []
        self._pre_arc = pre_arc_features(idle_rows)
        return [("arc_start", self._pre_arc)]

    def _update_welding(self, reading, arc_on):
        self._elapsed += 1
        if not arc_on:
            self._run += 1
            if self._run < WELD_END_READINGS:
                return []
            self.welding = False
            self._run = 0
            self.arc_readings = 0
            self._arc_rows = []
            return [("weld_end",)]
        self._run = 0
        self.arc_readings += 1
        if self._pre_arc is None or self.arc_readings > CHECKPOINTS[-1]:
            return []
        self._arc_rows.append(reading)
        if self.arc_readings not in CHECKPOINTS:
            return []
        features = checkpoint_features(self._arc_rows, self._elapsed, self._pre_arc)
        return [("checkpoint", self.arc_readings, features)]


NO_WELD = "No_Weld"
PENDING = "Pending"


class WeldPredictor:  # pylint: disable=too-many-instance-attributes
    """Predict the defect class of each weld in one sensor stream.

    bundle: the model bundle saved by the training script.
    predict_proba: optional callable (model, features) -> class probabilities
    for a 2-D feature array. The UDF uses it to select the inference device.
    """

    def __init__(self, bundle, predict_proba=None):
        self._bundle = bundle
        self._predict = predict_proba or (lambda model, features: model.predict_proba(features))
        self._good = bundle["classes"].index(bundle["good_label"])
        self._tracker = WeldTracker()
        self._reset()

    def _reset(self):
        self.gas_risk = 0.0
        self.defect_risk = 0.0
        self.confidence = 0.0
        self.prediction_seconds = 0.0
        self.alerted = False
        self._predicted = PENDING

    @property
    def welding(self):
        """True while a weld is in progress."""
        return self._tracker.welding

    @property
    def arc_seconds(self):
        """Arc-on time in the current weld."""
        return self._tracker.arc_readings / SAMPLE_RATE_HZ

    @property
    def predicted_defect(self):
        """Latest predicted class, PENDING before the first checkpoint, or NO_WELD."""
        return self._predicted if self.welding else NO_WELD

    def update(self, reading):
        """Process one reading, given in SENSORS order.

        Returns an alert message when this reading raises the alert for the
        weld, and an empty string otherwise. Each weld raises one alert at most.
        """
        alert = ""
        for event in self._tracker.update(reading):
            message = self._handle(event)
            if message and not self.alerted:
                self.alerted = True
                alert = message
        return alert

    def _handle(self, event):
        if event[0] == "weld_end":
            self._reset()
            return ""
        if event[0] == "arc_start":
            features = event[1].reshape(1, -1)
            self.gas_risk = float(self._predict(self._bundle["gas_model"], features)[0][1])
            if self.gas_risk < self._bundle["gas_threshold"]:
                return ""
            return ("Porosity risk at ignition: no shielding gas pressure before the arc "
                    f"(gas risk {self.gas_risk:.2f})")
        model = self._bundle["classifiers"][event[1]]
        probabilities = self._predict(model, event[2].reshape(1, -1))[0]
        best = int(probabilities.argmax())
        self._predicted = self._bundle["classes"][best]
        self.confidence = float(probabilities[best])
        self.defect_risk = float(1.0 - probabilities[self._good])
        self.prediction_seconds = event[1] / SAMPLE_RATE_HZ
        if self.defect_risk < self._bundle["risk_threshold"]:
            return ""
        return (f"Defect risk {self.defect_risk:.2f} at {self.prediction_seconds:.0f} s "
                f"into the weld: predicted {self._predicted} "
                f"(confidence {self.confidence:.2f})")
