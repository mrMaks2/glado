FROM python:3.12-slim
WORKDIR /app
COPY wb_simulator /app/wb_simulator
ENV PYTHONUNBUFFERED=1
EXPOSE 8099
CMD ["python", "-m", "wb_simulator.server", "--host", "0.0.0.0", "--state", "/state/simulator.sqlite3"]
