import os

bind = os.environ.get("GUNICORN_BIND", "10.0.12.242:8082")
if bind != "10.0.12.242:8082":
    raise RuntimeError("Unexpected AWS WAS bind address")

workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
timeout = 60

accesslog = "-"
errorlog = "-"
capture_output = True

forwarded_allow_ips = "10.0.11.15"
