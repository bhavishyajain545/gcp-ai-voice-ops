# stage 1: the React UI (Vite + TypeScript + Tailwind) -> /web/static
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json* ./
RUN npm ci --no-audit --no-fund 2>/dev/null || npm install --no-audit --no-fund
COPY web/ .
RUN npx tsc --noEmit && npx vite build --outDir /web/static --emptyOutDir

# stage 2: API + speech pipeline
FROM python:3.12-slim
WORKDIR /app
COPY voice/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY voice/*.py ./
COPY --from=web /web/static static
ENV PYTHONUNBUFFERED=1
USER 1000
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*", "--ws-ping-interval", "20"]
