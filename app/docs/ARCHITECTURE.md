# Architecture

## Overview

Sentinel(Temporary name) is a security monitoring platform built with FastAPI and PostgreSQL.
So far the work done is:
Users can register, log in, and ingest security events. Events are stored in PostgreSQL and can be queried using filters such as severity, source, and time range.
The platform supports real time event streaming. Newly ingested events are published through Redis Pub/Sub and pushed to connected clients through WebSockets without page refreshes.

## Tech Stack

* FastAPI
* PostgreSQL
* SQLAlchemy
* Alembic
* Redis
* WebSockets
* JWT Authentication
* Docker Compose

## Current Flow

A user registers and logs in to receive a JWT token. Authenticated users can create events through the ingestion endpoint. Events are stored in PostgreSQL and linked to the user who created them. Users can view only their own events.
Users can retrieve only their own events and can apply filtering and pagination when querying
event data.
The platform also supports real time event streaming. When a new event is ingested, it is first stored in PostgreSQL and then published to a Redis Pub/Sub channel. Connected WebSocket clients subscribe to this channel and receive newly created events immediately without requiring page refreshes.

## Database Design

The application currently contains two main tables:

### Users

Stores account information and hashed passwords.

### Events

Stores event source, severity, message, timestamp, and the user who created the event.

Each user can own multiple events.

## Real-Time Event Streaming

Redis is used as a lightweight message broker for real-time communication. Whenever an event is created, the API publishes the event to a Redis Pub/Sub channel.

The WebSocket endpoint subscribes to this channel and forwards incoming events to connected clients, so that dashboards and monitoring interfaces to receive new events instantly instead of relying on polling.

A health endpoint is added to verify Redis connectivity and ensure messaging layer is working.

## Security

Passwords are hashed using bcrypt before storage.
JWT authentication is used for protected endpoints.
Rate limiting is enabled on login and event ingestion endpoints to reduce abuse.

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


## Future Work

The next phase will implement threat detection logic to identify suspicious patterns like repeated failed login attempts and other potential malicious activity.

Future phases will also include background task processing with Celery, Elasticsearch based search capabilities and monitoring through Prometheus and Grafana.