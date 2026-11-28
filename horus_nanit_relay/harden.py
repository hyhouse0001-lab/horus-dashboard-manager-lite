"""Apply narrow fail-closed access restrictions to the pinned receiver."""
from pathlib import Path

def replace_once(path, old, new):
    p = Path(path)
    src = p.read_text()
    if src.count(old) != 1:
        raise RuntimeError("Pinned source mismatch: " + path)
    p.write_text(src.replace(old, new))

def main():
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
    replace_once("pkg/session/session.go", "os.O_RDWR|os.O_CREATE, 0644", "os.O_RDWR|os.O_CREATE|os.O_TRUNC, 0600")

if __name__ == "__main__":
    main()
