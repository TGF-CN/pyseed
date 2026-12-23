# Generated web-GUI container template (Streamlit only). Values are substituted from
# pyproject.toml by the local packaging tool; never hand-edit the generated context.
FROM python:{{python_version}}-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY pyproject.toml README.md LICENSE NOTICE /app/
COPY .github/misc /app/.github/misc
COPY src /app/src
RUN python -m pip install --upgrade pip && \
    python -m pip install ".[{{web_extra}}]" && \
    chown -R appuser:appuser /app

USER appuser
EXPOSE {{port}}
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:{{port}}/_stcore/health', timeout=3)"

ENTRYPOINT [{{web_command}}]
