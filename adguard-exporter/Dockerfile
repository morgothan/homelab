# Local build of henrywhitaker3/adguard-exporter v1.2.1 with the cross-server
# adguard_running reset bug fixed (see worker.patch and README.md).
FROM golang:1.25.1-alpine AS build

RUN apk add --no-cache git
WORKDIR /src
RUN git clone --depth 1 --branch v1.2.1 https://github.com/henrywhitaker3/adguard-exporter.git .
COPY worker.patch /tmp/worker.patch
RUN git apply /tmp/worker.patch && CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o /adguard-exporter .

FROM alpine:3.22.1 AS certs
RUN apk add --no-cache ca-certificates

FROM scratch
WORKDIR /
COPY --from=certs /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/
COPY --from=build /adguard-exporter /adguard-exporter
USER 65532:65532
ENTRYPOINT ["/adguard-exporter"]
