# Architecture

## Overview

Lighthouse is a security monitoring platform built with FastAPI and PostgreSQL.

Users can register, log in and ingest security events. Events are stored in PostgreSQL and support filtering by severity, source and time range. Also provides real-time event streaming using Redis Pub/Sub and WebSockets.

Incoming events are processed asynchronously by Celery workers, where detection rules identify suspicious activity patterns such as brute force attacks, suspicious authentication behaviour and API abuse. When a rule is triggered, an alert is generated and stored in PostgreSQL. Celery Beat handles scheduled background tasks, while Flower monitors worker activity.

For efficient log search and analytics, processed events are indexed into Elasticsearch and visualized through Kibana dashboards.

The observability layer exposes FastAPI request/runtime metrics and event-pipeline metrics to Prometheus. Pipeline counters and processing histograms are recorded in the API and Celery worker processes; the worker exports its aggregate metrics on an internal-only endpoint. Grafana provisions its Prometheus datasource and Lighthouse event-pipeline dashboard from repository configuration.

## Tech Stack

- FastAPI
- PostgreSQL
- SQLAlchemy
- Alembic
- Redis
- Celery
- Celery Beat
- Flower
- WebSockets
- Elasticsearch
- Kibana
- Prometheus
- Grafana
- JWT Authentication
- Docker Compose

## Current Flow

A user registers and logs in to receive a JWT token. Authenticated users can create events through the ingestion endpoint. Events are stored in PostgreSQL and linked to the user who created them. Users can retrieve only their own events and apply filtering and pagination when querying event data.

The platform supports real-time event streaming. When a new event is ingested, it is first stored in PostgreSQL and then published to a Redis Pub/Sub channel. Connected WebSocket clients subscribe to this channel and receive newly created events immediately without requiring page refreshes.

After an event is stored, a Celery task is queued. The API immediately returns a response while a Celery worker processes the event in the background.

The Celery worker retrieves the event from PostgreSQL and executes the detection engine. Detection rules analyze the event and determine whether suspicious behaviour is present. If a rule is triggered, an alert record is created and stored in PostgreSQL. After processing is complete, the event is indexed into Elasticsearch. PostgreSQL remains the primary database while Elasticsearch stores a searchable copy of events. A dedicated search endpoint queries Elasticsearch for full-text search and filtering, and Kibana visualizes indexed event data through dashboards showing event trends, severity distribution, and event sources. Alert information can then be retrieved through alert management APIs and alert statistics endpoints.

Alert notifications are published through Redis so that monitoring systems and future dashboard components can receive alerts in real time.

Celery Beat runs scheduled background tasks independently of the API. A periodic task generates alert summaries at fixed intervals for monitoring and reporting.

FastAPI exposes HTTP and pipeline metrics through `/metrics`; Celery worker pipeline metrics are exported on its internal `/metrics` endpoint. The metrics include accepted and processed event counts, processing latency, outbox states and dispatch results, retry/recovery activity, dead letters, task failures, and Redis/Elasticsearch failures. Labels are bounded and omit user and event identifiers. Grafana provisions the dashboard and Prometheus datasource automatically. Database-backed outbox state is collected at scrape time, so that gauge is unavailable while PostgreSQL is unreachable.

## Database Design

The application currently contains two main tables:

### Users

Stores account information and hashed passwords.

### Events

Stores event source, severity, message, timestamp, and the user who created the event.

Each user can own multiple events.

### Alerts

Stores generated security alerts including alert type, severity, source identifier, description, creation time, and resolution status.

Alerts are generated automatically by the threat detection engine when suspicious activity patterns are detected.

## Real-Time Event Streaming

Redis is used as a lightweight message broker for real-time communication. Whenever an event is created, the API publishes the event to a Redis Pub/Sub channel.

The WebSocket endpoint subscribes to this channel and forwards incoming events to connected clients, so that dashboards and monitoring interfaces to receive new events instantly instead of relying on polling.

A separate Redis channel is also used for alert notifications. When a Celery worker generates an alert after executing detection rules, the alert information is published to the alerts channel. This allows to receive newly generated alerts in real time.

Redis is also used as the Celery message broker. API places background tasks onto Redis queues and Celery workers work on those tasks asynchronously.

A health endpoint is added to verify Redis connectivity and ensure messaging layer is working.

## Search and Visualization

Elasticsearch is used as a search engine for event data. Instead of performing full-text searches directly on PostgreSQL, processed events are indexed into Elasticsearch by Celery workers after detection rules have finished executing.

The application exposes a dedicated search endpoint that queries Elasticsearch and supports searching event messages along with filtering by severity.

Kibana is connected to Elasticsearch to visualize indexed event data through dashboards showing event volume over time, severity distribution and event sources.

## Application Monitoring

Prometheus monitors application and pipeline health rather than security-event contents. FastAPI exposes HTTP and pipeline metrics on `/metrics`; the Celery worker exports aggregate pipeline counters and histograms on its internal `/metrics` endpoint. Grafana provisions the Prometheus datasource and pipeline dashboard on startup. Pipeline labels contain only bounded categories and never contain user IDs, event IDs, or payload data.

The monitoring stack is kept separate from the security monitoring pipeline. Elasticsearch and Kibana are responsible for searching and visualizing security events, while Prometheus and Grafana focus on monitoring the application's operational behaviour.

## Security

Passwords are hashed using bcrypt before storage.
JWT authentication is used for protected endpoints.
Rate limiting is enabled on login and event ingestion endpoints to reduce abuse.
Threat detection rules add an additional layer of security monitoring by automatically identifies suspicious behaviour patterns and generates alerts for investigation.

## Design Decisions

* I chose PostgreSQL because it is widely used in production systems and works well with SQLAlchemy.

* I used SQLAlchemy ORM instead of raw SQL to keep database operations easier to maintain and less error possibility.

* JWT authentication because it allows stateless authentication and works well for APIs.

* Events are linked to users through foreign key so that users can only access their own data.

* Basic rate limiting was added to login and event ingestion endpoints so that it prevents single user from flooding API with requests. 

* Filtering and pagination were added early because log data can grow quickly and returning all records at once is a lot of overhead.

* WebSockets used instead of polling because they let clients to receive updates immediately while reducing unnecessary HTTP requests.

* A dedicated Alerts table to separate security findings from raw event data and make alert management simpler.

* Threat detection logic since independent rule functions so that new detection rules can be added without modifying event ingestion logic.

* Redis Pub/Sub decouples event ingestion and alert distribution from client communication, providing a flexible foundation for real-time updates and future integrations.

* Redis is used both for Pub/Sub messaging and as the Celery message broker to reduce infrastructure complexity.

* Celery processes threat detection asynchronously so that API requests remain responsive while making the architecture more scalable and similar to real-world systems.

* PostgreSQL remains the source of truth while Elasticsearch stores a searchable copy of events optimized for full-text search. This separates transactional storage from search functionality.

* Events are indexed into Elasticsearch by Celery workers after detection processing so that API response times remain fast and search indexing happens asynchronously.

* Kibana was chosen because it integrates directly with Elasticsearch and provides dashboards for exploring indexed security events without building a custom visualization interface.

* Application monitoring was intentionally separated from security monitoring. Elasticsearch and Kibana are responsible for indexing and analyzing security events, while Prometheus and Grafana monitor the health and performance of the Lighthouse application itself.