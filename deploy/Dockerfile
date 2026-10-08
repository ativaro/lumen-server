FROM golang:1.26.5-bookworm@sha256:1ecb7edf62a0408027bd5729dfd6b1b8766e578e8df93995b225dfd0944eb651 AS photos-build
WORKDIR /build
COPY media-tools/go.mod media-tools/go.sum ./
RUN go mod download && go mod verify
COPY media-tools/main.go media-tools/main_test.go ./
RUN go test ./... && CGO_ENABLED=0 go build -trimpath -ldflags=-s -o /lumen-media .

FROM python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 AS speech-build
RUN apt-get update && apt-get install -y --no-install-recommends cmake g++ make && rm -rf /var/lib/apt/lists/*
COPY deploy/fetch_speech.py server/speech_model.py /tmp/
RUN python /tmp/fetch_speech.py && cmake -S /build/whisper.cpp-1.9.4 -B /build/out -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_CURL=OFF -DGGML_NATIVE=OFF -DGGML_VULKAN=OFF -DGGML_OPENMP=OFF && cmake --build /build/out --target whisper-cli -j 4

FROM speech-build AS voice-build
COPY deploy/fetch_voice.py server/voice_model.py /tmp/
RUN python /tmp/fetch_voice.py && cmake -S /build/llama.cpp-b11433 -B /build/voice -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_OPENSSL=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF && cmake --build /build/voice --target llama-tts -j 4

FROM python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LUMEN_DATA=/data LUMEN_OPENCODE_BIN=/usr/local/bin/opencode
WORKDIR /app
COPY requirements.lock requirements-hashed.txt ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements-hashed.txt
COPY deploy/fetch_engine.py /tmp/fetch_engine.py
RUN python /tmp/fetch_engine.py && rm /tmp/fetch_engine.py
RUN useradd --uid 10001 --create-home lumen && mkdir /data /service-keys && chown lumen:lumen /data /service-keys && chmod 700 /service-keys
COPY --from=photos-build /lumen-media /usr/local/bin/lumen-media
COPY --from=speech-build /build/out/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=speech-build /build/whisper.cpp-1.9.4/LICENSE /app/licenses/whisper.cpp/LICENSE
COPY --from=voice-build /build/voice/bin/llama-tts /usr/local/bin/llama-tts
COPY --chown=lumen:lumen server ./server
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn","server.app:app","--host","0.0.0.0","--port","8000","--no-access-log"]
