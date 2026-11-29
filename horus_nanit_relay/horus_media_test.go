package rtmpserver

import (
    "testing"
    "time"
    "github.com/notedit/rtmp/av"
)
func TestHORUSMediaGeneration(t *testing.T) {
    uid:="test"
    old:=beginHORUSMedia(uid)
    markHORUSMedia(uid,old,av.H264,1)
    v,a:=HORUSMediaFresh(uid,time.Second)
    if !v || a {t.Fatal(v,a)}
    next:=beginHORUSMedia(uid)
    endHORUSMedia(uid,old)
    markHORUSMedia(uid,old,av.AAC,1)
    markHORUSMedia(uid,next,av.H264,1)
    markHORUSMedia(uid,next,av.AAC,1)
    v,a=HORUSMediaFresh(uid,time.Second)
    if !v || !a {t.Fatal(v,a)}
    endHORUSMedia(uid,next)
    v,a=HORUSMediaFresh(uid,time.Second)
    if v || a {t.Fatal(v,a)}
}
