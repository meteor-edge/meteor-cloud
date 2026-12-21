// Package outbound makes HTTP clients for connections to addresses a customer
// chose (webhooks, export buckets). They refuse private, loopback, link-local and
// other non-public addresses, checked on the resolved address when the
// connection is made (so DNS tricks do not help), unless the operator allows
// them, and they never follow redirects.
package outbound

import (
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"syscall"
	"time"
)

// Options configures a guarded client.
type Options struct {
	// AllowPrivate turns the guard off (self-hosted installs with an on-premises target).
	AllowPrivate bool
	// AllowCIDRs are non-public ranges that are allowed anyway, for example one storage subnet.
	AllowCIDRs []netip.Prefix
	// Setting names the operator switch in the refusal, for example "EXPORT_ALLOW_PRIVATE_ENDPOINTS".
	Setting string
	// What names the target in the refusal, for example "webhook" or "bucket".
	What string
	// DialTimeout bounds connecting (default 10 s); ResponseHeaderTimeout bounds waiting for an answer (default 1 min).
	DialTimeout           time.Duration
	ResponseHeaderTimeout time.Duration
	MaxIdleConnsPerHost   int
}

// Allowed reports whether a connection to ip may be made under o.
func (o Options) Allowed(ip netip.Addr) bool {
	if o.AllowPrivate || !Blocked(ip) {
		return true
	}
	ip = ip.Unmap().WithZone("")
	for _, p := range o.AllowCIDRs {
		if p.Contains(ip) {
			return true
		}
	}
	return false
}

// Dialer refuses addresses Allowed does not accept.
func (o Options) Dialer() *net.Dialer {
	timeout := o.DialTimeout
	if timeout <= 0 {
		timeout = 10 * time.Second
	}
	return &net.Dialer{Timeout: timeout, Control: func(_, address string, _ syscall.RawConn) error {
		host, _, err := net.SplitHostPort(address)
		if err != nil {
			return err
		}
		ip, err := netip.ParseAddr(host)
		if err != nil {
			return err
		}
		if !o.Allowed(ip) {
			what := o.What
			if what == "" {
				what = "target"
			}
			msg := fmt.Sprintf("%s address %s is not public", what, ip)
			if o.Setting != "" {
				msg += fmt.Sprintf(" (set %s=true to allow it)", o.Setting)
			}
			return &RefusedError{msg: msg}
		}
		return nil
	}}
}

// Client is an HTTP client that uses Dialer, no proxy, and no redirects.
func (o Options) Client() *http.Client {
	idle := o.MaxIdleConnsPerHost
	if idle <= 0 {
		idle = 4
	}
	// A target that accepts the connection and then never answers must not hang the caller.
	headerTimeout := o.ResponseHeaderTimeout
	if headerTimeout <= 0 {
		headerTimeout = time.Minute
	}
	return &http.Client{
		Transport: &http.Transport{DialContext: o.Dialer().DialContext, Proxy: nil, MaxIdleConnsPerHost: idle,
			IdleConnTimeout: 90 * time.Second, TLSHandshakeTimeout: 10 * time.Second,
			ResponseHeaderTimeout: headerTimeout},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

// RefusedError is a connection the guard refused.
type RefusedError struct{ msg string }

func (e *RefusedError) Error() string { return e.msg }

// IsRefused reports whether err (or what it wraps, as net/http does) is a refusal by the guard.
func IsRefused(err error) bool {
	return err != nil && strings.Contains(err.Error(), " is not public")
}

// ParseCIDRs reads a comma-separated list such as "10.20.0.0/16,192.168.5.10/32".
func ParseCIDRs(s string) ([]netip.Prefix, error) {
	var out []netip.Prefix
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		p, err := netip.ParsePrefix(part)
		if err != nil {
			return nil, fmt.Errorf("invalid CIDR %q: %w", part, err)
		}
		out = append(out, p.Masked())
	}
	return out, nil
}

// notPublic is what the netip predicates below do not cover: ranges that are not on the
// internet, and IPv6 ranges that carry an IPv4 address a gateway would unwrap.
var notPublic = func() (out []netip.Prefix) {
	for _, p := range []string{
		"0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24",
		"203.0.113.0/24", "240.0.0.0/4",
		"::/96", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32", "2002::/16", "fec0::/10",
	} {
		out = append(out, netip.MustParsePrefix(p))
	}
	return out
}()

// Blocked reports whether ip is not a public internet address.
func Blocked(ip netip.Addr) bool {
	ip = ip.Unmap().WithZone("")
	for _, p := range notPublic {
		if p.Contains(ip) {
			return true
		}
	}
	return !ip.IsValid() || ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() ||
		ip.IsInterfaceLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified()
}
