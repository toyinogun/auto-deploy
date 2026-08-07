# Stage C replaces this with a Buildpack. It exists now only to prove routing.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY main.py .
USER 10001:10001
CMD ["python3", "main.py"]
