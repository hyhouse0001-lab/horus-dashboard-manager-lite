"""Apply narrow fail-closed access restrictions to the pinned receiver."""
from pathlib import Path

def replace_once(path, old, new):
    p = Path(path)
    src = p.read_text()
    if src.count(old) != 1:
        raise RuntimeError("Pinned source mismatch: " + path)
    p.write_text(src.replace(old, new))

def main():
    # Docker host port can differ from the fixed container RTMP listener.
    replace_once("cmd/nanit/main.go", 'ListenAddr: m[1],', 'ListenAddr: ":1935",')
    p = "pkg/app/app.go"
    replace_once(p, '"fmt"', '"fmt"\n\t"os"')
    replace_once(p, "\tvar cleanup func()\n\n\t// Local streaming\n\tif app.Opts.RTMP != nil {\n\t\tinitializeLocalStreaming := func() {\n\t\t\trequestLocalStreaming(babyUID, app.getLocalStreamURL(babyUID), client.Streaming_STARTED, conn, app.BabyStateManager)\n\t\t}\n\n\t\t// Watch for stream liveness change\n\t\tunsubscribe := app.BabyStateManager.Subscribe(func(updatedBabyUID string, stateUpdate baby.State) {\n\t\t\t// Do another streaming request if stream just turned unhealthy\n\t\t\tif updatedBabyUID == babyUID && stateUpdate.StreamState != nil && *stateUpdate.StreamState == baby.StreamState_Unhealthy {\n\t\t\t\t// Prevent duplicate request if we already received failure\n\t\t\t\tif app.BabyStateManager.GetBabyState(babyUID).GetStreamRequestState() != baby.StreamRequestState_RequestFailed {\n\t\t\t\t\tgo initializeLocalStreaming()\n\t\t\t\t}\n\t\t\t}\n\t\t})\n\n\t\tcleanup = func() {\n\t\t\t// Stop listening for stream liveness change\n\t\t\tunsubscribe()\n\n\t\t\t// Stop local streaming\n\t\t\tstate := app.BabyStateManager.GetBabyState(babyUID)\n\t\t\tif state.GetIsWebsocketAlive() && state.GetStreamState() == baby.StreamState_Alive {\n\t\t\t\trequestLocalStreaming(babyUID, app.getLocalStreamURL(babyUID), client.Streaming_STOPPED, conn, app.BabyStateManager)\n\t\t\t}\n\t\t}\n\n\t\t// Initialize local streaming upon connection if we know that the stream is not alive\n\t\tbabyState := app.BabyStateManager.GetBabyState(babyUID)\n\t\tif babyState.GetStreamState() != baby.StreamState_Alive {\n\t\t\tif babyState.GetStreamRequestState() != baby.StreamRequestState_Requested || babyState.GetStreamState() == baby.StreamState_Unhealthy {\n\t\t\t\tgo initializeLocalStreaming()\n\t\t\t}\n\t\t}\n\t}\n\n\t<-childCtx.Done()\n\tif cleanup != nil {\n\t\tcleanup()\n\t}", "\tif app.Opts.RTMP != nil && babyUID == os.Getenv(\"HORUS_BABY_UID\") {\n\t\trunHORUSStream(childCtx.Done(), app.getLocalStreamURL(babyUID), conn, babyUID)\n\t\treturn\n\t}\n\t<-childCtx.Done()")
    p = "pkg/rtmpserver/server.go"
    replace_once(p, '"net"', '"net"\n\t"github.com/notedit/rtmp/av"')
    replace_once(p, 'publisher := s.getNewPublisher(babyUID)', '''publisher := s.getNewPublisher(babyUID)
        media := beginHORUSMedia(babyUID)
        defer endHORUSMedia(babyUID, media)
        defer nc.Close()''')
    replace_once(p, 'publisher.broadcast(pkt)', '''if pkt.Type == av.H264 || pkt.Type == av.AAC || pkt.Type == av.OPUS {
                markHORUSMedia(babyUID, media, pkt.Type, len(pkt.Data))
            }
            publisher.broadcast(pkt)''')
    replace_once(p, '"net"', '"net"\n\t"os"')
    replace_once(p, 'go s.HandleNetConn(nc)', '''peer, ok := nc.RemoteAddr().(*net.TCPAddr)
        allowed := net.ParseIP(os.Getenv("HORUS_CAMERA_IP"))
        if !ok || allowed == nil || (!peer.IP.IsLoopback() && !peer.IP.Equal(allowed)) {
            nc.Close()
            continue
        }
        go s.HandleNetConn(nc)''')
    replace_once(p, 'babyUID := submatch[1]', '''peer, ok := nc.RemoteAddr().(*net.TCPAddr)
    allowed := net.ParseIP(os.Getenv("HORUS_CAMERA_IP"))
    babyUID := submatch[1]
    if !ok || allowed == nil || babyUID != os.Getenv("HORUS_BABY_UID") ||
        (c.Publishing && !peer.IP.Equal(allowed)) ||
        (!c.Publishing && !peer.IP.IsLoopback()) {
        nc.Close()
        return
    }''')
    p = "pkg/client/rest.go"
    replace_once(p, 'r, clientErr := myClient.Post("https://api.nanit.com/tokens/refresh", "application/json", bytes.NewBuffer(requestBody))', '''req, reqErr := http.NewRequest("POST", "https://api.nanit.com/tokens/refresh", bytes.NewBuffer(requestBody))
    if reqErr != nil { return reqErr }
    req.Header.Set("Content-Type", "application/json")
    req.Header.Set("nanit-api-version", "1")
    req.Header.Set("User-Agent", "Nanit/767 CFNetwork/1498.700.2 Darwin/23.6.0")
    req.Header.Set("Authorization", c.SessionStore.Session.AuthToken)
    r, clientErr := myClient.Do(req)''')
    replace_once(p, 'req.Header.Set("Authorization", c.SessionStore.Session.AuthToken)\n\n\t\t\tres, clientErr := myClient.Do(req)', '''req.Header.Set("Authorization", c.SessionStore.Session.AuthToken)
            req.Header.Set("nanit-api-version", "1")
            req.Header.Set("User-Agent", "Nanit/767 CFNetwork/1498.700.2 Darwin/23.6.0")

            res, clientErr := myClient.Do(req)''')
    replace_once(p, 'c.Login() // We don\'t have a refresh token, e.g. initial login so we need to supply username/password', 'log.Fatal().Msg("Private Nanit session renewal failed; re-enrollment required")')
    replace_once("pkg/session/session.go", "os.O_RDWR|os.O_CREATE, 0644", "os.O_RDWR|os.O_CREATE|os.O_TRUNC, 0600")


    # Recycle the actual upstream attempt, not merely its ready-handler child.
    p = "pkg/client/websocket_conn.go"
    replace_once(p, "\tsocket *gowebsocket.Socket\n", "\tsocket *gowebsocket.Socket\n\tHORUSReconnect func()\n")
    # A response can arrive after timeout; do not close a channel a sender still owns.
    replace_once(p, """			select {
			case <-resC:
				return // Channel already closed (ie. timeout)
			default:
				resC <- res
			}""", """			select {
			case resC <- res:
			default:
			}""")
    replace_once(p, """		timer := time.NewTimer(timeout)

		select {
		case <-timer.C:
			close(resC)
			return nil, errors.New("Request timeout")
		case res := <-resC:
			close(resC)
			timer.Stop()""", """		timer := time.NewTimer(timeout)
		defer timer.Stop()
		defer func() {
			conn.resHandlersMu.Lock()
			delete(conn.resHandlers, id)
			conn.resHandlersMu.Unlock()
		}()

		select {
		case <-timer.C:
			return nil, errors.New("Request timeout")
		case res := <-resC:""")
    p = "pkg/client/websocket.go"
    replace_once(p, "ResetThreshold: 2 * time.Second,", "ResetThreshold: 2 * time.Minute,")
    replace_once(p, """			// 2 * time.Second,
			30 * time.Second,
			2 * time.Minute,
			15 * time.Minute,
			1 * time.Hour,""", """			5 * time.Second,
			15 * time.Second,
			30 * time.Second,
			60 * time.Second,""")
    replace_once(p, """	manager.API.MaybeAuthorize(attempt.GetTry() > 1)""", """	if attempt.GetTry() > 1 || manager.Session.AuthToken == "" || time.Since(manager.Session.AuthTime) > AuthTokenTimelife {
		if err := manager.API.RenewSession(); err != nil {
			log.Warn().Msg("HORUS relay: control authentication renewal failed; retrying with backoff")
			attempt.Fail(errors.New("HORUS control authentication renewal failed"))
			return
		}
	}
	log.Warn().Int("attempt", attempt.GetTry()).Msg("HORUS relay: opening control WebSocket")""")
    replace_once(p, """	var once sync.Once // Just because gowebsocket is buggy and can invoke OnDisconnect multiple times :-/""", """	var once sync.Once // Just because gowebsocket is buggy and can invoke OnDisconnect multiple times :-/
	var generationConn *WebsocketConnection // guarded by manager.mu
	clearGeneration := func() {
		manager.mu.Lock()
		if manager.readyState != nil && manager.readyState.Connection == generationConn {
			manager.readyState = nil
		}
		generationConn = nil
		manager.mu.Unlock()
	}""")
    replace_once(p, """		go func() {
			conn := NewWebsocketConnection(&socket)
			readyState := readyState{attempt, conn}

			manager.mu.Lock()
			manager.readyState = &readyState""", """		conn := NewWebsocketConnection(&socket)
		conn.HORUSReconnect = func() {
			attempt.Fail(errors.New("HORUS control generation invalidated"))
		}
		readyState := readyState{attempt, conn}

		manager.mu.Lock()
		select {
		case <-attempt.Done():
			manager.mu.Unlock()
			return
		default:
		}
		generationConn = conn
		manager.readyState = &readyState""")
    replace_once(p, """			for _, handler := range subscribedHandlers {
				notifyReadyHandler(handler, readyState)
			}
		}()""", """		for _, handler := range subscribedHandlers {
			notifyReadyHandler(handler, readyState)
		}""")
    replace_once(p, """		once.Do(func() {
			manager.BabyStateManager.Update""", """		once.Do(func() {
			clearGeneration()
			log.Warn().Msg("HORUS relay: control WebSocket disconnected")
			manager.BabyStateManager.Update""")
    replace_once(p, """		readyState := manager.readyState
		manager.mu.RUnlock()

		go readyState.Connection.handleMessage(m)""", """		conn := generationConn
		manager.mu.RUnlock()
		if conn != nil {
			go conn.handleMessage(m)
		}""")
    replace_once(p, """	<-attempt.Done()

	if socket.IsConnected {""", """	<-attempt.Done()
	clearGeneration()
	manager.BabyStateManager.Update(manager.BabyUID, *baby.NewState().SetWebsocketAlive(false))

	if socket.IsConnected {""")
    # Transient token renewal errors should not kill the whole relay.
    p = "pkg/client/rest.go"
    replace_once(p, 'log.Fatal().Err(clientErr).Msg("Unable to renew session")', 'return errors.New("Nanit token renewal network error")')
    replace_once(p, 'log.Fatal().Int("code", r.StatusCode).Msg("Server responded with an error")', 'return fmt.Errorf("Nanit token renewal HTTP %d", r.StatusCode)')
    pth = Path(p)
    raw = pth.read_text()
    start = raw.index("func (c *NanitClient) RenewSession() error {")
    end = raw.index("func (c *NanitClient) Login()", start)
    part = raw[start:end]
    old = 'log.Fatal().Err(jsonErr).Msg("Unable to decode response")'
    if part.count(old) != 1:
        raise RuntimeError("Pinned renewal decoder mismatch")
    part = part.replace(old, 'return errors.New("Nanit token renewal invalid response")')
    old = 'c.SessionStore.Session.AuthToken = authResponse.AccessToken'
    if part.count(old) != 1:
        raise RuntimeError("Pinned renewal token mismatch")
    part = part.replace(old, 'if authResponse.AccessToken == "" || authResponse.RefreshToken == "" { return errors.New("Nanit token renewal incomplete response") }\n\t'+old)
    pth.write_text(raw[:start]+part+raw[end:])

if __name__ == "__main__":
    main()
