FROM python:3.12-slim AS deps
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data /config && chown 65532:65532 /data /config
FROM deps
COPY package.json service.py channel.py admin.py SKILL.md ./
USER 65532:65532
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=4s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/live',timeout=2)"
ENTRYPOINT ["python"]
CMD ["service.py"]
