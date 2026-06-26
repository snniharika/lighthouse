# Architecture

## Overview

Lighthouse is a security monitoring platform built with FastAPI and PostgreSQL.
So far the work done is:
Users can register, log in, and ingest security events. Events are stored in PostgreSQL and can be queried using filters such as severity, source, and time range.
The platform supports real time event streaming. Newly ingested events are published through Redis Pub/Sub and pushed to connected clients through WebSockets without page refreshes.

A threat detection engine is included. Incoming events are processed asynchronously using Celery workers. Detection rules identify suspicious activity patterns like brute force attacks, suspicious authentication behaviour, and API abuse. When rule is triggered, alert is generated, stored in PostgreSQL, and it will be available using alert management APIs.

The platform also includes Celery Beat for scheduled background tasks and Flower for monitoring Celery workers and task execution.
For efficient log search and analytics, Elasticsearch is integrated into event processing pipeline. After an event is processed by a Celery worker, it is indexed into Elasticsearch. Kibana is connected to Elasticsearch to provide dashboards and visualizations for exploring security events.

## Tech Stack

* FastAPI
* PostgreSQL
* SQLAlchemy
* Alembic
* Redis
* WebSockets
* Celery
* Celery Beat
* Flower
* JWT Authentication
* Docker Compose
* Elasticsearch
* Kibana

## Current Flow

A user registers and logs in to receive a JWT token. Authenticated users can create events through the ingestion endpoint. Events are stored in PostgreSQL and linked to the user who created them. Users can view only their own events.
Users can retrieve only their own events and can apply filtering and pagination when querying
event data.
The platform also supports real time event streaming. When a new event is ingested, it is first stored in PostgreSQL and then published to a Redis Pub/Sub channel. Connected WebSocket clients subscribe to this channel and receive newly created events immediately without requiring page refreshes.

After an event is stored, a Celery task is queued. API immediately returns a response while a Celery worker processes the event in the background.

The Celery worker retrieves the event from PostgreSQL and executes the detection engine. Detection rules analyze the event and determine whether suspicious behaviour is present. If a rule is triggered, an alert record is created and stored in PostgreSQL. After the event has been processed, it is also indexed into Elasticsearch so that it can be searched efficiently without querying the relational database. Alert information can then be retrieved through alert management APIs and alert statistics endpoints.

Alert notifications are published through Redis so monitoring systems and future dashboard components can receive alerts in real time.

Celery Beat runs scheduled background tasks independent of API. Periodic task generates alert summaries at fixed intervals for monitoring and reporting.
Elasticsearch stores a searchable copy of event data while PostgreSQL remains the primary database. A dedicated search endpoint uses Elasticsearch for full-text event search and filtering. Kibana connects to Elasticsearch and provides dashboards for visualizing event trends, severity distribution and event sources.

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

Kibana is connected to Elasticsearch to visualize indexed event data. Dashboards can be created to monitor event volume over time, severity distribution and event sources, making it easier to analyze security events.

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

* Event severity is implemented using enums instead of plain strings to ensure only valid severity level keywords are accepted.

* Basic rate limiting was added to login and event ingestion endpoints so that it prevents single user from flooding API with requests. 

* Filtering and pagination were added early because log data can grow quickly and returning all records at once is a lot of overhead.

* Redis Pub/Sub was chosen to decouple event ingestion from event delivery. Therefore we can have flexible architecture and foundation for future alerting and threat detection features.

* WebSockets used instead of polling because they let clients to receive updates immediately while reducing unnecessary HTTP requests.

* A dedicated Alerts table to separate security findings from raw event data and make alert management simpler.

* Threat detection logic since independent rule functions so that new detection rules can be added without modifying event ingestion logic.

* Alert severity and alert type are implemented using enums to ensure consistency across the application.

* Alert statistics endpoints for quick operational visibility into overall security of the system.

* Redis Pub/Sub is reused for alert distribution so that future dashboard or monitoring systems can receive alert notifications in real time.

* Celery so that threat detection processing runs in background workers instead of inside API requests.

* Redis is used both for Pub/Sub messaging and as the Celery message broker to reduce infrastructure complexity.

* Celery Beat was added for scheduled background processing such as alert summary generation.

* Flower was added to monitor worker activity and task execution.

* Separating event ingestion and detection processing makes the architecture more scalable and similiar to real world systems.

* Elasticsearch was added as a dedicated search engine instead of using PostgreSQL for full-text log searching because it is optimized for indexing and searching large volumes of event data.

* PostgreSQL remains the source of truth while Elasticsearch stores a searchable copy of events. This separates transactional storage from search functionality.

* Events are indexed into Elasticsearch by Celery workers after detection processing so that API response times remain fast and search indexing happens asynchronously.

* Kibana was chosen because it integrates directly with Elasticsearch and provides dashboards for exploring indexed security events without building a custom visualization interface.

## Future Work

Future phases will focus on observability and monitoring improvements by integrating Prometheus and Grafana for application metrics, monitoring and performance visualization.