FROM debian:bookworm-slim AS sample-builder
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*
COPY synthetic.rtf /tmp/synthetic.rtf
RUN mkdir /sample && libreoffice -env:UserInstallation=file:///tmp/lo-profile \
    --headless --convert-to 'doc:MS Word 97' --outdir /sample /tmp/synthetic.rtf \
    && test -s /sample/synthetic.doc

FROM scratch AS sample
COPY --from=sample-builder /sample/synthetic.doc /

FROM debian:bookworm-slim AS converter
RUN apt-get update && apt-get install -y --no-install-recommends antiword \
    && test -r /usr/share/antiword/UTF-8.txt && rm -rf /var/lib/apt/lists/*
USER 65534:65534
ENTRYPOINT ["/usr/bin/antiword", "-m", "UTF-8.txt", "-"]
