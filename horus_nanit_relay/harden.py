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
    p = "pkg/rtmpserver/server.go"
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

if __name__ == "__main__":
    main()
