# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183

FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

# Install build tools (only in builder stage; psycopg2 is the only C extension
# compiled from source here, and gcc pulls binutils for stripping .so files)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        gcc \
        libc6-dev \
        libpq-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# Install Python dependencies into a virtualenv. The runtime stage copies
# only the venv, so the image does not carry a second copy of the Python
# interpreter and standard library from the builder's /usr/local.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY backend/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip && \
    pip install --no-compile -r /tmp/requirements.txt

# Strip what the runtime never uses: bytecode caches (the app runs with
# PYTHONDONTWRITEBYTECODE=1), bundled test suites, uncompiled gettext sources
# (.po/.pot; compiled .mo catalogs are kept), C/C++/Cython/typing build
# artifacts, debug symbols on compiled extensions, and pip itself.
RUN find /opt/venv -type d -name "__pycache__" -prune -exec rm -rf {} + && \
    find /opt/venv -type d \( -name "tests" -o -name "test" -o -name "testing" \) -prune -exec rm -rf {} + && \
    find /opt/venv -type f \( -name "*.po" -o -name "*.pot" -o -name "*.c" -o -name "*.cpp" -o -name "*.h" -o -name "*.hpp" -o -name "*.pyx" -o -name "*.pxd" -o -name "*.pyi" \) -delete && \
    (find /opt/venv -type f -name "*.so*" -exec strip --strip-unneeded {} + 2>/dev/null || true) && \
    rm -rf /opt/venv/lib/python*/site-packages/pip \
           /opt/venv/lib/python*/site-packages/pip-*.dist-info \
           /opt/venv/bin/pip*


FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS runtime

# Metadata for final image
LABEL org.opencontainers.image.source="https://github.com/sassanix/Warracker"
LABEL org.opencontainers.image.description="Warracker - Warranty Tracker"

# Create the non-root user before installing packages so upload volumes
# always claim uid/gid 999 before any system package allocates a system GID.
RUN groupadd -r -g 999 warracker && \
    useradd -r -g warracker -u 999 -d /home/warracker -m -s /bin/bash warracker

# Install runtime dependencies only.
# - systemd-standalone-sysusers satisfies cron-daemon-common without pulling
#   full systemd + libsystemd-shared into the container.
# - Health probes use Python's stdlib urllib (/app/healthcheck.py), so curl
#   and libcurl4t64 (+ its TLS/network transitive libraries) are not needed.
# - Exclude docs, man pages, and shell completions from extracted packages,
#   and remove Debian's default nginx site and nginx logrotate config (which
#   would otherwise shadow /etc/logrotate.d/nginx-warracker).
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        -o Dpkg::Options::="--path-exclude=/usr/share/doc/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/man/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/info/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/locale/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/bash-completion/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/zsh/*" \
        -o Dpkg::Options::="--path-exclude=/usr/share/fish/*" \
        nginx \
        logrotate \
        cron \
        systemd-standalone-sysusers \
        ca-certificates \
        libpq5 \
        tesseract-ocr \
        tesseract-ocr-ara \
        tesseract-ocr-ces \
        tesseract-ocr-chi-sim \
        tesseract-ocr-chi-tra \
        tesseract-ocr-dan \
        tesseract-ocr-deu \
        tesseract-ocr-eng \
        tesseract-ocr-fas \
        tesseract-ocr-fra \
        tesseract-ocr-heb \
        tesseract-ocr-hin \
        tesseract-ocr-ita \
        tesseract-ocr-jpn \
        tesseract-ocr-kor \
        tesseract-ocr-nld \
        tesseract-ocr-pol \
        tesseract-ocr-por \
        tesseract-ocr-rus \
        tesseract-ocr-spa \
        tesseract-ocr-tur \
        tesseract-ocr-ukr \
        poppler-utils && \
    rm -f /etc/nginx/sites-enabled/default /etc/logrotate.d/nginx && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/* /var/log/apt/* /var/log/dpkg.log /tmp/* /var/tmp/*

# Copy the Python virtualenv from the builder (supervisord and gunicorn
# run from it; supervisor is the pip package, so the runtime no longer
# needs Debian's supervisor package and its system Python).
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Configure directories with proper permissions.
# Keep /var/log/supervisor, /run/nginx, and /var/log/nginx owned by root so
# the unprivileged gunicorn worker (warracker) cannot tamper with files opened
# by root-executed nginx, supervisord, or logrotate.
RUN mkdir -p /app /var/www/html /var/log/supervisor /run/nginx /run/nginx-init /var/log/nginx && \
    chown -R root:root /app /var/www/html /run/nginx-init /var/log/supervisor /run/nginx && \
    chown -R root:adm /var/log/nginx && \
    chmod 755 /var/log/nginx && \
    chmod 700 /run/nginx-init && \
    chown -R warracker:warracker /home/warracker

# Set working directory
WORKDIR /app

# 1. Configuration and static files first (rarely change)
# Owned by root:root so the unprivileged gunicorn worker (warracker) cannot
# tamper with root-executed scripts, nginx templates, or application code.
COPY --chown=root:root nginx.conf /etc/nginx/conf.d/default.conf.template

# 2. Migration scripts (single copy at /app/migrations so compose mounts match)
COPY --chown=root:root backend/migrations/ ./migrations/

# 3. Localization files (served statically to frontend i18next)
COPY --chown=root:root locales/ /var/www/html/locales/

# 4. Frontend (static files, no build step)
COPY --chown=root:root frontend/ /var/www/html/

# 5. Backend (single copy; migrations are already at /app/migrations)
COPY --chown=root:root --exclude=migrations --exclude=requirements.txt backend/ ./backend/

# 6. Configuration files and scripts from Docker directory
COPY --chown=root:root Docker/supervisord.conf /etc/supervisor/conf.d/supervisord.conf
COPY --chown=root:root Docker/logrotate-nginx /etc/logrotate.d/nginx-warracker
COPY --chown=root:root --chmod=755 Docker/entrypoint.sh /app/entrypoint.sh
COPY --chown=root:root --chmod=755 Docker/nginx-wrapper.sh /app/nginx-wrapper.sh
COPY --chown=root:root --chmod=755 Docker/healthcheck.py /app/healthcheck.py

# Additional environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NGINX_MAX_BODY_SIZE_VALUE=32M \
    OCR_LANGUAGES=eng

# Optimized health check - probes gunicorn directly first (avoiding transient
# nginx "Connection refused" logs during startup and supporting DISABLE_NGINX=true),
# then verifies nginx proxying when nginx is enabled (see issues #190 and #239).
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python /app/healthcheck.py

# Exposed port
EXPOSE 80

# Entry point and command
# ENTRYPOINT runs setup tasks then executes supervisor
# Supervisor needs to run as root to manage services with different users
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["/opt/venv/bin/supervisord", "-c", "/etc/supervisor/conf.d/supervisord.conf"]
