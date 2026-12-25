package main

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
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

func TestStatusFollowsClickHouse(t *testing.T) {
	var down error
	h := statusHandler(func(context.Context) error { return down })
	status := func() int {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/status", nil))
		return rec.Code
	}
	if got := status(); got != http.StatusOK {
		t.Errorf("connected: %d", got)
	}
	down = errors.New("refused") // lost after the start
	if got := status(); got != http.StatusServiceUnavailable {
		t.Errorf("connection lost: %d", got)
	}
}
