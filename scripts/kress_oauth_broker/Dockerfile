FROM python:3.14-slim
WORKDIR /app
RUN pip install --no-cache-dir aiohttp==3.14.5
COPY server.py .
USER 65534:65534
EXPOSE 8080
CMD ["python", "server.py"]
