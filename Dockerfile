FROM python:3.11-slim
WORKDIR /app
COPY server.py table.py holdem.py ./
COPY static ./static
ENV HOST=0.0.0.0 PORT=8766 DATA_DIR=/data BASE_PATH=/poker
EXPOSE 8766
CMD ["python", "server.py"]
