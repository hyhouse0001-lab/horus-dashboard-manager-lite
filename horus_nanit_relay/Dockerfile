FROM golang:1.24-alpine AS build
RUN apk add --no-cache git python3
RUN git clone https://github.com/indiefan/home_assistant_nanit.git /src && cd /src && git checkout d01a3cb958f152816529326eff96a3b26b220a27
COPY harden.py /harden.py
COPY horus_recovery.go horus_recovery_test.go /src/pkg/app/
COPY horus_media.go horus_media_test.go /src/pkg/rtmpserver/
RUN cd /src && python3 /harden.py && CGO_ENABLED=0 go test ./pkg/app ./pkg/rtmpserver -run TestHORUS -count=1 && CGO_ENABLED=0 go build -o /nanit ./cmd/nanit/
FROM golang:1.24-alpine AS relay
RUN apk add --no-cache git
RUN git clone https://github.com/AlexxIT/go2rtc.git /src && cd /src && git checkout fa580c516efa95770be2137855c3c3cf19b8092b && CGO_ENABLED=0 go build -o /go2rtc .
FROM alpine:3.22
RUN apk add --no-cache ffmpeg python3 ca-certificates
COPY --from=build /nanit /usr/local/bin/nanit
COPY --from=relay /go2rtc /usr/local/bin/go2rtc
COPY run.py enroll.py media_probe.py /
CMD ["python3","/run.py"]
