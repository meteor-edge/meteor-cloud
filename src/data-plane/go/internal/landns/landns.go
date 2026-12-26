// Package landns is an authoritative DNS server for the devices' LAN lookup
// names: <public id>.<zone> answers with the device's private LAN address, so a
// sensor on the same network (a Shelly, an ESP module) finds its gateway by a
// name that never changes, through the site's ordinary DNS. The operator
// delegates the zone to this server with an NS record.
//
// The control plane is the source (GET /internal/data-plane/lan-names): it
// publishes only private IPv4 addresses of enrolled devices seen lately. The
// server keeps the last snapshot while the control plane is unreachable.
package landns

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/netip"
	"strings"
	"sync/atomic"
	"time"

	"golang.org/x/net/dns/dnsmessage"
)

// Snapshot mirrors the control-plane response.
type Snapshot struct {
	Version string   `json:"version"`
	Zone    string   `json:"zone"`
	Records []Record `json:"records"`
}

// Record is one device's name and address.
type Record struct {
	PublicID string `json:"public_id"`
	IPv4     string `json:"ipv4"`
}

type zone struct {
	version string
	name    string // lower case, no trailing dot; "" answers nothing
	hosts   map[string][4]byte
}

// Server answers DNS questions from the loaded snapshot.
type Server struct {
	// NS are the zone's name servers (host names), for the SOA and NS answers.
	NS []string
	// TTL of the A answers; short, the address follows DHCP.
	TTL uint32
	// Limit caps questions per source network; nil answers all.
	Limit *Limiter
	// MaxTCP caps open TCP connections (0: 256).
	MaxTCP int
	// MaxStale is how long the snapshot is served without word from the control
	// plane: an address withdrawn meanwhile may be another machine's. 0: forever.
	MaxStale time.Duration
	cur      atomic.Pointer[zone]
	// confirmed is when the control plane last said the snapshot is current (Unix nanoseconds).
	confirmed atomic.Int64
}

// Load replaces the snapshot. Records with an unusable ID or address are dropped.
func (s *Server) Load(snap *Snapshot) {
	z := &zone{version: snap.Version, name: normal(snap.Zone), hosts: make(map[string][4]byte, len(snap.Records))}
	for _, r := range snap.Records {
		addr, err := netip.ParseAddr(r.IPv4)
		id := strings.ToLower(r.PublicID)
		if err != nil || !addr.Is4() || !addr.IsPrivate() && !cgnat.Contains(addr) || !label(id) {
			continue
		}
		z.hosts[id] = addr.As4()
	}
	s.cur.Store(z)
	s.confirm()
}

func (s *Server) confirm() { s.confirmed.Store(time.Now().UnixNano()) }

func (s *Server) stale() bool {
	return s.MaxStale > 0 && time.Since(time.Unix(0, s.confirmed.Load())) > s.MaxStale
}

var cgnat = netip.MustParsePrefix("100.64.0.0/10")

// Version is the loaded snapshot version, or "".
func (s *Server) Version() string {
	if z := s.cur.Load(); z != nil {
		return z.version
	}
	return ""
}

// Ready reports whether a snapshot is loaded and not too old to serve.
func (s *Server) Ready() error {
	if s.cur.Load() == nil {
		return errors.New("no LAN names loaded yet")
	}
	if s.stale() {
		return fmt.Errorf("no answer from the control plane for %s; not serving old addresses", s.MaxStale)
	}
	return nil
}

// Len is the number of names.
func (s *Server) Len() int {
	if z := s.cur.Load(); z != nil {
		return len(z.hosts)
	}
	return 0
}

// Answer builds the reply to one DNS message, or nil when it should be dropped
// (unparsable, or itself a response).
func (s *Server) Answer(packet []byte) []byte {
	var p dnsmessage.Parser
	h, err := p.Start(packet)
	if err != nil || h.Response {
		return nil
	}
	q, err := p.Question()
	if err != nil {
		return reply(h, nil, dnsmessage.RCodeFormatError, false)
	}
	if h.OpCode != 0 {
		return reply(h, &q, dnsmessage.RCodeNotImplemented, false)
	}
	z := s.cur.Load()
	asked := normal(q.Name.String())
	if z == nil || z.name == "" || q.Class != dnsmessage.ClassINET {
		return reply(h, &q, dnsmessage.RCodeRefused, false)
	}
	if s.stale() {
		return reply(h, &q, dnsmessage.RCodeServerFailure, false)
	}
	b := builder(h, &q, dnsmessage.RCodeSuccess, true)
	switch {
	case asked == z.name:
		switch q.Type {
		case dnsmessage.TypeSOA:
			s.soa(b, z, true)
		case dnsmessage.TypeNS:
			s.ns(b, z)
		default:
			s.soa(b, z, false)
		}
	case strings.HasSuffix(asked, "."+z.name):
		id := strings.TrimSuffix(asked, "."+z.name)
		ip, ok := z.hosts[id]
		if !ok {
			b = builder(h, &q, dnsmessage.RCodeNameError, true)
			s.soa(b, z, false)
			break
		}
		if q.Type == dnsmessage.TypeA || q.Type == dnsmessage.TypeALL {
			_ = b.StartAnswers()
			_ = b.AResource(dnsmessage.ResourceHeader{Name: q.Name, Class: dnsmessage.ClassINET, TTL: s.TTL}, dnsmessage.AResource{A: ip})
		} else {
			s.soa(b, z, false) // the name exists, without that type (NODATA)
		}
	default:
		return reply(h, &q, dnsmessage.RCodeRefused, false)
	}
	out, err := b.Finish()
	if err != nil {
		return reply(h, &q, dnsmessage.RCodeServerFailure, false)
	}
	return out
}

// soa adds the zone's SOA, as the answer or (for negative answers) in authority.
func (s *Server) soa(b *dnsmessage.Builder, z *zone, answer bool) {
	if answer {
		_ = b.StartAnswers()
	} else {
		_ = b.StartAuthorities()
	}
	ns := "ns." + z.name
	if len(s.NS) > 0 {
		ns = normal(s.NS[0])
	}
	zoneName, err1 := dnsmessage.NewName(z.name + ".")
	nsName, err2 := dnsmessage.NewName(ns + ".")
	mbox, err3 := dnsmessage.NewName("hostmaster." + z.name + ".")
	if err1 != nil || err2 != nil || err3 != nil {
		return
	}
	// The serial only has to grow when records change; the clock does.
	_ = b.SOAResource(dnsmessage.ResourceHeader{Name: zoneName, Class: dnsmessage.ClassINET, TTL: s.TTL},
		dnsmessage.SOAResource{NS: nsName, MBox: mbox, Serial: uint32(time.Now().Unix()), Refresh: 3600, Retry: 600, Expire: 86400, MinTTL: s.TTL})
}

func (s *Server) ns(b *dnsmessage.Builder, z *zone) {
	_ = b.StartAnswers()
	zoneName, err := dnsmessage.NewName(z.name + ".")
	if err != nil {
		return
	}
	for _, n := range s.NS {
		name, err := dnsmessage.NewName(normal(n) + ".")
		if err != nil {
			continue
		}
		_ = b.NSResource(dnsmessage.ResourceHeader{Name: zoneName, Class: dnsmessage.ClassINET, TTL: 3600}, dnsmessage.NSResource{NS: name})
	}
}

func builder(h dnsmessage.Header, q *dnsmessage.Question, rcode dnsmessage.RCode, authoritative bool) *dnsmessage.Builder {
	b := dnsmessage.NewBuilder(make([]byte, 0, 512), dnsmessage.Header{
		ID: h.ID, Response: true, OpCode: h.OpCode, Authoritative: authoritative,
		RecursionDesired: h.RecursionDesired, RCode: rcode,
	})
	b.EnableCompression()
	if q != nil {
		_ = b.StartQuestions()
		_ = b.Question(*q)
	}
	return &b
}

func reply(h dnsmessage.Header, q *dnsmessage.Question, rcode dnsmessage.RCode, authoritative bool) []byte {
	out, err := builder(h, q, rcode, authoritative).Finish()
	if err != nil {
		return nil
	}
	return out
}

func normal(name string) string {
	return strings.ToLower(strings.TrimSuffix(strings.TrimSpace(name), "."))
}

// label accepts one DNS label of lower-case letters and digits (public IDs).
func label(s string) bool {
	if s == "" || len(s) > 63 {
		return false
	}
	for _, r := range s {
		if (r < 'a' || r > 'z') && (r < '0' || r > '9') {
			return false
		}
	}
	return true
}

// Source fetches a snapshot; (nil, nil) means the known version is still current.
type Source interface {
	Fetch(ctx context.Context, knownVersion string) (*Snapshot, error)
}

// HTTPSource reads the control-plane endpoint.
type HTTPSource struct {
	URL    string
	Token  string
	Client *http.Client
}

// Fetch implements Source.
func (h *HTTPSource) Fetch(ctx context.Context, knownVersion string) (*Snapshot, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(h.URL, "/")+"/internal/data-plane/lan-names", nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("X-Data-Plane-Internal-Token", h.Token)
	if knownVersion != "" {
		req.Header.Set("If-None-Match", `"`+knownVersion+`"`)
	}
	client := h.Client
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotModified {
		return nil, nil
	}
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
		return nil, fmt.Errorf("lan-names endpoint returned HTTP %d", resp.StatusCode)
	}
	var s Snapshot
	if err := json.NewDecoder(io.LimitReader(resp.Body, 256<<20)).Decode(&s); err != nil {
		return nil, fmt.Errorf("decode lan names: %w", err)
	}
	return &s, nil
}

// Sync refreshes srv from src every interval until ctx ends, keeping the last
// snapshot when a refresh fails (for Server.MaxStale).
func Sync(ctx context.Context, srv *Server, src Source, interval time.Duration, log *slog.Logger) {
	for {
		wait := interval
		cctx, cancel := context.WithTimeout(ctx, 30*time.Second)
		snap, err := src.Fetch(cctx, srv.Version())
		cancel()
		switch {
		case err != nil:
			log.Warn("lan names refresh failed; serving the last snapshot", "error", err.Error())
			wait = min(wait, 5*time.Second)
		case snap != nil:
			srv.Load(snap)
			log.Info("lan names loaded", "zone", snap.Zone, "names", srv.Len())
		default:
			srv.confirm()
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}
