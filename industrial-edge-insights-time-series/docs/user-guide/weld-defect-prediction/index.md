# Weld Defect Prediction

<!--hide_directive
<div class="component_card_widget">
  <a class="icon_github" href="https://github.com/open-edge-platform/manufacturing-ai-suite/tree/main/industrial-edge-insights-time-series/apps/weld-defect-prediction">
     GitHub
  </a>
  </div>
hide_directive-->

This sample app predicts the defect class of a weld while the weld is in progress.
It reads the weld sensor stream and raises one alert for each weld that is at risk.
The alert comes at ignition or in the first seconds of a weld that lasts about 25 seconds.

In this article, you can learn how the sample app works and how to deploy it.
For the common deployment steps, see the [Get Started Guide](../get-started.md).

## How It Works

Each defect class in the training data comes from a process condition.
Examples are a high weld current, a low weld voltage, or no shielding gas.
The condition shows in the sensor readings from the start of the weld.
The model recognizes the condition and reports the defect class that the condition produces.
The model does not measure the defect itself.

The sample app makes a prediction at these points in each weld:

| Point in the weld | Model | Output |
|---|---|---|
| Ignition, 0.3 seconds after the arc starts | Gas check on the 2 seconds of idle readings before the arc | `gas_risk`, the risk of porosity |
| 1, 2, 3, and 5 seconds of arc-on time | One classifier for each checkpoint | `predicted_defect`, `confidence`, and `defect_risk` |

`defect_risk` is 1 minus the probability of a good weld.
The sample app raises an alert when `gas_risk` is 0.5 or more.
It also raises an alert when `defect_risk` reaches the risk threshold of the model.
Each weld raises a maximum of one alert.

All models use the Random Forest Classifier algorithm from the scikit-learn library, accelerated with
[Intel® Extension for Scikit-learn\*](https://www.intel.com/content/www/us/en/developer/tools/oneapi/scikit-learn.html).

### Data flow explanation

The sample app uses the generic Time Series AI stack.
The stack has Telegraf, InfluxDB, the Time Series Analytics Microservice, and Grafana.

#### **Data Sources**

The MQTT publisher replays 12 recorded welds from the `simulation-data` folder.
It publishes 10 readings for each second to the MQTT topic `weld-simulation-data`.
Each reading has these values: `Pressure`, `CO2 Weld Flow`, `Feed`, `Primary Weld Current`,
`Wire Consumed`, and `Secondary Weld Voltage`.
The publisher adds the field `filename`, which is the defect class of the replayed weld.
The model does not use `filename`. Use it to compare the prediction with the recorded class.

The welds come from the
[Intel Robotic Welding Multimodal Dataset](https://huggingface.co/datasets/IntelLabs/Intel_Robotic_Welding_Multimodal_Dataset).
The license of the dataset permits use for research only.
The 12 welds cover 11 of the 12 classes. No replayed weld has the class `Porosity`.

#### **Data Ingestion**

**Telegraf** reads the MQTT topic through its MQTT input plugin.
It sends each reading to **InfluxDB** and to the **Time Series Analytics Microservice**.
The measurement name is `weld-sensor-data`.

#### **Data Storage**

**InfluxDB** stores the readings from **Telegraf** and the results from the
**Time Series Analytics Microservice**.

#### **Data Processing**

**Time Series Analytics Microservice** uses the User Defined Function (UDF) deployment package
of the sample app. The package is available in
[this folder](https://github.com/open-edge-platform/manufacturing-ai-suite/tree/main/industrial-edge-insights-time-series/apps/weld-defect-prediction/time-series-analytics-config).

##### **`config.json`**

| Key | Description | Value |
|---|---|---|
| `udfs.name` | The name of the UDF script. | `"weld_defect_predictor"` |
| `udfs.models` | The name of the model file. | `"weld_defect_predictor.pkl"` |
| `udfs.device` | The hardware for the UDF model inference, `CPU` or `GPU`. | `"CPU"` |
| `alerts.mqtt` | The MQTT broker that receives the alerts. | `ia-mqtt-broker`, port `1883` |

##### **`udfs/`**

- `weld_defect_predictor.py` is the UDF. It reads each point and writes the prediction fields.
- `weld_tracker.py` finds the welds in the stream, calculates the features, and decides when to alert.
  The training script uses the same file. Thus, the UDF and the training script process the data in the same way.

The UDF keeps a separate state for each value of the `source` tag.
An arc starts after 3 consecutive readings with a current of 50 A or more.
A weld ends after 2 seconds with a current below 50 A.

##### **`tick_scripts/`**

The TICKScript `weld_defect_predictor.tick` sends each point of `weld-sensor-data` to the UDF.
It stores the results in the measurement `weld-defect-prediction-data`.
It publishes each alert to the MQTT topic `alerts/weld_defect_prediction`.

##### **`models/`**

- `weld_defect_predictor.pkl` contains the gas check, the four checkpoint classifiers, and the risk threshold.
- `weld_defect_predictor.txt` is the evaluation report.
- `weld_defect_predictor.json` contains the versions, the features, and the scores.

To train the model again, refer to the
[README](https://github.com/open-edge-platform/manufacturing-ai-suite/blob/main/industrial-edge-insights-time-series/apps/weld-defect-prediction/training/README.md).

#### **Data Visualization**

**Grafana** shows the `Weld Defect Prediction Dashboard`.

## Deploy the Sample App

1. Complete the steps in the [Get Started Guide](../get-started.md) up to the configuration of `.env`.
2. Deploy the sample app:

   ```bash
   make up_mqtt_ingestion app=weld-defect-prediction
   ```

3. Open `https://<HOST_IP>:3000` and log in to Grafana.
4. Open the `Weld Defect Prediction Dashboard`.

The sample app supports MQTT ingestion only.
`make up_opcua_ingestion` and the `batch` option are not available for this sample app.

## Output Fields

The UDF adds these fields to each point in `weld-defect-prediction-data`:

| Field | Description |
|---|---|
| `weld_phase` | `idle` or `welding`. |
| `arc_seconds` | The arc-on time in the weld in progress. |
| `gas_risk` | The risk of porosity from the gas check at ignition. |
| `predicted_defect` | The predicted class, `Pending` before the first checkpoint, or `No_Weld`. |
| `confidence` | The probability of the predicted class. |
| `defect_risk` | 1 minus the probability of a good weld. |
| `risk_threshold` | The value of `defect_risk` at which the alert is raised. |
| `prediction_seconds` | The checkpoint of the latest prediction. |
| `anomaly_status` | `1` from the alert until the weld ends. Otherwise `0`. |
| `alert_event` | `1` only on the point that raises the alert. |
| `alert_message` | The text of the alert. Empty on all other points. |
| `processing_time`, `end_end_time` | The processing time of the point, in nanoseconds. |

To see the alerts, subscribe to the alert topic:

```bash
docker exec -ti ia-mqtt-broker mosquitto_sub -h localhost -v -t 'alerts/weld_defect_prediction' -p 1883
```

## Dashboard Panels

| Panel | Content |
|---|---|
| Weld Current and Voltage | The weld current and the weld voltage. |
| Defect Risk | `defect_risk`, `gas_risk`, and the risk threshold. |
| Replayed Weld and Predicted Defect | The recorded class of the replayed weld and the predicted class. |
| Early Alerts | One row for each alert, with the arc-on time of the alert. |

## Model Performance

The evaluation holds out complete welding sessions. The sessions of the 12 replayed welds
are not used for training. The table shows the cross-validation results on the training sessions.

| Measure | 1 s | 2 s | 3 s | 5 s |
|---|---|---|---|---|
| Accuracy for 12 classes | 0.79 | 0.82 | 0.82 | 0.82 |
| Accuracy of a per-reading baseline | 0.73 | 0.76 | 0.76 | 0.73 |
| Defect welds that raised an alert | 0.79 | 0.82 | 0.84 | 0.84 |
| Good welds that raised an alert | 0.04 | 0.04 | 0.04 | 0.05 |

The gas check raised an alert for all porosity welds and for 0.3% of the other welds.
For the full results, see `models/weld_defect_predictor.txt`.

## Limitations

- The model predicts the result from the process conditions. It cannot predict a defect
  with a cause that the sensors do not measure.
- `Burnthrough`, `Excessive_Penetration`, and `Warping` have sensor values almost the same as
  a good weld. The model misses many welds of these classes.
- `Porosity` and `Porosity_w_Excessive_Penetration` have the same sensor values.
  The model cannot tell them apart.
- The false alerts are not spread evenly. In the evaluation, one session had an alert for
  each of its good welds.
- The training data has only FE410 steel. The defects were made on purpose with fixed settings.
  A defect that develops slowly on a production line can be more difficult to predict.
- The labels in the dataset are the intended defect class. An expert did not examine the welds.
