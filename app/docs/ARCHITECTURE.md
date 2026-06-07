# Architecture

## Overview

Sentinel(Temporary name) is a security monitoring platform built with FastAPI and PostgreSQL.
So far the work done is:
Users can register, log in, and ingest security events. Events are stored in PostgreSQL and can be queried using filters such as severity, source, and time range.

## Tech Stack

* FastAPI
* PostgreSQL
* SQLAlchemy
* Alembic
* JWT Authentication
* Docker Compose

## Current Flow

A user registers and logs in to receive a JWT token. Authenticated users can create events through the ingestion endpoint. Events are stored in PostgreSQL and linked to the user who created them. Users can view only their own events.

## Database Design

The application currently contains two main tables:

### Users

Stores account information and hashed passwords.

### Events

Stores event source, severity, message, timestamp, and the user who created the event.

Each user can own multiple events.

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


## Future Work

Phase 2 will introduce Redis and WebSockets for real-time event streaming.

Later phases will add threat detection, background workers with Celery, Elasticsearch-based search, and monitoring with Prometheus and Grafana.
