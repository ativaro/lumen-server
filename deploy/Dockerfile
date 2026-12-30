# OpenCode in this image: `carried` (the default, an image you build yourself) or `fetched`: Lumen then loads it from
# its makers at run time, as the public images do (deploy/container_release.py).
ARG LUMEN_ENGINE=carried
FROM rust:1.100.0-slim-bookworm@sha256:bb875b0f8ce726053e259034848c471840e96bfe591fd52556178ae9a05e6126 AS drive-tools
WORKDIR /build
# photo-ai: dlib 20.0.1 is compiled from its source archive (licenses/photos/dlib-provenance.json).
RUN apt-get update && apt-get install -y --no-install-recommends g++ && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:7cb2a09467de032332c743bc967007f016598c66c9c9ebc54a5b66d3d9e46d54 \
    https://files.pythonhosted.org/packages/25/1e/17570a07f9db19014f5df9cc5de2b4acfb47834e9921e019372b51d7cc03/dlib-20.0.1.tar.gz /tmp/dlib-20.0.1.tar.gz
COPY LICENSE ./LICENSE
COPY rust ./rust
COPY server/media_models.json server/tool_contract.json server/native_skills.json \
    server/inbox_templates.json server/code_capabilities.json server/lumen_about.json server/infrastructure_orders.json server/audio_orders.json server/service_directory.json server/text_languages.txt ./server/
COPY server/skills ./server/skills
COPY server/migrations ./server/migrations
COPY web/src/en.json ./web/src/en.json
# The model lists, compiled into the server too (rust/src/engine_process.rs).
COPY deploy/engine/models.dev-api.json.gz deploy/engine/engine-catalog.json.gz deploy/engine/upstream.json ./deploy/engine/
RUN cargo build --release --locked --manifest-path rust/Cargo.toml && \
    cargo build --release --locked --manifest-path rust/shared/document-core/Cargo.toml --bin lumen-document && \
    tar -xzf /tmp/dlib-20.0.1.tar.gz -C /tmp && \
    LUMEN_DLIB_SOURCE=/tmp/dlib-20.0.1 cargo build --release --locked --manifest-path rust/photo-ai/Cargo.toml && \
    mkdir /rust-notices && \
    cp -r "$(rustc --print sysroot)/share/doc/rust/licenses" /rust-notices/ && \
    cp "$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html" /rust-notices/

# The installer checks the host before the long image builds; it is the same native program.
FROM drive-tools AS preflight
ENTRYPOINT ["/build/rust/target/release/lumen-backend", "container-install"]

FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS engine-build
COPY deploy/engine/build-engine.py deploy/engine/upstream.json /engine-inputs/
COPY licenses/opencode/ /engine-notices/
RUN python /engine-inputs/build-engine.py --work /engine-build --output /engine-output --notices /engine-notices

# What the image gets of the engine; where it gets nothing, the engine is not downloaded either.
FROM scratch AS engine-carried
COPY --from=engine-build /engine-output/opencode /usr/local/bin/opencode
COPY --from=engine-build /engine-output/*.txt /engine-output/*.json /app/licenses/opencode/build/
FROM scratch AS engine-fetched
# Never empty: BuildKit would take `COPY --from=engine` below for the same step in both variants and hand a build of
# one the layer of the other.
COPY deploy/engine/upstream.json /app/licenses/opencode/upstream.json
FROM engine-${LUMEN_ENGINE} AS engine

FROM drive-tools AS memory-build
# encoder: the native installer bundles the hash-pinned search model and ONNX Runtime library.
RUN /build/rust/target/release/lumen-backend memory-install /opt/lumen-memory

FROM golang:1.27.5-bookworm@sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f AS photos-build
WORKDIR /build
COPY media-tools/go.mod media-tools/go.sum ./
RUN go mod download && go mod verify
COPY media-tools/main.go media-tools/main_test.go ./
RUN go test ./... && CGO_ENABLED=0 go build -trimpath -ldflags=-s -o /lumen-media .

FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS speech-build
RUN apt-get update && apt-get install -y --no-install-recommends cmake g++ make && rm -rf /var/lib/apt/lists/*
COPY deploy/fetch_speech.py server/media_models.json /tmp/
# Both speech programs are built twice: for processors with AVX2, and once more without AVX, AVX2, FMA, F16C and BMI2
# (`-sse42`, older and small ones). rust/src/media_catalog.rs starts the one that fits. Not ggml's variant libraries
# (GGML_CPU_ALL_VARIANTS): it also looks for them in the working folder, which is the job's folder.
ENV OLDER="-DGGML_SSE42=ON -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_F16C=OFF -DGGML_BMI2=OFF"
RUN python /tmp/fetch_speech.py && \
    build() { cmake -S /build/whisper.cpp-1.9.4 -B "$@" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_CURL=OFF -DGGML_NATIVE=OFF -DGGML_VULKAN=OFF -DGGML_OPENMP=OFF && cmake --build "$1" --target whisper-cli -j 4; } && \
    build /build/out && build /build/out/older $OLDER

FROM speech-build AS voice-build
COPY deploy/fetch_voice.py server/media_models.json /tmp/
RUN python /tmp/fetch_voice.py && \
    build() { cmake -S /build/llama.cpp-b11433 -B "$@" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_OPENSSL=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF && cmake --build "$1" --target llama-tts -j 4; } && \
    build /build/voice && build /build/voice/older $OLDER

# ONNX Runtime 1.30.0 (MIT) for the photo analysis: the unmodified library and its notices from the
# pinned wheel, the pin of rust/src/memory_install.rs.
FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS onnxruntime
ADD --checksum=sha256:8b611d24db2954545ce6bd9acd4670183cb368e4642450de7a9ab6474eb374ec \
    https://files.pythonhosted.org/packages/f1/38/8138eed225c5bc6ddfc05879ecac7dacc63c34b9b6f99be72839c1f6dc49/onnxruntime-1.30.0-cp314-cp314-manylinux_2_28_x86_64.whl /tmp/onnxruntime.whl
RUN mkdir /opt/onnxruntime && cd /opt/onnxruntime && \
    python -m zipfile -e /tmp/onnxruntime.whl /tmp/wheel && \
    cp /tmp/wheel/onnxruntime/capi/libonnxruntime.so.1.30.0 /tmp/wheel/onnxruntime/LICENSE /tmp/wheel/onnxruntime/ThirdPartyNotices.txt . && \
    echo "c902c70b3003c0e99fada202f37478c515ae9bba7944c2b2abd0017bae0c82ed  libonnxruntime.so.1.30.0" | sha256sum -c

# Camera RAW: LibRaw's own programs, built from the source archive supplied with the licenses.
FROM speech-build AS libraw-build
RUN apt-get update && apt-get install -y --no-install-recommends pkg-config zlib1g-dev libjpeg62-turbo-dev && rm -rf /var/lib/apt/lists/*
COPY licenses/photo-formats/libraw/LibRaw-0.22.1.tar.gz /tmp/
RUN echo "a789dc4e2409e2901d93793a4e0b80c7b49d0d97cf6ad71c850eb7616acfd786  /tmp/LibRaw-0.22.1.tar.gz" | sha256sum -c && tar -xzf /tmp/LibRaw-0.22.1.tar.gz -C /tmp && cd /tmp/LibRaw-0.22.1 && ./configure --disable-shared --disable-lcms --disable-jasper --disable-openmp && make -j 4 bin/dcraw_emu bin/raw-identify && strip bin/dcraw_emu bin/raw-identify

# Fixed ONNX models, category text features, and exports for editing.
FROM python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS photo-models
RUN python -m venv /build/photo/env
COPY deploy/photo-export-requirements-hashed.txt /tmp/photo-export-requirements.txt
COPY deploy/pip-requirements-hashed.txt /tmp/pip-requirements.txt
RUN /build/photo/env/bin/pip install --no-cache-dir --require-hashes -r /tmp/pip-requirements.txt
RUN /build/photo/env/bin/pip install --no-cache-dir --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/photo-export-requirements.txt
COPY deploy/fetch_photo_models.py deploy/fetch_photo_edit_models.py deploy/convert_photo_edit.py /build/photo/deploy/
COPY deploy/photo_edit_vendor /build/photo/deploy/photo_edit_vendor
# Keep the frozen prompt vectors from the full encoder. Only a source build
# fetches the 1,129,469,657-byte text model to make the compact search files.
COPY deploy/photo-models/siglip2.json /opt/photo-models/siglip2.json
# Editing: BiRefNet_lite from its authors' ONNX file, and Real-ESRGAN's compact network with both of its checkpoints.
RUN python /build/photo/deploy/fetch_photo_edit_models.py /opt/photo-edit-models && \
    /build/photo/env/bin/python /build/photo/deploy/convert_photo_edit.py /opt/photo-edit-models && \
    rm /opt/photo-edit-models/*.pth /opt/photo-edit-models/birefnet-lite-source.onnx

RUN python /build/photo/deploy/fetch_photo_models.py /build/photo/inputs
COPY --from=drive-tools /build/rust/photo-ai/target/release/lumen-photo-ai /usr/local/bin/lumen-photo-ai
RUN lumen-photo-ai shrink /build/photo/inputs /opt/photo-search-models && \
    mv /build/photo/inputs/*.dat /build/photo/inputs/siglip2-vision.onnx /opt/photo-models/ && \
    rm /build/photo/inputs/text_model.onnx /build/photo/inputs/tokenizer.json

# Published images do not convert per build: the stage above ran once, its result is kept as the fixed state
# named in deploy/photo-models.sha256 and handed in as `--build-context photo-models=<folder>`, which takes
# the stage's place (deploy/container_release.py build). A new state, made only when the models change:
#   docker build --target photo-models-state --output <folder> -f deploy/Dockerfile .
FROM scratch AS photo-models-state
COPY --from=photo-models /opt/photo-models /opt/photo-models
COPY --from=photo-models /opt/photo-search-models /opt/photo-search-models
COPY --from=photo-models /opt/photo-edit-models /opt/photo-edit-models

# R08: no Python ships. Debian 12 with the packages the programs need; Python only exists in build stages.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
ENV LUMEN_DATA=/data LUMEN_OPENCODE_BIN=/usr/local/bin/opencode
WORKDIR /app
# The languages of text recognition, one Debian package each.
COPY server/text_languages.txt /tmp/text_languages.txt
RUN printf 'path-exclude=/usr/share/gcc/python/*\npath-exclude=/usr/share/gdb/auto-load/*\n' > /etc/dpkg/dpkg.cfg.d/lumen-no-python && rm -rf /usr/share/gcc/python /usr/share/gdb/auto-load && apt-get -o APT::Update::Error-Mode=any update && apt-get upgrade -y && \
    for package in login passwd; do dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$package")" ge '1:4.13.1+dfsg1-0+deb12u1' || exit 1; done && \
    apt-get install -y --no-install-recommends ca-certificates netbase tzdata ripgrep ffmpeg libjxl-tools libavif-bin=0.11.1-* imagemagick-6.q16 tesseract-ocr $(awk '/^[a-z]/{print "tesseract-ocr-" $1}' /tmp/text_languages.txt | tr _ -) fonts-liberation2 fonts-dejavu-core fonts-noto-core && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libexpat1)" ge '2.5.0-1+deb12u6' && \
    mkdir -p /usr/local/share/lumen && dpkg-query -W > /usr/local/share/lumen/os-packages.txt && rm -rf /var/lib/apt/lists/*
COPY --from=drive-tools /build/rust/target/release/lumen-backend /usr/local/bin/lumen-backend
COPY --from=drive-tools /build/rust/shared/document-core/target/release/lumen-document /usr/local/bin/lumen-document
COPY --from=drive-tools /build/rust/photo-ai/target/release/lumen-photo-ai /usr/local/bin/lumen-photo-ai
COPY --from=onnxruntime /opt/onnxruntime /opt/onnxruntime
COPY --from=drive-tools /rust-notices /app/licenses/rust-standard-library
COPY --from=engine / /
RUN useradd --uid 10001 --create-home lumen && mkdir /data /service-keys && chown lumen:lumen /data /service-keys && chmod 700 /service-keys
COPY --from=memory-build --chown=10001:10001 /opt/lumen-memory /opt/lumen-memory
COPY --from=photo-models /opt/photo-models /opt/photo-models
COPY --from=photo-models /opt/photo-search-models /opt/photo-search-models
COPY --from=photo-models /opt/photo-edit-models /opt/photo-edit-models
# Check category, search and editing reference outputs in the final image. Editing must fit within the
# 6 GiB of address space an editing job has (rust/src/photo_codec.rs).
RUN export ORT_DISABLE_TELEMETRY=1 LUMEN_ONNX_RUNTIME=/opt/onnxruntime/libonnxruntime.so.1.30.0 && \
    lumen-photo-ai check /opt/photo-models && lumen-photo-ai check /opt/photo-search-models && \
    prlimit --as=6442450944 lumen-photo-ai check /opt/photo-edit-models
COPY --from=photos-build /lumen-media /usr/local/bin/lumen-media
# photo_raster.rs starts the image's codec programs by these paths, next to ImageMagick's convert.
COPY --from=libraw-build /tmp/LibRaw-0.22.1/bin/dcraw_emu /tmp/LibRaw-0.22.1/bin/raw-identify /usr/bin/
COPY --from=speech-build /build/out/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=speech-build /build/out/older/bin/whisper-cli /usr/local/bin/whisper-cli-sse42
COPY --from=speech-build /build/whisper.cpp-1.9.4/LICENSE /app/licenses/whisper.cpp/LICENSE
COPY --from=voice-build /build/voice/bin/llama-tts /usr/local/bin/llama-tts
COPY --from=voice-build /build/voice/older/bin/llama-tts /usr/local/bin/llama-tts-sse42
# No Python program ships; server/ holds data only.
COPY --chown=lumen:lumen server/photo-data ./server/photo-data
COPY --chown=lumen:lumen server/skills ./server/skills
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY licenses ./licenses
# The installation settings of this version: the update service takes them out of the signed image.
COPY deploy/container/compose.yaml /app/compose.yaml
USER 10001:10001
# ONNX Runtime 1.30 (memory search in the worker, photo models) otherwise keeps a device identifier and an
# upload queue below HOME.
ENV LUMEN_RUST_LISTEN=0.0.0.0:8090 ORT_DISABLE_TELEMETRY=1
EXPOSE 8090
STOPSIGNAL SIGTERM
CMD ["/usr/local/bin/lumen-backend","api"]
