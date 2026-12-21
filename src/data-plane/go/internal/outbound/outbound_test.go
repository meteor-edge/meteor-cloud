package outbound

import (
	"net/http"
	"net/http/httptest"
	"net/netip"
	"testing"
)

func TestBlocked(t *testing.T) {
	for ip, want := range map[string]bool{
		"8.8.8.8": false, "2a00:1450::1": false, "127.0.0.1": true, "10.1.2.3": true, "169.254.169.254": true,
		"192.168.0.1": true, "100.64.0.1": true, "::1": true, "fd00::1": true, "::ffff:127.0.0.1": true, "0.0.0.0": true,
	} {
		if got := Blocked(netip.MustParseAddr(ip)); got != want {
			t.Errorf("Blocked(%s) = %v, want %v", ip, got, want)
		}
	}
}

func TestAllowCIDRs(t *testing.T) {
	cidrs, err := ParseCIDRs(" 10.20.0.0/16, 192.168.5.10/32 ,")
	if err != nil || len(cidrs) != 2 {
		t.Fatalf("ParseCIDRs = %v, %v", cidrs, err)
	}
	o := Options{AllowCIDRs: cidrs}
	for ip, want := range map[string]bool{"10.20.3.4": true, "10.21.0.1": false, "192.168.5.10": true, "8.8.8.8": true, "127.0.0.1": false} {
		if got := o.Allowed(netip.MustParseAddr(ip)); got != want {
			t.Errorf("Allowed(%s) = %v, want %v", ip, got, want)
		}
	}
	if _, err := ParseCIDRs("10.0.0.0/33"); err == nil {
		t.Fatal("bad CIDR accepted")
	}
}

func TestClientRefusesLoopbackUnlessAllowed(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {}))
	defer srv.Close()
	_, err := Options{What: "bucket", Setting: "X_ALLOW"}.Client().Get(srv.URL)
	if !IsRefused(err) {
		t.Fatalf("loopback not refused: %v", err)
	}
	if _, err := (Options{AllowCIDRs: []netip.Prefix{netip.MustParsePrefix("127.0.0.0/8")}}).Client().Get(srv.URL); err != nil {
		t.Fatalf("allowed CIDR refused: %v", err)
	}
	if _, err := (Options{AllowPrivate: true}).Client().Get(srv.URL); err != nil {
		t.Fatalf("AllowPrivate refused: %v", err)
	}
}
