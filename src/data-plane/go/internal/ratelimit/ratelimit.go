// Package ratelimit limits how many messages an application instance and an
// organization may send to the data plane, over every ingress path (HTTP and
// MQTT) with one set of buckets, so switching transport does not double a limit.
package ratelimit

import (
	"sync"
	"time"

	"golang.org/x/time/rate"

	"meteorcloud/dataplane/internal/identity"
)

// Scope says which limit refused a message.
type Scope string

const (
	ScopeNone         Scope = ""
	ScopeInstance     Scope = "instance"     // one application on one device, or one cloud credential
	ScopeOrganization Scope = "organization" // every application of the organization together
)

// Config holds the installation defaults. An application's own limit (from the
// policy snapshot) replaces PerSecond and Burst for its instances.
type Config struct {
	PerSecond    float64 // per instance; <= 0 means no default limit
	Burst        int     // per instance; < 1 means PerSecond
	OrgPerSecond float64 // per organization; <= 0 means no ceiling
	OrgBurst     int     // per organization; < 1 means OrgPerSecond
}

// maxBuckets bounds memory: past it, buckets idle for idleAfter are forgotten.
const (
	maxBuckets = 50000
	idleAfter  = 10 * time.Minute
)

// Limiter is safe for concurrent use.
type Limiter struct {
	cfg     Config
	now     func() time.Time
	mu      sync.Mutex
	buckets map[string]*bucket
}

type bucket struct {
	lim  *rate.Limiter
	seen time.Time
}

// New creates a limiter.
func New(cfg Config) *Limiter {
	return &Limiter{cfg: cfg, now: time.Now, buckets: map[string]*bucket{}}
}

// SetClock replaces the time source (tests).
func (l *Limiter) SetClock(now func() time.Time) { l.now = now }

// InstanceKey names the bucket of one application instance: the application on
// a device, whatever credential or transport it uses, else the credential.
func InstanceKey(id *identity.Identity) string {
	if id.DeviceID != "" {
		return "d/" + id.ApplicationID + "/" + id.DeviceID
	}
	if id.CredentialID != "" {
		return "c/" + id.CredentialID
	}
	return "a/" + id.ApplicationID
}

// Allow charges n messages. spent is what this request already paid, so that a
// batch as large as the bucket fits into a full bucket. Nothing is charged when a
// message is refused.
func (l *Limiter) Allow(id *identity.Identity, n, spent int) (bool, Scope) {
	if l == nil || n <= 0 {
		return true, ScopeNone
	}
	now := l.now()
	perSec, burst := l.cfg.PerSecond, l.cfg.Burst
	if id.RateLimitPerSec > 0 {
		perSec, burst = id.RateLimitPerSec, id.RateLimitBurst
	}
	var reserved *rate.Reservation
	if perSec > 0 {
		r, ok := l.reserve("i/"+InstanceKey(id), perSec, burst, n, spent, now)
		if !ok {
			return false, ScopeInstance
		}
		reserved = r
	}
	if l.cfg.OrgPerSecond > 0 {
		if _, ok := l.reserve("o/"+id.OrganizationID, l.cfg.OrgPerSecond, l.cfg.OrgBurst, n, spent, now); !ok {
			if reserved != nil {
				reserved.CancelAt(now)
			}
			return false, ScopeOrganization
		}
	}
	return true, ScopeNone
}

func (l *Limiter) reserve(key string, perSec float64, burst, n, spent int, now time.Time) (*rate.Reservation, bool) {
	if burst < 1 {
		burst = int(perSec)
		if burst < 1 {
			burst = 1
		}
	}
	l.mu.Lock()
	b, ok := l.buckets[key]
	if !ok {
		b = &bucket{lim: rate.NewLimiter(rate.Limit(perSec), burst)}
		l.buckets[key] = b
		if len(l.buckets) > maxBuckets {
			for k, e := range l.buckets {
				if now.Sub(e.seen) > idleAfter {
					delete(l.buckets, k)
				}
			}
		}
	} else if b.lim.Limit() != rate.Limit(perSec) || b.lim.Burst() != burst {
		// The application's limit changed in the policy.
		b.lim.SetLimitAt(now, rate.Limit(perSec))
		b.lim.SetBurstAt(now, burst)
	}
	b.seen = now
	l.mu.Unlock()
	// A request larger than the bucket takes the whole bucket instead of failing forever.
	if max := b.lim.Burst() - spent; n > max {
		n = max
	}
	if n <= 0 {
		return nil, true
	}
	r := b.lim.ReserveN(now, n)
	if !r.OK() || r.DelayFrom(now) > 0 {
		r.CancelAt(now)
		return nil, false
	}
	return r, true
}
