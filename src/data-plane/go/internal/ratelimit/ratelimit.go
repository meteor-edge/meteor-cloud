// Package ratelimit limits how many messages an application instance and an
// organization may send to the data plane, over every ingress path (HTTP and
// MQTT) with one set of buckets, so switching transport does not double a limit.
package ratelimit

import (
	"math"
	"sync"
	"time"

	"meteorcloud/dataplane/internal/identity"
)

// Scope says which limit refused a message.
type Scope string

const (
	ScopeNone         Scope = ""
	ScopeInstance     Scope = "instance"     // one application on one device, or its cloud instances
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

// bucket is a token bucket that may go into debt: a batch larger than the bucket
// passes from a full bucket, and the bucket then stays empty until the whole
// batch has been paid for at the bucket's rate. So the public batch size always
// works, and a large batch never buys more than the rate.
type bucket struct {
	rate   float64
	burst  float64
	tokens float64
	last   time.Time
	seen   time.Time
}

func (b *bucket) refill(now time.Time) {
	if dt := now.Sub(b.last).Seconds(); dt > 0 {
		b.tokens = math.Min(b.burst, b.tokens+dt*b.rate)
	}
	b.last = now
}

// New creates a limiter.
func New(cfg Config) *Limiter {
	return &Limiter{cfg: cfg, now: time.Now, buckets: map[string]*bucket{}}
}

// SetClock replaces the time source (tests).
func (l *Limiter) SetClock(now func() time.Time) { l.now = now }

// InstanceKey names the bucket of one application instance: the application on
// a device, whatever credential or transport it uses. Cloud-hosted instances of
// an application (no device) share one bucket, because the MQTT path cannot
// tell their credentials apart.
func InstanceKey(id *identity.Identity) string {
	if id.DeviceID != "" {
		return "d/" + id.ApplicationID + "/" + id.DeviceID
	}
	return "a/" + id.ApplicationID + "/cloud"
}

func burstOf(perSec float64, burst int) float64 {
	if burst < 1 {
		return math.Max(1, math.Floor(perSec))
	}
	return float64(burst)
}

// Allow charges n messages; spent is what this request already paid (the
// request itself), so that a batch larger than the bucket passes from a full
// bucket and leaves it in debt. Nothing is charged when a message is refused.
func (l *Limiter) Allow(id *identity.Identity, n, spent int) (bool, Scope) {
	if l == nil || n <= 0 {
		return true, ScopeNone
	}
	now := l.now()
	perSec, burst := l.cfg.PerSecond, l.cfg.Burst
	if id.RateLimitPerSec > 0 {
		perSec, burst = id.RateLimitPerSec, id.RateLimitBurst
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	var inst, org *bucket
	if perSec > 0 {
		inst = l.bucket("i/"+InstanceKey(id), perSec, burstOf(perSec, burst), now)
		if !inst.can(n, spent) {
			return false, ScopeInstance
		}
	}
	if l.cfg.OrgPerSecond > 0 {
		org = l.bucket("o/"+id.OrganizationID, l.cfg.OrgPerSecond, burstOf(l.cfg.OrgPerSecond, l.cfg.OrgBurst), now)
		if !org.can(n, spent) {
			return false, ScopeOrganization
		}
	}
	for _, b := range []*bucket{inst, org} {
		if b != nil {
			b.tokens -= float64(n)
		}
	}
	return true, ScopeNone
}

// can reports whether n messages may pass: enough tokens, or a full bucket for
// a batch larger than it (counting what the request already spent).
func (b *bucket) can(n, spent int) bool {
	need := math.Min(float64(n), b.burst-float64(spent))
	return need <= 0 || b.tokens >= need
}

// bucket returns the bucket for key, refilled to now. Callers hold l.mu.
func (l *Limiter) bucket(key string, perSec, burst float64, now time.Time) *bucket {
	b, ok := l.buckets[key]
	if !ok {
		b = &bucket{rate: perSec, burst: burst, tokens: burst, last: now, seen: now}
		l.buckets[key] = b
		if len(l.buckets) > maxBuckets {
			for k, e := range l.buckets {
				if now.Sub(e.seen) > idleAfter {
					delete(l.buckets, k)
				}
			}
		}
		return b
	}
	b.refill(now)
	if b.rate != perSec || b.burst != burst {
		// The application's limit changed in the policy.
		b.rate, b.burst = perSec, burst
		b.tokens = math.Min(b.tokens, burst)
	}
	b.seen = now
	return b
}
