package app

import (
    "errors"
    "testing"
    "time"
    "github.com/indiefan/home_assistant_nanit/pkg/client"
)
func fastTiming() horusTiming {
    return horusTiming{time.Millisecond, 2*time.Millisecond, time.Millisecond, time.Millisecond, 2*time.Millisecond, 8*time.Millisecond}
}
func assertCalls(t *testing.T, actual []client.Streaming_Status, expected ...client.Streaming_Status) {
    t.Helper()
    if len(actual)!=len(expected) {t.Fatalf("calls %v want %v",actual,expected)}
    for i:=range actual {if actual[i]!=expected[i] {t.Fatalf("calls %v want %v",actual,expected)}}
}
func TestHORUSRejectedNoStop(t *testing.T) {
    var calls []client.Streaming_Status
    if !horusRecover(make(chan struct{}),func(s client.Streaming_Status)error{
        calls=append(calls,s);return errors.New(horusLimit)
    },func()(bool,bool){return false,false},fastTiming()){t.Fatal("expected fresh generation")}
    assertCalls(t,calls,client.Streaming_STARTED)
}
func TestHORUSUnknownStartNoStop(t *testing.T) {
    var calls []client.Streaming_Status
    if !horusRecover(make(chan struct{}),func(s client.Streaming_Status)error{
        calls=append(calls,s);return errors.New("Request timeout")
    },func()(bool,bool){return false,false},fastTiming()){t.Fatal("expected fresh generation")}
    assertCalls(t,calls,client.Streaming_STARTED)
}
func TestHORUSAcceptedNoMediaStopsBeforeRenew(t *testing.T) {
    for _,fail:=range []bool{false,true}{
        var calls []client.Streaming_Status
        if !horusRecover(make(chan struct{}),func(s client.Streaming_Status)error{
            calls=append(calls,s);if fail && s==client.Streaming_STOPPED{return errors.New("failed")};return nil
        },func()(bool,bool){return false,false},fastTiming()){t.Fatal("expected fresh generation")}
        assertCalls(t,calls,client.Streaming_STARTED,client.Streaming_STOPPED)
    }
}
func TestHORUSCancelledAfterStartNoStop(t *testing.T) {
    done:=make(chan struct{});var calls []client.Streaming_Status
    if horusRecover(done,func(s client.Streaming_Status)error{
        calls=append(calls,s);close(done);return nil
    },func()(bool,bool){return false,false},fastTiming()){t.Fatal("cancelled generation renewed")}
    assertCalls(t,calls,client.Streaming_STARTED)
}
func TestHORUSObserveExistingPublisherNoDuplicateStart(t *testing.T) {
    done:=make(chan struct{});var calls []client.Streaming_Status
    if horusRecover(done,func(s client.Streaming_Status)error{
        calls=append(calls,s);return nil
    },func()(bool,bool){close(done);return true,true},fastTiming()){t.Fatal("unexpected renewal")}
    assertCalls(t,calls)
}
func TestHORUSPowerLossThenFreshGeneration(t *testing.T) {
    var calls []client.Streaming_Status; n:=0
    if !horusRecover(make(chan struct{}),func(s client.Streaming_Status)error{
        calls=append(calls,s);if s==client.Streaming_STOPPED{return errors.New("Request timeout")};return nil
    },func()(bool,bool){n++;return n==2||n==3,n==2||n==3},fastTiming()){t.Fatal("lost media must renew")}
    assertCalls(t,calls,client.Streaming_STARTED,client.Streaming_STOPPED)
    done:=make(chan struct{});n=0;calls=nil
    if horusRecover(done,func(s client.Streaming_Status)error{calls=append(calls,s);return nil},
        func()(bool,bool){n++;if n>=4{close(done)};return n>=2,n>=2},fastTiming()){t.Fatal("healthy generation renewed")}
    assertCalls(t,calls,client.Streaming_STARTED)
}
func TestHORUSBriefAudioLossPreservesVideo(t *testing.T) {
    done:=make(chan struct{});n:=0;var calls []client.Streaming_Status
    timing:=fastTiming();timing.audioGrace=time.Second
    if horusRecover(done,func(s client.Streaming_Status)error{calls=append(calls,s);return nil},
        func()(bool,bool){n++;if n==5{close(done)};return n>=2,n>=4},timing){t.Fatal("unexpected renewal")}
    assertCalls(t,calls,client.Streaming_STARTED)
}
