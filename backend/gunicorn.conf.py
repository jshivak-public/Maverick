import os

bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"
workers = int(os.getenv("MAVERICK_GUNICORN_WORKERS", "1"))
threads = int(os.getenv("MAVERICK_GUNICORN_THREADS", "4"))
timeout = int(os.getenv("MAVERICK_GUNICORN_TIMEOUT_SECONDS", "1200"))
graceful_timeout = 30
keepalive = 5
max_requests = 500
max_requests_jitter = 50
accesslog = "-"
errorlog = "-"
capture_output = True
preload_app = False
