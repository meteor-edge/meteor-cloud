package localname

import (
	"context"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"golang.org/x/net/dns/dnsmessage"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/agenttest"
	"meteorcloud/meteorcli/internal/fakecp"
)

// TestModuleAnswersOnTheNetwork runs the module on this machine's first
// usable interface and asks it like a one-shot resolver does.
func TestModuleAnswersOnTheNetwork(t *testing.T) {
	var idx int
	var pfx netip.Prefix
	for i, a := range localInterfaces() {
		idx, pfx = i, a
		break
	}
	addr := pfx.Addr()
	if !pfx.IsValid() {
		t.Skip("no multicast-capable interface with IPv4 here")
	}
	// Stand-in for avahi: it holds 0.0.0.0:5353 first, like on Raspberry Pi OS.
	lc := net.ListenConfig{Control: func(_, _ string, c syscall.RawConn) error {
		return c.Control(func(fd uintptr) { _ = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_REUSEADDR, 1) })
	}}
	avahi, err := lc.ListenPacket(context.Background(), "udp4", "0.0.0.0:5353")
	if err != nil {
		t.Skipf("port 5353 is taken here: %v", err)
	}
	defer avahi.Close()

	d := agenttest.Deps(t, fakecp.New(t), nil, nil)
	token, _ := d.Identity.Token()
	if err := d.Identity.SetPublicID(token, "k7m2x"); err != nil {
		t.Fatal(err)
	}
	agenttest.Start(t, &Module{}, d)

	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: addr.AsSlice()})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	q := query(t, 77, "meteor-k7m2x.local.", dnsmessage.TypeA, dnsmessage.ClassINET)
	buf := make([]byte, 1500)
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		// One-shot resolvers ask the group from their own port and get a unicast answer.
		if _, err := conn.WriteToUDP(q, group); err != nil {
			t.Fatal(err)
		}
		_ = conn.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
		n, replyFrom, err := conn.ReadFromUDP(buf)
		if err != nil {
			continue // the module is still opening its socket
		}
		// From the interface's own address and port 5353, never from the group address.
		if got, _ := netip.AddrFromSlice(replyFrom.IP); got.Unmap() != addr || replyFrom.Port != Port {
			t.Fatalf("reply from %s", replyFrom)
		}
		m := parse(t, buf[:n])
		if m.ID != 77 || len(m.Answers) != 1 || netip.AddrFrom4(m.Answers[0].Body.(*dnsmessage.AResource).A) != addr {
			t.Fatalf("reply: %+v", m)
		}
		if h, _ := d.Health.Get(name); h.State != string(agent.StateRunning) {
			t.Fatalf("health: %+v", h)
		}
		// Unicast to this host's port 5353 still reaches avahi, not the agent.
		if _, err := conn.WriteToUDP([]byte("for avahi"), &net.UDPAddr{IP: addr.AsSlice(), Port: Port}); err != nil {
			t.Fatal(err)
		}
		_ = avahi.SetReadDeadline(time.Now().Add(2 * time.Second))
		for {
			n, _, err := avahi.ReadFrom(buf)
			if err != nil {
				t.Fatalf("avahi got no unicast: %v", err)
			}
			if string(buf[:n]) == "for avahi" {
				return
			}
		}
	}
	t.Fatalf("no answer on interface %d (%s)", idx, addr)
}

func TestModuleWaitsWithoutPublicIDAndWhenOff(t *testing.T) {
	d := agenttest.Deps(t, fakecp.New(t), nil, nil)
	if h, _ := wanted(d); h != "" {
		t.Fatalf("no public ID: wanted %q", h)
	}
	token, _ := d.Identity.Token()
	if err := d.Identity.SetPublicID(token, "k7m2x"); err != nil {
		t.Fatal(err)
	}
	if h, _ := wanted(d); h != "meteor-k7m2x.local" {
		t.Fatalf("wanted %q", h)
	}
	if err := os.MkdirAll(filepath.Dir(d.Paths.ConfigFile), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(d.Paths.ConfigFile, []byte(`{"version":1,"domain":"x","local_name":"off"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if h, why := wanted(d); h != "" || why == "" {
		t.Fatalf("off: wanted %q (%q)", h, why)
	}
}
