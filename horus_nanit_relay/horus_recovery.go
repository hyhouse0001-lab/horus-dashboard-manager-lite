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
type horusTiming struct { poll, startup, retry, report time.Duration }

func horusWait(done <-chan struct{}, delay time.Duration) bool {
    t := time.NewTimer(delay)
    defer t.Stop()
    select { case <-done: return false; case <-t.C: return true }
}

// Only this single synchronous worker issues START or STOP on a ready socket.
// An explicit rejection does not grant ownership of any existing slot.
func horusRecover(done <-chan struct{}, request horusRequest, fresh horusFresh, timing horusTiming) {
    owned := false
    release := func() bool {
        if !owned { return true }
        if err := request(client.Streaming_STOPPED); err != nil {
            log.Warn().Msg("HORUS relay: own-session STOP not acknowledged; no further START on this socket")
            return false
        }
        owned = false
        log.Warn().Msg("HORUS relay: own-session STOP acknowledged")
        return true
    }
    defer func() { if owned { release() } }()
    for {
        select { case <-done: return; default: }
        video, audio := fresh()
        if !owned && (video || audio) {
            // An existing publisher might belong to an earlier connection. Never
            // send STOP to it without ownership; observe until it becomes stale.
            if !horusWait(done, timing.poll) { return }
            continue
        }
        err := request(client.Streaming_STARTED)
        if err != nil {
            if err.Error() == horusLimit {
                log.Warn().Msg("HORUS relay: camera connection limit; no STOP sent to other sessions")
            } else if err.Error() == "Request timeout" {
                owned = true // START may have reached the camera despite missing ACK
                log.Warn().Msg("HORUS relay: own START timed out; releasing requested session")
                if !release() { owned = false; return }
            } else {
                log.Warn().Msg("HORUS relay: camera rejected START; no STOP sent")
            }
            if !horusWait(done, timing.retry) { return }
            continue
        }
        owned = true
        log.Warn().Msg("HORUS relay: START acknowledged; awaiting actual audio and video")
        deadline := time.Now().Add(timing.startup)
        for {
            select { case <-done: return; default: }
            video, audio = fresh()
            if video && audio { break }
            if !time.Now().Before(deadline) { break }
            if !horusWait(done, timing.poll) { return }
        }
        if video && audio {
            log.Warn().Msg("HORUS relay: fresh incoming audio and video packets verified")
            nextReport := time.Now().Add(timing.report)
            for horusWait(done, timing.poll) {
                video, audio = fresh()
                if !video || !audio { break }
                if !time.Now().Before(nextReport) {
                    log.Warn().Msg("HORUS relay: incoming audio and video remain fresh")
                    nextReport = time.Now().Add(timing.report)
                }
            }
            select { case <-done: return; default: }
        }
        log.Warn().Bool("video_fresh", video).Bool("audio_fresh", audio).Msg("HORUS relay: media missing or stalled; releasing own session")
        if !release() { owned = false; return }
        if !horusWait(done, timing.retry) { return }
    }
}

func runHORUSStream(done <-chan struct{}, target string, conn *client.WebsocketConnection, uid string) {
    request := func(status client.Streaming_Status) error {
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
    horusRecover(done, request, fresh, horusTiming{time.Second, 30*time.Second, 300*time.Second, time.Minute})
}
