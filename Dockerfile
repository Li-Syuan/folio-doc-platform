FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt requirements-linux.lock ./
RUN pip install --no-cache-dir -r requirements.txt -c requirements-linux.lock
COPY . .
RUN useradd --uid 10001 --create-home folio && mkdir -p /app/data/files/form_attachments/originals /app/data/files/form_attachments/previews /app/data/files/form_attachments/queue /app/staticfiles /app/backups && chown -R folio:folio /app
RUN mkdir -p /jobs /run/agent-keys && chown 10001:10001 /jobs /run/agent-keys && chmod 700 /run/agent-keys
USER folio
EXPOSE 8000
CMD ["sh","scripts/entrypoint.sh"]
