# syntax=docker/dockerfile:1
#
# mc (the MinIO client) built from source, same arrangement as
# minio.Dockerfile: the context is a pinned checkout of minio/mc, the pin
# lives in .github/workflows/mirror-objectstore.yml.
#
# mc is used by the `minio_init` compose service, which overrides entrypoint
# with /bin/sh -c "mc alias set ... && mc mb ...", so this image needs a shell
# and mc on PATH and nothing else.
ARG GO_VERSION=1.22

FROM --platform=$BUILDPLATFORM golang:${GO_VERSION}-alpine AS build
ARG TARGETARCH
ARG RELEASE_TAG
ARG COMMIT
WORKDIR /src
COPY . .
ENV CGO_ENABLED=0 GOOS=linux
RUN GOARCH="${TARGETARCH}" go build -trimpath \
      -ldflags "-s -w \
        -X github.com/minio/mc/cmd.Version=${RELEASE_TAG} \
        -X github.com/minio/mc/cmd.ReleaseTag=${RELEASE_TAG} \
        -X github.com/minio/mc/cmd.CommitID=${COMMIT}" \
      -o /out/mc ./

FROM alpine:3.20
RUN apk add --no-cache ca-certificates
COPY --from=build /out/mc /usr/bin/mc
ENTRYPOINT ["mc"]
