# Build binaries and frontend first with scripts/build-container.ps1. The
# Docker context is restricted to those outputs by .dockerignore.
ARG ALPINE_IMAGE=alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc
FROM ${ALPINE_IMAGE} AS runtime-files
RUN apk add --no-cache ca-certificates tzdata \
    && mkdir -p /runtime/data /runtime/tmp \
    && chown 10001:10001 /runtime/data \
    && chmod 1777 /runtime/tmp

FROM scratch AS production
COPY --from=runtime-files /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=runtime-files /usr/share/zoneinfo /usr/share/zoneinfo
COPY --from=runtime-files /runtime/ /
COPY --chmod=0555 .container-build/newapi-manager /app/newapi-manager
COPY --chmod=0555 .container-build/newapi-data /app/newapi-data
COPY .container-build/frontend/ /app/frontend/
ENV TZ=Asia/Shanghai \
    NEWAPI_DATA_DIR=/data \
    GO_ADDR=0.0.0.0:8004
WORKDIR /app
USER 10001:10001
EXPOSE 8004
STOPSIGNAL SIGTERM
ENTRYPOINT ["/app/newapi-manager"]
CMD ["-addr=0.0.0.0:8004", "-data-dir=/data", "-static-dir=/app/frontend", "-automatic=false"]
