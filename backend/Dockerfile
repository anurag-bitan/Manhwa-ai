FROM python:3.10-slim-bookworm

# Install all required system dependencies (including OpenGL for OpenCV)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    libfontconfig1 \
    libjpeg62-turbo \
    libpng16-16 \
    libgl1 \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# PaddlePaddle 2.6 ships protobuf code generated for protobuf 3.x, while the
# Google client libraries need protobuf 6. The pure-Python protobuf runtime
# loads both (slower, but only parsing is affected).
ENV PYTHONUNBUFFERED=1 \
    PADDLEOCR_HOME=/opt/paddleocr \
    PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python

# Copy requirements first (caching)
COPY requirements-api.txt requirements-worker.txt ./
RUN pip install --no-cache-dir -r requirements-worker.txt

# Install the pinned OCR runtime from the default Python package index.
RUN pip install --no-cache-dir --default-timeout=300 paddlepaddle==2.6.2
# libpaddle.so carries its own copy of zlib and exports it globally. Python's
# zlib module must be loaded before paddle, or it binds to paddle's copy and
# crashes (SIGSEGV in inflateReset2). This .pth file runs at every interpreter
# start, so every process loads zlib first.
RUN echo "import zlib, binascii" > /usr/local/lib/python3.10/site-packages/00_load_zlib_first.pth
# pyclipper 1.4.0 (newer Cython) decompresses data with zlib on import; pinned
# to 1.3.0.post6, which does not, as a second guard against the zlib clash.
RUN pip install --no-cache-dir --default-timeout=300 paddleocr==2.7.3 pyclipper==1.3.0.post6
RUN python -c "from paddleocr import PaddleOCR; PaddleOCR(lang='en', show_log=False)"

# Copy the rest of the backend code
COPY . .

# Run exactly one queued pipeline execution. Cloud Run injects JOB_ID.
CMD ["python", "-m", "workers.run_job"]
