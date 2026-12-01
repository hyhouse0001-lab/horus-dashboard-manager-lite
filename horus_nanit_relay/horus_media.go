package rtmpserver

import (
    "sync"
    "time"
    "github.com/notedit/rtmp/av"
    "github.com/rs/zerolog/log"
)

type horusMedia struct { video, audio, began time.Time }
var horusMediaMu sync.Mutex
var horusMediaByUID = map[string]*horusMedia{}

func beginHORUSMedia(uid string) *horusMedia {
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    _, replaced := horusMediaByUID[uid]
    m := &horusMedia{began: time.Now()}
    horusMediaByUID[uid] = m
    log.Warn().Str("horus_event", "publisher_connected").Bool("replaced_previous", replaced).Msg("HORUS relay: camera publisher connected")
    return m
}
func endHORUSMedia(uid string, m *horusMedia) {
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    current := horusMediaByUID[uid] == m
    if current { delete(horusMediaByUID, uid) }
    log.Warn().Str("horus_event", "publisher_closed").Bool("current", current).
        Int64("duration_ms", time.Since(m.began).Milliseconds()).Msg("HORUS relay: camera publisher closed")
}
func markHORUSMedia(uid string, m *horusMedia, typ, size int) {
    if size <= 0 { return }
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    if horusMediaByUID[uid] != m { return }
    switch typ {
    case av.H264: m.video = time.Now()
    case av.AAC, av.OPUS: m.audio = time.Now()
    }
}
func HORUSMediaFresh(uid string, age time.Duration) (bool, bool) {
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    m := horusMediaByUID[uid]
    if m == nil { return false, false }
    now := time.Now()
    return !m.video.IsZero() && now.Sub(m.video) <= age,
           !m.audio.IsZero() && now.Sub(m.audio) <= age
}
