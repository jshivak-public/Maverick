# Build the React/Vite frontend.
FROM node:20-bookworm-slim AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY vite.config.js ./
COPY index.html ./
COPY public ./public
COPY src ./src
RUN npm run build

# Run the Flask API and serve the built frontend from the same origin.
FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MAVERICK_BIND_HOST=0.0.0.0
WORKDIR /app
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt \
    && python -m playwright install --with-deps chromium
COPY backend ./backend
COPY --from=frontend /app/dist ./dist
EXPOSE 5000
CMD ["gunicorn", "-c", "backend/gunicorn.conf.py", "--chdir", "backend", "main:app"]
