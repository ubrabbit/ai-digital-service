FROM python:3.13-slim AS build
ARG PIP_INDEX_URL
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY digital_oracle/ digital_oracle/
COPY ai_digital_service/ ai_digital_service/
RUN python -m pip install --no-cache-dir --prefix=/install '.[service]'

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /install/ /usr/local/
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=4s --start-period=10s --retries=3 CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8765/healthz', timeout=2).close()"]
ENTRYPOINT ["ai-digital-service", "--host", "0.0.0.0", "--data-dir", "/data"]
