# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Replay sensor CSV files through the early weld defect predictor.

The files are read in sorted order as one continuous stream, the same way the
MQTT publisher sends them. One line is printed for each weld that is found.
"""

# The setup below is the same as in train.py, so that each script runs alone.
# pylint: disable=duplicate-code
import argparse
import sys
from pathlib import Path

try:
    from sklearnex import patch_sklearn
except ImportError as exc:
    raise ImportError(
        "scikit-learn-intelex is required. Install the packages in requirements.txt."
    ) from exc

patch_sklearn()

# pylint: disable=wrong-import-position
import joblib

APP_DIR = Path(__file__).resolve().parent.parent
# The udfs folder is packed into the UDF deployment package, which rejects
# compiled files. Do not write bytecode there.
sys.dont_write_bytecode = True
sys.path.insert(0, str(APP_DIR / "time-series-analytics-config" / "udfs"))
import weld_tracker as wt  # noqa: E402
# pylint: enable=wrong-import-position


def parse_args():
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("csv_dir", nargs="?", type=Path, default=APP_DIR / "simulation-data",
                        help="Folder of sensor CSV files (default: the simulation data)")
    parser.add_argument("--model", type=Path, default=APP_DIR / "time-series-analytics-config"
                        / "models" / "weld_defect_predictor.pkl")
    return parser.parse_args()


def replay(predictor, files):
    """Yield a summary for each weld in the stream."""
    weld = None
    for path in files:
        for reading in wt.read_csv(path):
            alert = predictor.update(reading)
            if not predictor.welding:
                if weld:
                    yield weld
                weld = None
                continue
            if weld is None:
                weld = {"file": path.stem, "gas_risk": predictor.gas_risk,
                        "predictions": {}, "alert": ""}
            if predictor.prediction_seconds and \
                    predictor.prediction_seconds not in weld["predictions"]:
                weld["predictions"][predictor.prediction_seconds] = (
                    predictor.predicted_defect, predictor.defect_risk)
            if alert:
                weld["alert"] = f"{predictor.arc_seconds:.1f} s: {alert}"
    if weld:
        yield weld


def main():
    """Replay the files and print the predictions."""
    args = parse_args()
    files = sorted(args.csv_dir.glob("*.csv"))
    if not files:
        sys.exit(f"No CSV files in {args.csv_dir}")
    bundle = joblib.load(args.model)
    seconds = [c / wt.SAMPLE_RATE_HZ for c in bundle["checkpoints"]]
    print(f"Alert threshold: defect risk >= {bundle['risk_threshold']}, "
          f"gas risk >= {bundle['gas_threshold']}\n")
    for weld in replay(wt.WeldPredictor(bundle), files):
        print(f"{weld['file']}  (gas risk {weld['gas_risk']:.2f})")
        for second in seconds:
            name, risk = weld["predictions"].get(second, ("-", 0.0))
            print(f"  {second:>3.0f} s  {name:34} defect risk {risk:.2f}")
        print(f"  alert  {weld['alert'] or 'none'}\n")


if __name__ == "__main__":
    main()
