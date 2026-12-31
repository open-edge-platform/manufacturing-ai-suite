# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Kapacitor UDF that predicts the defect class of a weld while it is in progress.

The UDF follows the weld sensor stream reading by reading. At ignition it runs
a gas check on the idle readings before the arc. At each checkpoint in the weld
it predicts the defect class that the finished weld will have. One alert is
raised for each weld, at the first point where the risk is high. The logic is
in weld_tracker.py, which the training script also uses.
"""

import logging
import os
import time
import warnings

from kapacitor.udf.agent import Agent, Handler
from kapacitor.udf import udf_pb2
import joblib
from sklearnex import patch_sklearn, config_context
patch_sklearn()

import weld_tracker as wt  # pylint: disable=wrong-import-position

warnings.filterwarnings(
    "ignore",
    message=".*Threading.*parallel backend is not supported by Extension for Scikit-learn.*"
)

log_level = os.getenv('KAPACITOR_LOGGING_LEVEL', 'INFO').upper()
enable_benchmarking = os.getenv('ENABLE_BENCHMARKING', 'false').upper() == 'TRUE'
total_no_pts = int(os.getenv('BENCHMARK_TOTAL_PTS', "0"))
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger()
logging.getLogger("sklearnex").setLevel(logging.WARNING)


class WeldDefectPredictorHandler(Handler):
    """Handler for the early weld defect prediction UDF."""

    def __init__(self, agent):
        self._agent = agent
        # Trusted model artifact from the UDF deployment package.
        self.bundle = joblib.load(os.path.abspath(os.getenv('MODEL_PATH')))
        self.device = os.getenv('DEVICE', 'auto').strip().lower() or 'auto'
        logger.info("Model trained with %s; inference device: %s",
                    self.bundle["versions"], self.device)
        self.predictors = {}
        self.points_received = {}
        self.max_points = total_no_pts

    def info(self):
        """ Return the InfoResponse. Describing the properties of this Handler
        """
        response = udf_pb2.Response()
        response.info.wants = udf_pb2.STREAM
        response.info.provides = udf_pb2.STREAM
        return response

    def init(self, _init_req):
        """ Initialize the Handler with the provided options.
        """
        response = udf_pb2.Response()
        response.init.success = True
        return response

    def snapshot(self):
        """ Create a snapshot of the running state of the process.
        """
        response = udf_pb2.Response()
        response.snapshot.snapshot = b''
        return response

    def restore(self, _restore_req):
        """ Restore a previous snapshot.
        """
        response = udf_pb2.Response()
        response.restore.success = False
        response.restore.error = 'not implemented'
        return response

    def begin_batch(self, _begin_req):
        """ A batch has begun.
        """
        raise NotImplementedError("batch processing is not supported")

    def _predict(self, model, features):
        with config_context(target_offload=self.device, allow_fallback_to_host=True):
            return model.predict_proba(features)

    @staticmethod
    def _reading(point):
        """Return the sensor values in wt.SENSORS order, or None if one is missing."""
        values = []
        for name in wt.SENSORS:
            if name in point.fieldsDouble:
                values.append(point.fieldsDouble[name])
            elif name in point.fieldsInt:
                values.append(float(point.fieldsInt[name]))
            else:
                logger.warning("Field '%s' is missing. Skipping prediction.", name)
                return None
        return values

    def point(self, point):
        """ A point has arrived.
        """
        start_time = time.time_ns()
        stream_src = None
        if "source" in point.tags:
            stream_src = point.tags["source"]
        elif "source" in point.fieldsString:
            stream_src = point.fieldsString["source"]

        if enable_benchmarking:
            if stream_src not in self.points_received:
                self.points_received[stream_src] = 0
            if self.points_received[stream_src] >= self.max_points:
                return
            self.points_received[stream_src] += 1

        if stream_src not in self.predictors:
            self.predictors[stream_src] = wt.WeldPredictor(self.bundle, self._predict)
        predictor = self.predictors[stream_src]
        reading = self._reading(point)
        alert_message = predictor.update(reading) if reading is not None else ""
        if alert_message:
            logger.info("Alert for source %s: %s", stream_src, alert_message)

        point.fieldsString["weld_phase"] = "welding" if predictor.welding else "idle"
        point.fieldsString["predicted_defect"] = predictor.predicted_defect
        point.fieldsString["alert_message"] = alert_message
        point.fieldsDouble["arc_seconds"] = predictor.arc_seconds
        point.fieldsDouble["prediction_seconds"] = predictor.prediction_seconds
        point.fieldsDouble["gas_risk"] = predictor.gas_risk
        point.fieldsDouble["defect_risk"] = predictor.defect_risk
        point.fieldsDouble["confidence"] = predictor.confidence
        point.fieldsDouble["risk_threshold"] = self.bundle["risk_threshold"]
        point.fieldsDouble["anomaly_status"] = 1.0 if predictor.alerted else 0.0
        point.fieldsDouble["alert_event"] = 1.0 if alert_message else 0.0

        time_now = time.time_ns()
        point.fieldsDouble["processing_time"] = time_now - start_time
        point.fieldsDouble["end_end_time"] = time_now - point.time

        response = udf_pb2.Response()
        response.point.CopyFrom(point)
        self._agent.write_response(response, True)

    def end_batch(self, _end_req):
        """ The batch is complete.
        """
        raise NotImplementedError("batch processing is not supported")


def main():
    """Start the UDF agent. Kapacitor captures anything that the UDF prints to STDERR."""
    agent = Agent()
    agent.handler = WeldDefectPredictorHandler(agent)
    agent.start()
    agent.wait()


if __name__ == '__main__':
    main()
