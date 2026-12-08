VeloFetch Backend (velofetch-api)

=================================



Production-ready asynchronous media inspection and extraction API built with

FastAPI, Redis, Cloudflare R2, Firebase Firestore, and Clean Architecture.



Live Deployments & Links

------------------------

- Live Production API: https://velofetch-backend.onrender.com

- Interactive Swagger Docs: https://velofetch-backend.onrender.com/docs

- Health Check Endpoint: https://velofetch-backend.onrender.com/health

- Live Frontend Web App: https://velofetch.app

- Frontend Repository: https://github.com/thezayin/velofetch-frontend

- Backend Repository: https://github.com/thezayin/velofetch-backend



Architecture Overview

---------------------

1. Inspection Layer (POST /api/v1/inspect):

   Validates public URLs against SSRF and private IP ranges, checks DMCA and

   domain compliance blocklists in Redis and Firestore, verifies Cloudflare

   Turnstile tokens, enforces per-IP sliding-window rate limits, and fetches

   metadata via YouTube Data API v3 or yt-dlp.



2. Asynchronous Job Queue & Worker:

   POST /api/v1/download and POST /api/v1/download/batch enqueue jobs into Redis

   (velofetch:queue:downloads). Background workers (WORKER_MAX_CONCURRENT_JOBS=4)

   extract streams via yt-dlp (with a pytubefix fallback), verify media magic

   bytes, bundle batch requests into ZIP archives, and upload files to

   Cloudflare R2 with presigned expiring download URLs. Failed jobs are routed

   to a Redis Dead-Letter Queue (velofetch:dlq:downloads).



3. Real-Time Progress Streaming (GET /api/v1/jobs/{job_id}/events):

   Streams live queued -> downloading -> uploading -> ready/failed updates over

   Server-Sent Events (SSE) backed by Redis Pub/Sub.



API Reference

-------------

Public Endpoints (/api/v1):

- GET  /health                     Service health check and /tmp disk usage

- GET  /api/v1/config              Public runtime config (max file size, platforms, countdown)

- POST /api/v1/inspect             Inspect a media URL or playlist and return formats

- POST /api/v1/download            Enqueue a single media download job

- POST /api/v1/download/batch      Enqueue a multi-URL batch ZIP download job

- GET  /api/v1/jobs/{job_id}/events Real-time SSE progress stream (event: progress)

- GET  /api/v1/status/{job_id}     Poll current job status and download URL

- POST /api/v1/contact             Submit a GDPR-consented contact or DMCA inquiry



Admin Dead-Letter Queue Endpoints (/api/v1/admin/dlq):

Requires X-Admin-Key header matching ADMIN_API_KEY.

- GET    /api/v1/admin/dlq              List failed jobs in the Dead-Letter Queue

- POST   /api/v1/admin/dlq/{job_id}/replay Reset and re-enqueue a single failed job

- POST   /api/v1/admin/dlq/replay-all   Bulk-replay up to limit oldest failed jobs

- DELETE /api/v1/admin/dlq              Purge all entries from the Dead-Letter Queue



Environment Variables

---------------------

- APP_ENV                 (optional, default: development)  development | test | production

- DEBUG                   (optional, default: false)        Enable debug mode

- REDIS_URL               (required, default: redis://localhost:6379/0) Redis connection URL

- ADMIN_API_KEY           (required)                        Secret key for X-Admin-Key admin routes

- CORS_ORIGINS_CSV        (required, default: https://velofetch.app) Allowed frontend origins

- TURNSTILE_SECRET_KEY    (prod)                              Cloudflare Turnstile secret key

- R2_ENDPOINT_URL         (prod)                              Cloudflare R2 S3 endpoint URL

- R2_ACCESS_KEY_ID        (prod)                              Cloudflare R2 access key ID

- R2_SECRET_ACCESS_KEY    (prod)                              Cloudflare R2 secret access key

- R2_BUCKET_NAME          (optional, default: velofetch-temp) R2 bucket name

- YOUTUBE_API_KEY         (optional)                          YouTube Data API v3 key

- PROXY_URLS_CSV          (optional)                          Comma-separated residential proxy URLs

- COOKIES_FILE_PATH       (optional)                          Optional Netscape cookies file path

- FIREBASE_CREDENTIALS_PATH (optional)                        Firebase service account JSON path

- RESEND_API_KEY          (optional)                          Resend API key for contact alerts

- SENTRY_DSN              (optional)                          Sentry DSN for error reporting



Local Development & Testing

---------------------------

git clone https://github.com/thezayin/velofetch-backend.git

cd velofetch-backend

cp .env.example .env

uv sync

.venv/bin/uvicorn velofetch.main:app --reload --port 8000



Run tests:

.venv/bin/pytest



Run full Docker Compose stack (API, Worker, Redis, Prometheus, Grafana):

docker compose up --build
