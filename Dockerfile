FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY realty ./realty
RUN pip install --no-cache-dir .
