# The image names below belong to the maintainers' private registry, which is not public yet; use your own registry name.
# The backup service: upstream restic/rest-server v0.14.0 (commit ad130de0), rebuilt with a current Go toolchain and
# Alpine base. Only change to the source: golang.org/x/crypto v0.38.0 -> v0.55.0 (11 HIGH CVEs); upstream's go test ./...
# passes with it as non-root (one test needs a non-root user). Same layout as the official image (Dockerfile.goreleaser
# and the .goreleaser.yml flags). The build fetches the upstream source itself, so the context does not matter:
#   docker build -t git.example.com/lumen/rest-server:0.14.0-<date> deploy/rest-server
#   docker push git.example.com/lumen/rest-server:0.14.0-<date>      # then pin the digest (see THIRD_PARTY_NOTICES.md)
FROM golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS builder
ENV CGO_ENABLED=0
ADD https://github.com/restic/rest-server.git#ad130de02124c445300f149fa4f8e826dfdd0e3f /build
WORKDIR /build
RUN go get golang.org/x/crypto@v0.55.0 && go build -trimpath -ldflags "-s -w -X main.version=0.14.0" -o rest-server ./cmd/rest-server

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
ENV DATA_DIRECTORY=/data
ENV PASSWORD_FILE=/data/.htpasswd
RUN apk add --no-cache --update apache2-utils && apk upgrade --no-cache
COPY --from=builder /build/docker/create_user /build/docker/delete_user /usr/bin/
COPY --from=builder /build/docker/entrypoint.sh /entrypoint.sh
COPY --from=builder /build/rest-server /usr/bin
LABEL org.opencontainers.image.source="https://github.com/restic/rest-server" org.opencontainers.image.revision="ad130de02124c445300f149fa4f8e826dfdd0e3f" org.opencontainers.image.version="0.14.0" org.opencontainers.image.licenses="BSD-2-Clause"
VOLUME /data
EXPOSE 8000
CMD [ "/entrypoint.sh" ]
