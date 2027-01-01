package landns

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/net/dns/dnsmessage"
)

func ask(t *testing.T, name string, typ dnsmessage.Type) []byte {
	t.Helper()
	b := dnsmessage.NewBuilder(nil, dnsmessage.Header{ID: 99, RecursionDesired: true})
	_ = b.StartQuestions()
	if err := b.Question(dnsmessage.Question{Name: dnsmessage.MustNewName(name), Type: typ, Class: dnsmessage.ClassINET}); err != nil {
		t.Fatal(err)
	}
	out, err := b.Finish()
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func unpack(t *testing.T, b []byte) dnsmessage.Message {
	t.Helper()
	var m dnsmessage.Message
	if err := m.Unpack(b); err != nil {
		t.Fatal(err)
	}
	return m
}

func server() *Server {
	s := &Server{NS: []string{"ns1.example.com"}, TTL: 60}
	s.Load(&Snapshot{Version: "v1", Zone: "LAN.example.com.", Records: []Record{
		{PublicID: "k7m2x", IPv4: "192.168.1.40"},
		{PublicID: "pub42", IPv4: "203.0.113.9"}, // never published
		{PublicID: "bad.id", IPv4: "10.0.0.1"},   // not one label
		{PublicID: "v6only", IPv4: "fd00::1"},
	}})
	return s
}

func TestAnswersTheDevicesLANAddress(t *testing.T) {
	m := unpack(t, server().Answer(ask(t, "K7m2X.lan.example.com.", dnsmessage.TypeA)))
	if m.ID != 99 || !m.Response || !m.Authoritative || m.RCode != dnsmessage.RCodeSuccess || len(m.Answers) != 1 {
		t.Fatalf("reply: %+v", m)
	}
	// The question comes back as asked (resolvers randomize the case).
	if m.Questions[0].Name.String() != "K7m2X.lan.example.com." {
		t.Fatalf("question %s", m.Questions[0].Name)
	}
	if got := netip.AddrFrom4(m.Answers[0].Body.(*dnsmessage.AResource).A); got.String() != "192.168.1.40" || m.Answers[0].Header.TTL != 60 {
		t.Fatalf("answer %s ttl %d", got, m.Answers[0].Header.TTL)
	}
}

func TestNegativeAnswers(t *testing.T) {
	s := server()
	for name, want := range map[string]dnsmessage.RCode{
		"nope.lan.example.com.":    dnsmessage.RCodeNameError,
		"pub42.lan.example.com.":   dnsmessage.RCodeNameError, // public address dropped
		"v6only.lan.example.com.":  dnsmessage.RCodeNameError,
		"a.k7m2x.lan.example.com.": dnsmessage.RCodeNameError,
		"example.org.":             dnsmessage.RCodeRefused, // not our zone: no open resolver
		"xlan.example.com.":        dnsmessage.RCodeRefused,
	} {
		m := unpack(t, s.Answer(ask(t, name, dnsmessage.TypeA)))
		if m.RCode != want || len(m.Answers) != 0 {
			t.Errorf("%s: rcode %v, answers %d", name, m.RCode, len(m.Answers))
		}
		if want == dnsmessage.RCodeNameError && (len(m.Authorities) != 1 || m.Authorities[0].Header.Type != dnsmessage.TypeSOA) {
			t.Errorf("%s: NXDOMAIN without SOA", name)
		}
	}
	// AAAA for a known name: NODATA (no error, SOA in authority).
	m := unpack(t, s.Answer(ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeAAAA)))
	if m.RCode != dnsmessage.RCodeSuccess || len(m.Answers) != 0 || len(m.Authorities) != 1 {
		t.Fatalf("AAAA: %+v", m)
	}
}

func TestZoneApexAnswersSOAAndNS(t *testing.T) {
	s := server()
	soa := unpack(t, s.Answer(ask(t, "lan.example.com.", dnsmessage.TypeSOA)))
	if len(soa.Answers) != 1 || soa.Answers[0].Body.(*dnsmessage.SOAResource).NS.String() != "ns1.example.com." {
		t.Fatalf("SOA: %+v", soa)
	}
	ns := unpack(t, s.Answer(ask(t, "lan.example.com.", dnsmessage.TypeNS)))
	if len(ns.Answers) != 1 || ns.Answers[0].Body.(*dnsmessage.NSResource).NS.String() != "ns1.example.com." {
		t.Fatalf("NS: %+v", ns)
	}
}

func TestNothingLoadedOrZoneOffRefuses(t *testing.T) {
	s := &Server{TTL: 60}
	if m := unpack(t, s.Answer(ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA))); m.RCode != dnsmessage.RCodeRefused {
		t.Fatalf("empty: %v", m.RCode)
	}
	s.Load(&Snapshot{Version: "v0", Zone: ""})
	if m := unpack(t, s.Answer(ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA))); m.RCode != dnsmessage.RCodeRefused {
		t.Fatalf("zone off: %v", m.RCode)
	}
	if s.Answer([]byte{0, 1}) != nil {
		t.Fatal("garbage got a reply")
	}
}

type sourceFunc func() (*Snapshot, error)

func (f sourceFunc) Fetch(context.Context, string) (*Snapshot, error) { return f() }

func TestStopsServingAnUnconfirmedSnapshot(t *testing.T) {
	s := server()
	s.MaxStale = time.Hour
	question := ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA)
	s.confirmed.Store(time.Now().Add(-2 * time.Hour).UnixNano())
	if m := unpack(t, s.Answer(question)); m.RCode != dnsmessage.RCodeServerFailure || len(m.Answers) != 0 || s.Ready() == nil {
		t.Fatalf("old snapshot served: %+v, ready %v", m, s.Ready())
	}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	sync := func(f sourceFunc) {
		ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
		defer cancel()
		Sync(ctx, s, f, time.Hour, log)
	}
	sync(func() (*Snapshot, error) { return nil, errors.New("down") })
	if s.Ready() == nil {
		t.Fatal("a failed refresh confirmed the snapshot")
	}
	sync(func() (*Snapshot, error) { return nil, nil }) // still current
	if m := unpack(t, s.Answer(question)); len(m.Answers) != 1 || s.Ready() != nil {
		t.Fatalf("confirmed snapshot not served: %+v", m)
	}
}

func TestServesOverUDPAndTCPFromTheControlPlane(t *testing.T) {
	var calls atomic.Int32
	cp := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.URL.Path != "/internal/data-plane/lan-names" || r.Header.Get("X-Data-Plane-Internal-Token") != "tok" {
			http.Error(w, "no", http.StatusUnauthorized)
			return
		}
		if r.Header.Get("If-None-Match") == `"v1"` {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		_, _ = w.Write([]byte(`{"version":"v1","zone":"lan.example.com","records":[{"public_id":"k7m2x","ipv4":"10.1.2.3"}]}`))
	}))
	defer cp.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	s := &Server{TTL: 30}
	go Sync(ctx, s, &HTTPSource{URL: cp.URL, Token: "tok"}, 20*time.Millisecond, log)

	pc, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go func() { _ = s.ServeUDP(ctx, pc, log) }()
	go func() { _ = s.ServeTCP(ctx, l, log) }()

	deadline := time.Now().Add(5 * time.Second)
	for s.Ready() != nil {
		if time.Now().After(deadline) {
			t.Fatal("snapshot never loaded")
		}
		time.Sleep(10 * time.Millisecond)
	}
	time.Sleep(100 * time.Millisecond) // a few 304 refreshes
	if s.Version() != "v1" || calls.Load() < 2 {
		t.Fatalf("version %q after %d calls", s.Version(), calls.Load())
	}

	c, err := net.Dial("udp", pc.LocalAddr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	_, _ = c.Write(ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA))
	_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
	buf := make([]byte, 1500)
	n, err := c.Read(buf)
	if err != nil {
		t.Fatal(err)
	}
	if m := unpack(t, buf[:n]); len(m.Answers) != 1 {
		t.Fatalf("udp: %+v", m)
	}

	tc, err := net.Dial("tcp", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer tc.Close()
	q := ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA)
	_, _ = tc.Write(append(binary.BigEndian.AppendUint16(nil, uint16(len(q))), q...))
	_ = tc.SetReadDeadline(time.Now().Add(2 * time.Second))
	var size [2]byte
	if _, err := io.ReadFull(tc, size[:]); err != nil {
		t.Fatal(err)
	}
	msg := make([]byte, binary.BigEndian.Uint16(size[:]))
	if _, err := io.ReadFull(tc, msg); err != nil {
		t.Fatal(err)
	}
	m := unpack(t, msg)
	if len(m.Answers) != 1 || netip.AddrFrom4(m.Answers[0].Body.(*dnsmessage.AResource).A).String() != "10.1.2.3" {
		t.Fatalf("tcp: %+v", m)
	}
}

func TestStoppingClosesOpenTCPConnections(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- server().ServeTCP(ctx, l, slog.New(slog.DiscardHandler)) }()
	c, err := net.Dial("tcp", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	q := ask(t, "k7m2x.lan.example.com.", dnsmessage.TypeA)
	_, _ = c.Write(append(binary.BigEndian.AppendUint16(nil, uint16(len(q))), q...))
	_ = c.SetReadDeadline(time.Now().Add(5 * time.Second))
	if _, err := io.ReadFull(c, make([]byte, 2)); err != nil { // accepted and answered
		t.Fatal(err)
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second): // less than tcpIdle
		t.Fatal("still waiting for an open connection")
	}
}

func TestLongUDPAnswersAreTruncated(t *testing.T) {
	part := func(c string, n int) string { return strings.Repeat(c, n) }
	zone := part("a", 63) + "." + part("b", 63) + "." + part("c", 63) + "." + part("d", 44)
	s := &Server{NS: []string{part("e", 63) + "." + part("f", 63) + "." + part("g", 63) + "." + part("h", 32) + ".example.net"}, TTL: 60}
	s.Load(&Snapshot{Version: "v1", Zone: zone})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	pc, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go func() { _ = s.ServeUDP(ctx, pc, slog.New(slog.DiscardHandler)) }()
	c, err := net.Dial("udp", pc.LocalAddr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	q := ask(t, "k7m2x."+zone+".", dnsmessage.TypeA)
	if full := s.Answer(q); len(full) <= maxUDP {
		t.Fatalf("the full answer has only %d bytes", len(full))
	}
	_, _ = c.Write(q)
	_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
	buf := make([]byte, 1500)
	n, err := c.Read(buf)
	if err != nil {
		t.Fatal(err)
	}
	m := unpack(t, buf[:n])
	if n > maxUDP || !m.Truncated || m.ID != 99 || m.RCode != dnsmessage.RCodeNameError || len(m.Questions) != 1 || len(m.Authorities) != 0 {
		t.Fatalf("%d bytes: %+v", n, m)
	}
}

func TestLimiterCapsEachSourceNetwork(t *testing.T) {
	now := time.Unix(1000, 0)
	l := &Limiter{PerSecond: 1, Burst: 2, MaxSources: 2, now: func() time.Time { return now }}
	a := &net.UDPAddr{IP: net.ParseIP("198.51.100.7")}
	sameNet := &net.UDPAddr{IP: net.ParseIP("198.51.100.200")}
	other := &net.UDPAddr{IP: net.ParseIP("203.0.113.1")}
	if !l.Allow(a) || !l.Allow(sameNet) || l.Allow(a) {
		t.Fatal("a /24 shares one bucket of 2")
	}
	if !l.Allow(other) {
		t.Fatal("another network has its own bucket")
	}
	now = now.Add(time.Second)
	if !l.Allow(a) {
		t.Fatal("refilled after a second")
	}
	var none *Limiter
	if !none.Allow(a) {
		t.Fatal("nil limiter allows")
	}
}
