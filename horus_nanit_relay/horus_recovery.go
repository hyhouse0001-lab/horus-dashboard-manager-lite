package app

import (
    "time"
    "github.com/indiefan/home_assistant_nanit/pkg/client"
    "github.com/indiefan/home_assistant_nanit/pkg/rtmpserver"
    "github.com/indiefan/home_assistant_nanit/pkg/utils"
    "github.com/rs/zerolog/log"
)

const horusLimit = "Forbidden: Number of Mobile App connections above limit, declining connection"

type horusRequest func(client.Streaming_Status) error
type horusFresh func() (bool, bool)
type horusTiming struct { poll, startup, retry, report, limit, audioGrace time.Duration }

func horusWait(done <-chan struct{}, delay time.Duration) bool {
    t := time.NewTimer(delay)
    defer t.Stop()
    select { case <-done: return false; case <-t.C: return true }
}
func horusActive(done <-chan struct{}) bool {
    select { case <-done: return false; default: return true }
}

// True asks the upstream manager to invalidate this specific control generation.
// Never send STOP for an unacknowledged START, explicit rejection or dead socket.
// Only one worker per ready generation may send START.
func horusRecover(done <-chan struct{}, request horusRequest, fresh horusFresh, timing horusTiming) bool {
    // A still-live publisher may belong to a previous generation. Observe it;
    // never issue another START or STOP while the publisher has fresh media.
    for horusActive(done) {
        video, audio := fresh()
        if !video && !audio { break }
        if !horusWait(done, timing.poll) { return false }
    }
    if !horusActive(done) { return false }
    err := request(client.Streaming_STARTED)
    if !horusActive(done) { return false }
    if err != nil {
        delay := timing.retry
        if err.Error() == horusLimit {
            log.Warn().Msg("HORUS relay: camera connection limit; no STOP sent to other sessions")
            delay = timing.limit
        } else if err.Error() == "Request timeout" {
            log.Warn().Msg("HORUS relay: START acknowledgement timed out; ownership unknown; no STOP sent")
        } else {
            log.Warn().Msg("HORUS relay: START rejected; no STOP sent")
        }
        return horusWait(done, delay) && horusActive(done)
    }
    log.Warn().Msg("HORUS relay: START acknowledged; awaiting incoming media")
    deadline := time.Now().Add(timing.startup)
    for horusActive(done) {
        video, _ := fresh()
        if video || !time.Now().Before(deadline) { break }
        if !horusWait(done, timing.poll) { return false }
    }
    var audioMissing time.Time
    nextReport := time.Now()
    wasDegraded := false
    for horusActive(done) {
        video, audio := fresh()
        if !video {
            log.Warn().Msg("HORUS relay: video missing or stalled")
            break
        }
        if audio {
            audioMissing = time.Time{}
            if wasDegraded || !time.Now().Before(nextReport) {
                log.Warn().Msg("HORUS relay: fresh incoming audio and video packets verified")
                nextReport = time.Now().Add(timing.report)
            }
            wasDegraded = false
        } else {
            if audioMissing.IsZero() {
                audioMissing = time.Now()
                wasDegraded = true
                log.Warn().Msg("HORUS relay: video fresh; audio degraded; preserving video during grace period")
            }
            if time.Since(audioMissing) >= timing.audioGrace {
                log.Warn().Msg("HORUS relay: persistent audio loss; attempting owned-session recovery")
                break
            }
        }
        if !horusWait(done, timing.poll) { return false }
    }
    if !horusActive(done) { return false }
    // START was acknowledged on this same generation. No STOP after cancellation.
    if err := request(client.Streaming_STOPPED); err != nil {
        log.Warn().Msg("HORUS relay: own-session STOP not acknowledged; invalidating control generation")
    } else {
        log.Warn().Msg("HORUS relay: own-session STOP acknowledged; renewing control generation")
    }
    return horusWait(done, timing.retry) && horusActive(done)
}

func runHORUSStream(done <-chan struct{}, target string, conn *client.WebsocketConnection, uid string) {
    request := func(status client.Streaming_Status) error {
        if !horusActive(done) { return errHORUSCancelled{} }
        await := conn.SendRequest(client.RequestType_PUT_STREAMING, &client.Request{
            Streaming: &client.Streaming{
                Id: client.StreamIdentifier(client.StreamIdentifier_MOBILE).Enum(),
                RtmpUrl: utils.ConstRefStr(target),
                Status: status.Enum(),
                Attempts: utils.ConstRefInt32(1),
            },
        })
        _, err := await(10*time.Second)
        return err
    }
    fresh := func() (bool,bool) { return rtmpserver.HORUSMediaFresh(uid, 15*time.Second) }
    timing := horusTiming{time.Second, 30*time.Second, 5*time.Second, time.Minute, time.Minute, 90*time.Second}
    if horusRecover(done, request, fresh, timing) && horusActive(done) {
        log.Warn().Msg("HORUS relay: requesting fresh control WebSocket")
        conn.HORUSReconnect()
    }
}

type errHORUSCancelled struct{}
func (errHORUSCancelled) Error() string { return "HORUS control generation cancelled" }
