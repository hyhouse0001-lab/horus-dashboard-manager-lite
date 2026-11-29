package app

import (
    "errors"
    "testing"
    "time"
    "github.com/indiefan/home_assistant_nanit/pkg/client"
)
func TestHORUSRejectedNoStop(t *testing.T) {
    done := make(chan struct{})
    var calls []client.Streaming_Status
    horusRecover(done, func(s client.Streaming_Status) error {
        calls = append(calls,s); close(done); return errors.New(horusLimit)
    },func()(bool,bool){return false,false},horusTiming{time.Millisecond,time.Millisecond,time.Millisecond,time.Millisecond})
    if len(calls)!=1 || calls[0]!=client.Streaming_STARTED { t.Fatal(calls) }
}
func TestHORUSAcceptedNoMediaStopsBeforeRetry(t *testing.T) {
    done := make(chan struct{})
    var calls []client.Streaming_Status
    horusRecover(done,func(s client.Streaming_Status) error {
        calls=append(calls,s)
        if s==client.Streaming_STOPPED {close(done)}
        return nil
    },func()(bool,bool){return false,false},horusTiming{time.Millisecond,2*time.Millisecond,time.Millisecond,time.Millisecond})
    if len(calls)!=2 || calls[0]!=client.Streaming_STARTED || calls[1]!=client.Streaming_STOPPED {t.Fatal(calls)}
}
func TestHORUSNoRetryAfterFailedStop(t *testing.T) {
    var calls []client.Streaming_Status
    horusRecover(make(chan struct{}),func(s client.Streaming_Status) error {
        calls=append(calls,s)
        if s==client.Streaming_STOPPED { return errors.New("failed") }
        return errors.New("Request timeout")
    },func()(bool,bool){return false,false},horusTiming{time.Millisecond,time.Millisecond,time.Millisecond,time.Millisecond})
    if len(calls)!=2 || calls[1]!=client.Streaming_STOPPED {t.Fatal(calls)}
}
