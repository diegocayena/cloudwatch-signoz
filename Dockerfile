FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
RUN useradd --system --uid 10001 collector \
    && install -d -o collector -g collector /var/lib/cloudwatch-signoz
USER collector
ENTRYPOINT ["cloudwatch-signoz"]
CMD ["--config", "/config/config.yaml"]

