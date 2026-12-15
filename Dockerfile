# ---- 1. Build the React frontend ----
FROM node:20-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend/ ./
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build

# ---- 2. Backend with Chromium (Playwright image ships all OS deps + browsers) ----
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Asia/Kolkata
WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install -r requirements.txt && playwright install chromium
COPY backend/ .
COPY --from=web /web/dist /app/frontend/dist
ENV FRONTEND_DIST=../frontend/dist
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
