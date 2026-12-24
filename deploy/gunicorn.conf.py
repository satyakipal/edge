# gunicorn -c deploy/gunicorn.conf.py wsgi:app
import os

bind = os.environ.get("EDGE_BIND", "0.0.0.0:6002")
workers = int(os.environ.get("EDGE_WORKERS", 2))
# Threads, because a request that reads a host waits for that host.
worker_class = "gthread"
threads = int(os.environ.get("EDGE_THREADS", 8))
timeout = 60
accesslog = "-"
errorlog = "-"
