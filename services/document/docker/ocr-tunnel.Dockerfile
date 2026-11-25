FROM alpine:3.20

RUN apk add --no-cache openssh-client curl ca-certificates \
    && addgroup -g 10002 tunnel \
    && adduser -D -H -u 10002 -G tunnel tunnel

COPY services/document/docker/ocr-tunnel-entrypoint.sh /tmp/ocr-tunnel-entrypoint.sh
RUN tr -d '\r' < /tmp/ocr-tunnel-entrypoint.sh > /usr/local/bin/ocr-tunnel-entrypoint.sh \
    && chmod 0555 /usr/local/bin/ocr-tunnel-entrypoint.sh \
    && rm -f /tmp/ocr-tunnel-entrypoint.sh

USER tunnel
ENTRYPOINT ["/usr/local/bin/ocr-tunnel-entrypoint.sh"]
