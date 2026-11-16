FROM rust:1.99.1-slim-bookworm@sha256:f2c004e3d2d8b547e8cf7ffbc29205385f4e71d23e53e4e383065db5e9f822cd AS drive-tools
WORKDIR /build
COPY LICENSE ./LICENSE
COPY rust ./rust
COPY server/media_models.json server/persona_catalog.json server/tool_contract.json server/native_skills.json \
    server/inbox_templates.json server/code_capabilities.json server/engine_contract.json ./server/
COPY server/skills ./server/skills
COPY server/migrations ./server/migrations
COPY server/plugins/lumen-continuity.mjs ./server/plugins/lumen-continuity.mjs
COPY server/code_ssh_agent.py server/code_transfer.py server/code_git_actions.py server/code_pull_requests.py ./server/
RUN cargo build --release --locked --manifest-path rust/Cargo.toml && \
    cargo build --release --locked --manifest-path rust/shared/document-core/Cargo.toml --bin lumen-document && \
    mkdir /rust-notices && \
    cp -r "$(rustc --print sysroot)/share/doc/rust/licenses" /rust-notices/ && \
    cp "$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html" /rust-notices/

# The installer checks the host before the long image builds; it is the same native program.
FROM drive-tools AS preflight
ENTRYPOINT ["/build/rust/target/release/lumen-backend", "container-install"]

FROM node:24.22.3-bookworm@sha256:9d266751ca3d7fdbe651c878ffd5ad0a42fed49a18c283509267c97f025b7496 AS engine-sdk
WORKDIR /sdk
COPY deploy/engine-sdk/package.json deploy/engine-sdk/package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund && chmod -R a-w /sdk

FROM python:3.14.10-slim-bookworm@sha256:3fe1a0b6c2d6b2ebb572906cdabeca75aeb558c0c17db5ffefbcf8094871c32b AS engine-build
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY deploy/engine /engine-inputs
RUN python /engine-inputs/build-engine.py --work /engine-build --output /engine-output

# encoder: the native installer bundles the hash-pinned search model and ONNX Runtime library.
FROM drive-tools AS memory-build
RUN /build/rust/target/release/lumen-backend memory-install /opt/lumen-memory

FROM golang:1.26.11-bookworm@sha256:dc40a13b61304647ed7e5d581d246b86413dfc29d63c6d018310feb93cd98fc0 AS photos-build
WORKDIR /build
COPY media-tools/go.mod media-tools/go.sum ./
RUN go mod download && go mod verify
COPY media-tools/main.go media-tools/main_test.go ./
RUN go test ./... && CGO_ENABLED=0 go build -trimpath -ldflags=-s -o /lumen-media .

FROM python:3.14.10-slim-bookworm@sha256:3fe1a0b6c2d6b2ebb572906cdabeca75aeb558c0c17db5ffefbcf8094871c32b AS speech-build
RUN apt-get update && apt-get install -y --no-install-recommends cmake g++ make && rm -rf /var/lib/apt/lists/*
COPY deploy/fetch_speech.py server/media_models.json /tmp/
RUN python /tmp/fetch_speech.py && cmake -S /build/whisper.cpp-1.9.4 -B /build/out -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_CURL=OFF -DGGML_NATIVE=OFF -DGGML_VULKAN=OFF -DGGML_OPENMP=OFF && cmake --build /build/out --target whisper-cli -j 4

FROM speech-build AS voice-build
COPY deploy/fetch_voice.py server/media_models.json /tmp/
RUN python /tmp/fetch_voice.py && cmake -S /build/llama.cpp-b11433 -B /build/voice -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_OPENSSL=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF && cmake --build /build/voice --target llama-tts -j 4

FROM speech-build AS photo-ai-build
RUN python -m venv /opt/photo-ai
COPY deploy/photo-ai-requirements-hashed.txt /tmp/photo-ai-requirements.txt
COPY deploy/pip-requirements-hashed.txt /tmp/pip-requirements.txt
COPY deploy/photo-ai-build-requirements.txt /tmp/photo-ai-build-requirements.txt
RUN /opt/photo-ai/bin/pip install --no-cache-dir --require-hashes -r /tmp/pip-requirements.txt
RUN /opt/photo-ai/bin/pip install --no-cache-dir --require-hashes -r /tmp/photo-ai-build-requirements.txt
RUN /opt/photo-ai/bin/pip install --no-cache-dir --no-build-isolation --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/photo-ai-requirements.txt
COPY deploy/photo-format-requirements-hashed.txt /tmp/photo-format-requirements.txt
RUN /opt/photo-ai/bin/pip install --no-cache-dir --only-binary=:all: --no-deps --require-hashes -r /tmp/photo-format-requirements.txt
COPY server/__init__.py server/photo_models.py /build/photo/server/
COPY deploy/fetch_photo_models.py /build/photo/deploy/
RUN python /build/photo/deploy/fetch_photo_models.py /opt/photo-models
COPY server/photo_edit_models.py /build/photo/server/
COPY deploy/fetch_photo_edit_models.py /build/photo/deploy/
RUN python /build/photo/deploy/fetch_photo_edit_models.py /opt/photo-edit-models

FROM python:3.14.10-slim-bookworm@sha256:3fe1a0b6c2d6b2ebb572906cdabeca75aeb558c0c17db5ffefbcf8094871c32b
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LUMEN_DATA=/data LUMEN_OPENCODE_BIN=/usr/local/bin/opencode
WORKDIR /app
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ripgrep ffmpeg libjxl-tools imagemagick-6.q16 tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng libgl1 libegl1 libdbus-1-3 libxkbcommon0 fonts-liberation2 fonts-noto-core && mkdir -p /usr/local/share/lumen && dpkg-query -W > /usr/local/share/lumen/os-packages.txt && rm -rf /var/lib/apt/lists/*
COPY requirements.lock requirements-hashed.txt ./
COPY deploy/pip-requirements-hashed.txt /tmp/pip-requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/pip-requirements.txt && rm /tmp/pip-requirements.txt
COPY deploy/compose_qt_runtime.py /tmp/compose_qt_runtime.py
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements-hashed.txt && LUMEN_BUILD_QT_COMPACT=1 python /tmp/compose_qt_runtime.py && rm /tmp/compose_qt_runtime.py
COPY --from=drive-tools /build/rust/target/release/lumen-backend /usr/local/bin/lumen-backend
COPY --from=drive-tools /build/rust/shared/document-core/target/release/lumen-document /usr/local/bin/lumen-document
COPY --from=drive-tools /rust-notices /app/licenses/rust-standard-library
COPY --from=engine-build /engine-output/opencode /usr/local/bin/opencode
COPY --from=engine-sdk /sdk /usr/local/lib/lumen-engine-sdk
COPY --from=engine-build /engine-output/*.txt /engine-output/*.json /engine-output/*.gz /engine-output/*.patch /app/licenses/opencode/build/
RUN useradd --uid 10001 --create-home lumen && mkdir /data /service-keys && chown lumen:lumen /data /service-keys && chmod 700 /service-keys
COPY --from=photo-ai-build /opt/photo-ai /opt/photo-ai
COPY --from=memory-build --chown=10001:10001 /opt/lumen-memory /opt/lumen-memory
COPY --from=photo-ai-build /opt/photo-models /opt/photo-models
COPY --from=photo-ai-build /opt/photo-edit-models /opt/photo-edit-models
COPY --from=photos-build /lumen-media /usr/local/bin/lumen-media
COPY --from=speech-build /build/out/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=speech-build /build/whisper.cpp-1.9.4/LICENSE /app/licenses/whisper.cpp/LICENSE
COPY --from=voice-build /build/voice/bin/llama-tts /usr/local/bin/llama-tts
# Only the sandboxed helper programs the native owner starts; no Python server ships.
COPY --chown=lumen:lumen server/__init__.py server/sandbox.py server/compose_pdf_ocr.py \
    server/photo_decode.py server/photo_formats.py server/photo_exec.py server/photo_video_exec.py \
    server/photo_inference.py server/photo_edit_inference.py server/photo_models.py \
    server/photo_edit_models.py server/photo_categories.py server/compose_pdf_process.py ./server/
COPY --chown=lumen:lumen server/photo_edit_vendor ./server/photo_edit_vendor
COPY --chown=lumen:lumen server/compose_pdf_core ./server/compose_pdf_core
COPY --chown=lumen:lumen server/photo-data ./server/photo-data
COPY --chown=lumen:lumen server/skills ./server/skills
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
COPY deploy/Dockerfile deploy/compose_qt_runtime.py requirements.lock requirements-hashed.txt /app/licenses/qt/build/
ADD --checksum=sha256:a951bd163c7b80fc6b8c88d7668fb56abf91c152373e13c10666763238131307 --chmod=0644 https://download.qt.io/official_releases/qt/6.12/6.12.0/submodules/qtbase-everywhere-src-6.12.0.tar.xz /app/licenses/qt/sources/qtbase-everywhere-src-6.12.0.tar.xz
ADD --checksum=sha256:099c1a597cf33c1b000e11cf68a0b82d216fb802bf81726efc720394f10c7751 --chmod=0644 https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/pyside-setup-everywhere-src-6.12.0.tar.xz /app/licenses/qt/sources/pyside-setup-everywhere-src-6.12.0.tar.xz
RUN chmod 755 /app/licenses/qt /app/licenses/qt/sources /app/licenses/qt/build
USER 10001:10001
ENV LUMEN_RUST_LISTEN=0.0.0.0:8090
EXPOSE 8090
STOPSIGNAL SIGTERM
CMD ["/usr/local/bin/lumen-backend","api"]
