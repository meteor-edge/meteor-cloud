package sdkproxy

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

func TestProxyForwardsToThePublicDataPlane(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/healthz" {
			t.Errorf("path %s", r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer mca_test" {
			t.Errorf("authorization %q", r.Header.Get("Authorization"))
		}
		_, _ = w.Write([]byte("ok"))
	}))
	t.Cleanup(upstream.Close)

	dir := t.TempDir()
	file := filepath.Join(dir, "data-plane.url")
	if err := os.WriteFile(file, []byte(upstream.URL+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	front := httptest.NewServer(&proxy{upstreamFile: file})
	t.Cleanup(front.Close)

	req, err := http.NewRequest(http.MethodGet, front.URL+"/v1/healthz", nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Authorization", "Bearer mca_test")
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	body, _ := io.ReadAll(res.Body)
	if res.StatusCode != 200 || string(body) != "ok" {
		t.Fatalf("status %d body %q", res.StatusCode, body)
	}
}

func TestProxyWaitsForTheUpstreamAddress(t *testing.T) {
	front := httptest.NewServer(&proxy{upstreamFile: filepath.Join(t.TempDir(), "missing")})
	t.Cleanup(front.Close)
	res, err := http.Get(front.URL + "/v1/healthz")
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("status %d", res.StatusCode)
	}
}
