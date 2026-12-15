FROM debian:bookworm-slim

# Install system python and pre-compiled Debian packages for numpy, pillow, etc.
# These Debian packages are built for generic x86_64 CPUs (no AVX requirement).
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-numpy \
    python3-pillow \
    python3-requests \
    python3-aiohttp \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Install pure Python dependencies (which do not require C extension compilation/AVX)
# onnxruntime supplies the OwO letterword captcha model runtime.
# Set INSTALL_VOTE_BROWSER=1 at build time to add Chromium for the vote fallback.
ARG INSTALL_VOTE_BROWSER=0
RUN pip3 install --break-system-packages python-dotenv==1.2.4 discord.py-self==2.1.0 pytz==2026.6 onnxruntime==1.23.2 curl_cffi==0.17.0 playwright==1.66.0 && if [ "$INSTALL_VOTE_BROWSER" = "1" ]; then python3 -m playwright install --with-deps chromium; fi

WORKDIR /app
COPY . .

# Start BOTH bots (NoctOwo + praybot) via the entrypoint.
RUN chmod +x docker-entrypoint.sh

# /api/status answers only after the bot signs in. A container that still
# shows the setup page stays unhealthy on purpose.
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD python3 -c "import urllib.request,json,sys; d=json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/status', timeout=4)); sys.exit(0 if d.get('configured') and d.get('bot_online') else 1)"

CMD ["./docker-entrypoint.sh"]
