package rtmpserver

import (
    "sync"
    "time"
    "github.com/notedit/rtmp/av"
)

type horusMedia struct { video, audio time.Time }
var horusMediaMu sync.Mutex
var horusMediaByUID = map[string]*horusMedia{}

func beginHORUSMedia(uid string) *horusMedia {
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    m := &horusMedia{}
    horusMediaByUID[uid] = m
    return m
}
func endHORUSMedia(uid string, m *horusMedia) {
    horusMediaMu.Lock()
    defer horusMediaMu.Unlock()
    if horusMediaByUID[uid] == m { delete(horusMediaByUID, uid) }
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
