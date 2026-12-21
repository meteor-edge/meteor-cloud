package main

import (
	"net/netip"
	"testing"
)

func TestOnlyIn(t *testing.T) {
	lan := []netip.Prefix{netip.MustParsePrefix("10.0.0.0/8")}
	for host, want := range map[string]bool{"10.1.2.3": true, "192.168.1.1": false, "": false} {
		if got := onlyIn(host, lan); got != want {
			t.Errorf("onlyIn(%q) = %v", host, got)
		}
	}
	if onlyIn("10.1.2.3", nil) {
		t.Error("no CIDRs allows nothing")
	}
}
