# Lighthouse frontend

Standalone React, TypeScript, Vite and Tailwind dashboard for the existing
Lighthouse FastAPI service. No frontend files or dependencies are added to the
backend `app/` package or its Compose services.

## Run locally

Start the existing API stack from the repository root:

```bash
docker compose up -d
docker compose exec api alembic upgrade head
docker compose restart api
```

Then open a second terminal:

```bash
cd frontend
cp -n .env.example .env
npm install
npm run dev
```

Open <http://localhost:5173>. Vite forwards `/api` HTTP and WebSocket traffic
to the API at `http://127.0.0.1:8000`. Set `VITE_API_BASE_URL` to a full API
origin (for example `https://api.example.com`) when the browser should connect
directly to a separately hosted API. Do not put credentials in this variable.

## Observability service URLs

`frontend/.env.example` provides these local defaults:

| Variable | Local default |
|---|---|
| `VITE_GRAFANA_URL` | `http://localhost:3000` |
| `VITE_PROMETHEUS_URL` | `http://localhost:9090` |
| `VITE_KIBANA_URL` | `http://localhost:5601` |

Override them in the uncommitted `frontend/.env` file before starting Vite, or
set the variables in the environment that runs `npm run build`. Vite embeds
these values into the browser bundle at build time; they are public service
URLs, not secret storage. The links open the services directly in a new tab
and do not forward or attach the Lighthouse JWT.

The supplied frontend Dockerfile exposes a build argument for
`VITE_API_BASE_URL`, but not for these observability URLs. To override them in
that Docker build, provide the public values in a local `frontend/.env.production`
file in the build context; do not put credentials or tokens in that file.

Register an account, then submit events from the Events page. Alerts are
created asynchronously by the backend's existing workers and detection rules.
Search results are limited to events that have been indexed by Elasticsearch.
The Alerts page supports combined type, severity, open/resolved, and date-range
filters. Changing filters resets pagination; clearing filters restores the
unfiltered list. New real-time alerts refresh the active filtered page without
changing its selected filters.

## Production build and container

```bash
npm ci
npm run build
npm run preview
```

Or build a static-site container:

```bash
docker build --build-arg VITE_API_BASE_URL=https://api.example.com -t lighthouse-frontend .
docker run --rm --network lighthouse_default -p 8080:80 lighthouse-frontend
```

Vite embeds `VITE_API_BASE_URL` at build time. With the default `/api` value,
the included Nginx config proxies `/api` (including WebSocket upgrades) to the
Compose `api` service, so the container must join the existing Compose network.
For a same-origin deployment outside Compose, configure the web server to proxy
`/api` to FastAPI, including WebSocket upgrades. For a separate frontend/API origin, configure
the backend environment variable `CORS_ALLOWED_ORIGINS` as a comma-separated
allowlist of exact frontend origins (scheme and host, with port when needed),
then restart the API. Avoid wildcards. The browser WebSocket ticket endpoint
uses the same authenticated API origin; it returns a one-use ticket that
expires after 30 seconds and is consumed by Redis. The ticket is not a JWT.
Existing clients can continue to authenticate WebSockets with their
`Authorization: Bearer` header; raw access JWTs are not accepted in query
parameters.

The access JWT is kept in tab-scoped `sessionStorage`; it is cleared on logout
or when the API rejects the session. Theme preference is persisted separately
in `localStorage`.
