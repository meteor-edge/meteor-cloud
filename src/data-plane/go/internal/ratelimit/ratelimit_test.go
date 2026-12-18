package ratelimit

import (
	"testing"
	"time"

	"meteorcloud/dataplane/internal/identity"
)

func clocked(cfg Config) (*Limiter, *time.Time) {
	now := time.Date(2026, 12, 18, 12, 0, 0, 0, time.UTC)
	l := New(cfg)
	l.SetClock(func() time.Time { return now })
	return l, &now
}

func count(l *Limiter, id *identity.Identity, tries int) int {
	n := 0
	for i := 0; i < tries; i++ {
		if ok, _ := l.Allow(id, 1, 0); ok {
			n++
		}
	}
	return n
}

func TestDefaultLimitPerInstance(t *testing.T) {
	l, now := clocked(Config{PerSecond: 1, Burst: 3})
	a := &identity.Identity{OrganizationID: "o", ApplicationID: "app", DeviceID: "d1", CredentialID: "c1"}
	if got := count(l, a, 10); got != 3 {
		t.Fatalf("burst: %d", got)
	}
	// The same app on the same device with another credential shares the bucket.
	if ok, scope := l.Allow(&identity.Identity{OrganizationID: "o", ApplicationID: "app", DeviceID: "d1", CredentialID: "c2"}, 1, 0); ok || scope != ScopeInstance {
		t.Fatalf("same instance, new credential: %v %q", ok, scope)
	}
	// Another device is another instance.
	if got := count(l, &identity.Identity{OrganizationID: "o", ApplicationID: "app", DeviceID: "d2"}, 10); got != 3 {
		t.Fatalf("other device: %d", got)
	}
	*now = now.Add(2 * time.Second)
	if got := count(l, a, 10); got != 2 {
		t.Fatalf("refill: %d", got)
	}
}

func TestApplicationLimitReplacesDefaultAndFollowsPolicy(t *testing.T) {
	l, now := clocked(Config{PerSecond: 1, Burst: 2})
	id := &identity.Identity{OrganizationID: "o", ApplicationID: "fast", CredentialID: "c", RateLimitPerSec: 100, RateLimitBurst: 20}
	if got := count(l, id, 50); got != 20 {
		t.Fatalf("own limit: %d", got)
	}
	// Lowered in the policy: the same bucket takes the new size.
	*now = now.Add(time.Hour)
	id2 := *id
	id2.RateLimitPerSec, id2.RateLimitBurst = 1, 5
	if got := count(l, &id2, 50); got != 5 {
		t.Fatalf("lowered: %d", got)
	}
	l2, _ := clocked(Config{})
	// No default and no own limit: unlimited.
	if got := count(l2, &identity.Identity{OrganizationID: "o", ApplicationID: "x", CredentialID: "y"}, 500); got != 500 {
		t.Fatalf("unlimited: %d", got)
	}
	var nilLimiter *Limiter
	if ok, _ := nilLimiter.Allow(id, 1, 0); !ok {
		t.Fatal("a nil limiter allows everything")
	}
}

func TestOrganizationCeilingDoesNotSpendInstanceTokens(t *testing.T) {
	l, now := clocked(Config{PerSecond: 10, Burst: 10, OrgPerSecond: 1, OrgBurst: 4})
	a := &identity.Identity{OrganizationID: "o", ApplicationID: "a", DeviceID: "d"}
	b := &identity.Identity{OrganizationID: "o", ApplicationID: "b", DeviceID: "d"}
	if got := count(l, a, 3); got != 3 {
		t.Fatalf("a: %d", got)
	}
	if ok, _ := l.Allow(b, 1, 0); !ok {
		t.Fatal("b gets the last org token")
	}
	ok, scope := l.Allow(b, 1, 0)
	if ok || scope != ScopeOrganization {
		t.Fatalf("org ceiling: %v %q", ok, scope)
	}
	// Another organization is not affected.
	if ok, _ := l.Allow(&identity.Identity{OrganizationID: "p", ApplicationID: "a", DeviceID: "d"}, 1, 0); !ok {
		t.Fatal("other org")
	}
	// Refused messages did not spend b's own tokens: after the org refills, b still has 9.
	*now = now.Add(time.Hour)
	l.cfg.OrgPerSecond, l.cfg.OrgBurst = 0, 0
	if got := count(l, b, 20); got != 10 {
		t.Fatalf("b's bucket must be full again, and only one token was spent earlier: %d", got)
	}
}

func TestBatchLargerThanBucketTakesTheWholeBucket(t *testing.T) {
	l, _ := clocked(Config{PerSecond: 1, Burst: 5})
	id := &identity.Identity{OrganizationID: "o", ApplicationID: "a", CredentialID: "c"}
	if ok, _ := l.Allow(id, 1, 0); !ok {
		t.Fatal("request")
	}
	if ok, _ := l.Allow(id, 99, 1); !ok {
		t.Fatal("a batch as large as the bucket fits into a full bucket")
	}
	if ok, _ := l.Allow(id, 1, 0); ok {
		t.Fatal("the bucket is empty now")
	}
}
