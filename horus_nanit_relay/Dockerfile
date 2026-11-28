FROM golang:1.24-alpine AS build
RUN apk add --no-cache git
RUN git clone https://github.com/indiefan/home_assistant_nanit.git /src && cd /src && git checkout d01a3cb958f152816529326eff96a3b26b220a27 && CGO_ENABLED=0 go build -o /nanit ./cmd/nanit/
FROM golang:1.24-alpine AS relay
RUN apk add --no-cache git
RUN git clone --branch v1.9.9 --depth 1 https://github.com/AlexxIT/go2rtc.git /src && cd /src && CGO_ENABLED=0 go build -o /go2rtc .
FROM alpine:3.22
RUN apk add --no-cache ffmpeg python3 ca-certificates
COPY --from=build /nanit /usr/local/bin/nanit
COPY --from=relay /go2rtc /usr/local/bin/go2rtc
COPY run.py /run.py
CMD ["python3","/run.py"]
