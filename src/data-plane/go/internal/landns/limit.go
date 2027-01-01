package landns

import (
	"net"
	"net/netip"
	"sync"
	"time"

	"golang.org/x/time/rate"
)

// Limiter caps answers per source network (/24 for IPv4, /56 for IPv6), so
// nobody can walk through every public ID quickly. Resolvers cache answers, so
// a site's normal lookups stay far below it.
type Limiter struct {
	PerSecond float64
	Burst     int
	// MaxSources bounds memory; past it, new sources share one bucket.
	MaxSources int

	mu      sync.Mutex
	buckets map[netip.Prefix]*source
	shared  *rate.Limiter
	swept   time.Time
	now     func() time.Time
}

type source struct {
	lim  *rate.Limiter
	seen time.Time
}

// idleFor drops buckets of sources that stopped asking.
const idleFor = 2 * time.Minute

// Allow reports whether a question from addr may be answered. A nil Limiter allows all.
func (l *Limiter) Allow(addr net.Addr) bool {
	if l == nil || l.PerSecond <= 0 {
		return true
	}
	key, ok := network(addr)
	if !ok {
		return true
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	now := time.Now()
	if l.now != nil {
		now = l.now()
	}
	if l.buckets == nil {
		l.buckets = map[netip.Prefix]*source{}
		l.shared = rate.NewLimiter(rate.Limit(l.PerSecond), l.Burst)
	}
	if now.Sub(l.swept) > idleFor {
		for k, s := range l.buckets {
			if now.Sub(s.seen) > idleFor {
				delete(l.buckets, k)
			}
		}
		l.swept = now
	}
	s, ok := l.buckets[key]
	if !ok {
		if l.MaxSources > 0 && len(l.buckets) >= l.MaxSources {
			return l.shared.AllowN(now, 1)
		}
		s = &source{lim: rate.NewLimiter(rate.Limit(l.PerSecond), l.Burst)}
		l.buckets[key] = s
	}
	s.seen = now
	return s.lim.AllowN(now, 1)
}

func network(addr net.Addr) (netip.Prefix, bool) {
	var ip net.IP
	switch a := addr.(type) {
	case *net.UDPAddr:
		ip = a.IP
	case *net.TCPAddr:
		ip = a.IP
	default:
		return netip.Prefix{}, false
	}
	ap, ok := netip.AddrFromSlice(ip)
	if !ok {
		return netip.Prefix{}, false
	}
	ap = ap.Unmap()
	bits := 56
	if ap.Is4() {
		bits = 24
	}
	p, err := ap.Prefix(bits)
	return p, err == nil
}
