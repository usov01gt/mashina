# ainet llm-proxy: минимальный образ, только stdlib (нет pip-зависимостей).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10002 ainetproxy \
    && useradd --uid 10002 --gid ainetproxy --no-create-home --shell /usr/sbin/nologin ainetproxy

WORKDIR /app
COPY app.py /app/app.py
RUN chmod 0444 /app/app.py

USER 10002:10002
EXPOSE 8080

ENTRYPOINT ["python", "/app/app.py"]
