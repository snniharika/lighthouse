# Kibana Dashboard Setup

Lighthouse uses Kibana to explore and visualize security events indexed in Elasticsearch.

The repository includes an export of the Kibana saved objects required to recreate the Lighthouse security events dashboard.

## Prerequisites

- Lighthouse Docker Compose services are running.
- Elasticsearch is available.
- Kibana is available at `http://localhost:5601`.
- Lighthouse has generated and indexed events in Elasticsearch.

## Importing the Dashboard

1. Start the Lighthouse services:

   ```bash
   docker compose up -d
   ```

2. Open Kibana at:

   ```text
   http://localhost:5601
   ```

3. Navigate to **Stack Management → Saved Objects**.

4. Select **Import**.

5. Choose the following export file from the repository:

   ```text
   kibana/exports/lighthouse-security-events.ndjson
   ```

6. Complete the import. If Kibana reports that objects with the same IDs already exist, use the overwrite option only if you intend to replace those existing saved objects.

7. Open the Dashboards section and select **Lighthouse Security Events**.

## Included Saved Objects

The export contains the following Kibana objects:

- Lighthouse Elasticsearch data view
- Event Volume Over Time
- Events by Severity
- Events by Event Type
- Top Source IP Addresses
- Lighthouse Security Events dashboard

## Notes

- The saved-object export contains Kibana configuration, not the underlying event data.
- Elasticsearch must contain Lighthouse event documents for the visualizations to display meaningful results.
- The data view must point to the Lighthouse event index or index pattern used by the application.
- If the imported visualizations show no data, verify that the data view references the correct index and that events have been indexed in Elasticsearch.
- The export can be imported again to recreate the dashboard in another Kibana instance running a compatible version.