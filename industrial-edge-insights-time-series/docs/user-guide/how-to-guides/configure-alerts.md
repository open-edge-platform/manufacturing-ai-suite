# Configure Alerts

This section provides instructions for setting up alerts in **Time Series Analytics Microservice**.

## Docker Compose Deployment

### Docker - Publish MQTT Alerts

#### Configure MQTT Alerts

InfluxDB 3 runs the anomaly-detection plugin as a Processing Engine trigger. The plugin publishes detected alerts to the configured MQTT broker. Refer to the `alerts.mqtt` section of the sample app's `config.json` for the broker settings:

[wind-turbine-anomaly-detection/time-series-analytics-config/config.json](
https://github.com/open-edge-platform/manufacturing-ai-suite/blob/main/industrial-edge-insights-time-series/apps/wind-turbine-anomaly-detection/time-series-analytics-config/config.json)

For this sample, alerts use the `alerts/wind_turbine` topic and QoS `1`. Set `mqtt_topic` in `alerts.mqtt` to publish to a different topic.

### Docker - Subscribe to MQTT Alerts

Follow the steps to subscribe to the published MQTT alerts.

- To subscribe to all MQTT topics, execute the following command:

```sh
docker exec -ti ia-mqtt-broker mosquitto_sub -h localhost -v -t '#' -p 1883
```

- To subscribe to a specific MQTT topic, such as the sample's `alerts/wind_turbine` topic, run:

  ```bash
  docker exec -ti ia-mqtt-broker mosquitto_sub -h localhost -v -t alerts/wind_turbine -p 1883
  ```

### Docker - Publish OPC-UA Alerts

InfluxDB 3 runs the anomaly-detection plugin as a Processing Engine trigger. The plugin sends detected alerts to the Time Series Analytics Microservice, which writes each alert to the configured OPC-UA variable.

#### Configure OPC-UA alerts

Ensure that the Docker Compose deployment with OPC-UA ingestion has been started by following the [getting started guide](../get-started.md#deploy-with-docker-compose).

Apply the OPC-UA alert configuration from the sample's config directory:

```bash
cd industrial-edge-insights-time-series/apps/wind-turbine-anomaly-detection/time-series-analytics-config
curl -k -X POST \
    'https://127.0.0.1:3000/ts-api/config' \
    -H 'accept: application/json' \
    -H 'Content-Type: application/json' \
    --data-binary @config-opcua.json
```

This replaces the MQTT alert configuration with the `opcua` settings in [`config-opcua.json`](../../../apps/wind-turbine-anomaly-detection/time-series-analytics-config/config-opcua.json). For the sample server, these settings target `opc.tcp://ia-opcua-server:4840/freeopcua/server/`, namespace `1`, node ID `2004`. Change the URL and node values if using a different OPC-UA server. The URL above assumes the default host and Grafana port; adjust them for your deployment.

### Docker - Subscribe to OPC UA Alerts using Sample OPCUA Subscriber

1. Install `asyncua` to run the sample OPC UA subscriber. `asyncio` is included with Python:

   ```bash
   python3 -m venv venv
   source venv/bin/activate
    pip install asyncua
   ```

2. Save the following code as `opcua_subscriber.py`. Replace `<IP-Address of OPCUA Server>`
    with the address of the OPC-UA server. The subscriber reads alerts from node `ns=1;i=2004`.

   ```python
   import asyncio
   from asyncua import Client, Node
   class SubscriptionHandler:
       def datachange_notification(self, node: Node, val, data):
           print(val)
   async def main():
       client = Client(url="opc.tcp://<IP-Address of OPCUA Server>:30003/freeopcua/server/")
       async with client:
           handler = SubscriptionHandler()
           subscription = await client.create_subscription(50, handler)
           myvarnode = client.get_node("ns=1;i=2004")
           await subscription.subscribe_data_change(myvarnode)
           await asyncio.sleep(100)
           await subscription.delete()
           await asyncio.sleep(1)
   if __name__ == "__main__":
       asyncio.run(main())
   ```

   Run the script from your shell with the virtual environment activated. Do not paste the code
   into the interactive Python prompt (`>>>`):

   ```bash
   python3 opcua_subscriber.py
   ```
