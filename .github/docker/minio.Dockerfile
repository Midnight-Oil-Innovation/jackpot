# syntax=docker/dockerfile:1
#
# MinIO built from source. The build context is a checkout of minio/minio
# pinned to a commit SHA by .github/workflows/mirror-objectstore.yml -- this
# file deliberately clones nothing, so the pin lives in one place and the
# workflow log says which commit produced the binary.
#
# Why we build it at all: MinIO community edition's published images are gone
# (Docker Hub namespace withdrawn, quay.io now 401s anonymously). See
# docs/dockerfile_strategy.md "Third-party images we mirror" and
# B-INFRA-OBJSTORE-1.
#
# Shape matches the upstream image closely enough for the two consumers:
# ENTRYPOINT ["minio"] so `command: server /data` works unchanged in
# docker-compose.yml and tests/storage/conftest.py, and curl present because
# the compose healthcheck shells out to it.
# 1.24 because the pinned minio release declares `go 1.24.0` in go.mod (mc
# declares 1.23.0); an older toolchain refuses the module outright. Floating
# minor on purpose -- see the reproducibility note in the workflow header.
ARG GO_VERSION=1.24

FROM --platform=$BUILDPLATFORM golang:${GO_VERSION}-alpine AS build
# Cross-compile from the runner's native arch rather than emulating the target
# under QEMU: a Go build needs no target libc, and QEMU turns a 3-minute
# compile into a 30-minute one.
ARG TARGETARCH
ARG RELEASE_TAG
ARG COMMIT
WORKDIR /src
COPY . .
ENV CGO_ENABLED=0 GOOS=linux
RUN GOARCH="${TARGETARCH}" go build -trimpath \
      -ldflags "-s -w \
        -X github.com/minio/minio/cmd.Version=${RELEASE_TAG} \
        -X github.com/minio/minio/cmd.ReleaseTag=${RELEASE_TAG} \
        -X github.com/minio/minio/cmd.CommitID=${COMMIT}" \
      -o /out/minio ./

FROM alpine:3.20
RUN apk add --no-cache ca-certificates curl && mkdir -p /data
COPY --from=build /out/minio /usr/bin/minio
EXPOSE 9000 9001
ENTRYPOINT ["minio"]
CMD ["server", "/data"]
