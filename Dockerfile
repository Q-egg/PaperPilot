FROM python:3.11-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    ANONYMIZED_TELEMETRY=FALSE LANGFUSE_TRACING_ENABLED=false LANGSMITH_TRACING=false \
    MPLCONFIGDIR=/tmp/mpl HOME=/home/paper
WORKDIR /app
ARG APT_MIRROR=https://deb.debian.org
RUN sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources \
 && apt-get -o Acquire::Retries=3 update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libgomp1 fonts-noto-cjk texlive-xetex texlive-latex-extra texlive-fonts-recommended \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 11001 --create-home paper && mkdir /state && chown paper:paper /state
COPY requirements.txt requirements-service.txt /app/
COPY deploy/runtime.txt deploy/constraints.txt /app/deploy/
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --retries 4 --timeout 90 -r deploy/runtime.txt && pip check
FROM base AS service
COPY research_core ./research_core
COPY templates ./templates
COPY server ./server
COPY frontend/service ./frontend/service
COPY LICENSE ./
USER paper
EXPOSE 8000
CMD ["python","-m","uvicorn","server.app:app","--host","0.0.0.0","--port","8000","--no-access-log"]
