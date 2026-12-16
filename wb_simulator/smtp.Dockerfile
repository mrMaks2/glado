FROM python:3.11-slim-bookworm
WORKDIR /app
COPY wb_simulator/smtp_capture.py /app/smtp_capture.py
CMD ["python", "/app/smtp_capture.py"]
