# Generated web-GUI container template (Streamlit only). Values are substituted from
# pyproject.toml by the local packaging tool; never hand-edit the generated context.
FROM python:{{python_version}}-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

RUN useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY LICENSE NOTICE /app/
COPY requirements.txt /app/requirements.txt
COPY src /app/src
RUN python -m pip install --no-cache-dir --only-binary :all: --require-hashes -r requirements.txt && \
    chown -R appuser:appuser /app

USER appuser
EXPOSE {{port}}
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:{{port}}/_stcore/health', timeout=3)"

ENTRYPOINT ["streamlit", "run", "{{web_entry}}", "--server.port={{port}}", "--server.address=0.0.0.0"]
