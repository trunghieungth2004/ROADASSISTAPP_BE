FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /tmp/libedgetpu.deb https://github.com/feranick/libedgetpu/releases/download/16.0TF2.17.1-1/libedgetpu1-std_16.0tf2.17.1-1.bookworm_arm64.deb \
    && dpkg -i /tmp/libedgetpu.deb \
    && rm -f /tmp/libedgetpu.deb

RUN pip install --no-cache-dir "numpy<2" https://github.com/feranick/TFlite-builds/releases/download/v2.17.1/tflite_runtime-2.17.1-cp312-cp312-linux_aarch64.whl

WORKDIR /app

COPY app.py features.py coral_monitor.py music_gate.py mel_filters.npy /app/

EXPOSE 8092

CMD ["python", "/app/app.py"]
