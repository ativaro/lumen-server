# The backup service: upstream restic/rest-server v0.14.0 (commit ad130de0), rebuilt with a current Go toolchain and
# Alpine base. The dependency update selects x/crypto v0.61.0, x/sys v0.51.0 and Go 1.26 for the module.
# The upstream Go sources are unchanged. Same layout as the official image (Dockerfile.goreleaser
# and the .goreleaser.yml flags). The build fetches the upstream source itself; the context (the source tree) only
# brings the source offer of the image:
#   docker build -t <registry>/rest-server:0.14.0-<date> -f deploy/rest-server/Dockerfile .
#   docker push <registry>/rest-server:0.14.0-<date>      # then pin the digest (see THIRD_PARTY_NOTICES.md)
FROM golang:1.27-alpine@sha256:116c17d8c68fa18fe4d06e6701246279c4640780f2b45d91282fa33b3bc8e3b1 AS builder
ENV CGO_ENABLED=0
ADD https://github.com/restic/rest-server.git#ad130de02124c445300f149fa4f8e826dfdd0e3f /build
WORKDIR /build
RUN go get golang.org/x/crypto@v0.61.0 && go mod verify && go build -trimpath -ldflags "-s -w -X main.version=0.14.0" -o rest-server ./cmd/rest-server
# The license files of rest-server, Go and every module compiled into the program; a module without one stops
# the build.
RUN mkdir /notices && cp LICENSE /notices/LICENSE && cp "$(go env GOROOT)/LICENSE" /notices/go-LICENSE && \
    go list -deps -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Dir}}{{end}}{{end}}' ./cmd/rest-server > /modules && \
    sort -u /modules | while read -r module folder; do \
      mkdir -p "/notices/$module"; cp "$folder"/LICEN* "$folder"/COPYING* "$folder"/NOTICE* "/notices/$module/" 2>/dev/null; \
      [ -n "$(ls "/notices/$module")" ] || { echo "no license file: $module" >&2; exit 1; }; \
    done

# Texts of the licenses Alpine's packages name but do not bring (GPL and others): Debian's verbatim copies.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e AS license-texts

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
ENV DATA_DIRECTORY=/data
ENV PASSWORD_FILE=/data/.htpasswd
RUN apk upgrade --no-cache && apk add --no-cache 'apache2-utils>=2.4.72-r0' && \
    for package in busybox busybox-binsh ssl_client; do apk --no-network info --installed "$package>=1.37.0-r35" || exit 1; done
COPY --from=builder /build/docker/create_user /build/docker/delete_user /usr/bin/
COPY --from=builder /build/docker/entrypoint.sh /entrypoint.sh
COPY --from=builder /build/rest-server /usr/bin
COPY --from=builder /notices /usr/share/licenses/rest-server
COPY --from=license-texts /usr/share/common-licenses /usr/share/licenses/common
COPY licenses/SOURCE-OFFER.txt licenses/SOURCE.txt /usr/share/licenses/rest-server/
LABEL org.opencontainers.image.url="https://github.com/restic/rest-server" org.opencontainers.image.revision="ad130de02124c445300f149fa4f8e826dfdd0e3f" org.opencontainers.image.version="0.14.0" org.opencontainers.image.licenses="BSD-2-Clause"
VOLUME /data
EXPOSE 8000
CMD [ "/entrypoint.sh" ]
