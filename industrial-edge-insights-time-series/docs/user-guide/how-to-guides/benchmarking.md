# Benchmarking

This guide explains how to run benchmarking for Docker Compose deployments in Time Series Analytics sample apps.

## Enable Benchmarking

To enable benchmarking:

1. Set `number_of_data_points_per_stream=<NUM_POINTS>` in the `make` command.
2. This enables benchmarking mode for Docker Compose by setting `ENABLE_BENCHMARKING=true`.
3. `number_of_data_points_per_stream` is a per-source limit. Each MQTT publisher stops after sending that many points, and the wind-turbine UDF independently enforces the same per-source cap. With `num_of_streams` sources, the expected total is up to `NUM_POINTS * num_of_streams`; pass `NUM_POINTS` unchanged. Capped publishers remain idle so the container restart policy does not replay the CSV.

## Parameter Reference

- `num_of_streams=<NUMBER_OF_STREAMS>`: Number of parallel ingestion streams.
- `number_of_data_points_per_stream=<NUM_POINTS>`: Maximum number of points sent and processed per source.
- `publisher_rate=<POINTS_PER_SECOND>`: MQTT publisher rate per source (default `10`). Lower it to reduce offered load; `ingestion_interval` configures Telegraf and is separate.

> [!NOTE]
> If `num_of_streams` is not set, the default value is `1`.


## With Stream Processing User Defined Function (UDF)

To run benchmarking with stream processing UDF, use the following command.

For example, for Wind Turbine Anomaly Detection, use:

```bash
make up_mqtt_ingestion app=wind-turbine-anomaly-detection num_of_streams=<NUMBER_OF_STREAMS> number_of_data_points_per_stream=<NUM_POINTS>
```

Example:

```bash
make up_mqtt_ingestion app=wind-turbine-anomaly-detection num_of_streams=4 number_of_data_points_per_stream=500
```


## With Batch Processing User Defined Function (UDF)

To run benchmarking with batch processing UDF, append `batch` to the `make` command.

For example, for Wind Turbine Anomaly Detection, use:

```bash
make up_mqtt_ingestion batch app=wind-turbine-anomaly-detection num_of_streams=<NUMBER_OF_STREAMS> number_of_data_points_per_stream=<NUM_POINTS>
```

Example:

```bash
make up_mqtt_ingestion batch app=wind-turbine-anomaly-detection num_of_streams=4 number_of_data_points_per_stream=500
```

## Notes

- Ensure system resources (CPU, memory) are sufficient to support the desired number of streams.
- For troubleshooting or monitoring, use `make status` to verify container health and logs.
- For batch benchmarking, confirm your app package includes batch UDF artifacts before deployment.

    > [!NOTE]
    > 1. The command `make status` may show errors in containers like ia-grafana when users have not logged in yet,
    > or after a session timeout.
    > 2. Log in to Grafana again and, if functionality is working, ignore `user token not found` errors and other minor Grafana log errors.


  ```sh
  make status
  ```
