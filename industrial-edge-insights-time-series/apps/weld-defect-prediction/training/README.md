# Weld Defect Prediction — Training and Inference Sample

`train.py` builds the model for the Weld Defect Prediction sample app.
`inference_sample.py` replays sensor CSV files through the model without the Docker stack.

Both scripts use scikit-learn with the Intel® Extension for Scikit-learn\*.
Both scripts import `../time-series-analytics-config/udfs/weld_tracker.py`.
The Kapacitor User Defined Function (UDF) imports the same file.
Thus, training and deployment find the welds and calculate the features in the same way.

## What the Model Predicts

| Point in the weld | Model | Input |
|---|---|---|
| Ignition | Gas check, a small `RandomForestClassifier` | Mean and minimum of `Pressure` in the 2 seconds before the arc |
| 1, 2, 3, and 5 seconds of arc-on time | One `RandomForestClassifier` for each checkpoint | Summary of the arc-on readings since ignition |

For each sensor, the summary has the mean, the standard deviation, the minimum, the maximum,
and the slope. It also has the wire rate, the mean power, the voltage for each ampere,
the share of arc dropouts, and the two gas check inputs.

The gas check predicts the two porosity classes against all other classes.
Each checkpoint classifier predicts one of the 12 classes in the dataset.

## Environment Setup

Use Python 3.13.

```bash
cd apps/weld-defect-prediction/training
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` has the versions of scikit-learn and scikit-learn-intelex that the
Time Series Analytics Microservice pins in its `requirements.txt`.
The microservice loads the model with these packages.
If the microservice changes these versions, change `requirements.txt` and train the model again.

## Get the Dataset

1. Open the
   [Intel Robotic Welding Multimodal Dataset](https://huggingface.co/datasets/IntelLabs/Intel_Robotic_Welding_Multimodal_Dataset)
   page.
2. Accept the conditions and request access. The license permits use for research only.
3. Download `intel_robotic_welding_dataset.tar.gz`. The file size is approximately 40 GB.
4. Extract the file. The extracted folder contains `manifest.csv`.

## Train the Model

```bash
python train.py --data-dir /path/to/intel_robotic_welding_dataset
```

The script does these steps:

1. It reads `manifest.csv` and selects the welds of steel type `FE410`.
2. It holds out the welding sessions of the welds in `../simulation-data`.
3. It runs the weld tracker over each sensor CSV file and collects the features.
4. It runs a 5-fold cross-validation that keeps each session in one fold.
5. It sets the risk threshold. A maximum of 5% of the good welds raise an alert in the cross-validation.
6. It trains the final models on all training sessions.
7. It evaluates the final models on the held-out sessions.

The script writes these files to `../time-series-analytics-config/models`:

| File | Content |
|---|---|
| `weld_defect_predictor.pkl` | The gas check, the checkpoint classifiers, the classes, and the thresholds |
| `weld_defect_predictor.txt` | The evaluation report |
| `weld_defect_predictor.json` | The versions, the features, the held-out sessions, and the scores |

Options:

| Option | Default | Description |
|---|---|---|
| `--data-dir` | `DATA_DIR` environment variable | The extracted dataset folder |
| `--simulation-dir` | `../simulation-data` | The replayed welds. The script holds out their sessions. |
| `--output-dir` | `../time-series-analytics-config/models` | The folder for the model files |
| `--steel` | `FE410` | The steel type to train on |
| `--trees` | `200` | The number of trees in each checkpoint classifier |
| `--max-false-alarm` | `0.05` | The share of good welds that can raise an alert |

## Read the Evaluation Report

The report has two parts:

- **Cross-validation** uses the training sessions. Each fold tests on sessions that the fold did not train on.
- **Held-out sessions** uses the sessions of the replayed welds. The final models did not train on them.
  This part has one session for each class. Thus, the scores for each class change a lot between sessions.

The per-reading baseline is the same classifier trained on only the latest reading.
It shows the value of the summary over the readings since ignition.

## Replay Sensor Files Through the Model

```bash
python inference_sample.py
```

The script reads the CSV files in `../simulation-data` in sorted order as one stream.
The MQTT publisher sends the files in the same order.
The script prints the gas risk, the prediction at each checkpoint, and the alert for each weld.

To replay other files, give a folder:

```bash
python inference_sample.py /path/to/csv_folder
```

Each CSV file must have these columns: `Pressure`, `CO2 Weld Flow`, `Feed`,
`Primary Weld Current`, `Wire Consumed`, and `Secondary Weld Voltage`.
The rows must be 0.1 seconds apart.

## Deploy the Model

`make up_mqtt_ingestion app=weld-defect-prediction` packs the `udfs`, `tick_scripts`, and
`models` folders and uploads them to the Time Series Analytics Microservice.

**Caution:** Do not leave `__pycache__` folders in `udfs`. The microservice rejects a package
that contains compiled Python files. The scripts in this folder do not write compiled files.
