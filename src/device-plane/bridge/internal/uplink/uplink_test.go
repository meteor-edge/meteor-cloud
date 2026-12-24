package uplink

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func msgs(n int) []json.RawMessage {
	out := make([]json.RawMessage, n)
	for i := range out {
		out[i] = json.RawMessage(`{"id":"a","stream":"things.x.y","data":{}}`)
	}
	return out
}

func TestSendReadsTokenFileEachTime(t *testing.T) {
	var seen []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen = append(seen, r.Header.Get("Authorization"))
		if r.URL.Path != "/v1/messages" {
			t.Errorf("path %s", r.URL.Path)
		}
		var body struct{ Messages []json.RawMessage }
		_ = json.NewDecoder(r.Body).Decode(&body)
		res := make([]Result, len(body.Messages))
		for i := range res {
			res[i] = Result{Index: i, Status: Stored}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"results": res})
	}))
	defer srv.Close()
	tf := filepath.Join(t.TempDir(), "token")
	_ = os.WriteFile(tf, []byte("mca_one\n"), 0o600)
	c, err := New(srv.URL, "", tf, "", time.Second, false)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.Send(context.Background(), msgs(2)); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(tf, []byte("mca_two"), 0o600) // the agent rotated it
	res, err := c.Send(context.Background(), msgs(1))
	if err != nil || len(res) != 1 || !res[0].Final() {
		t.Fatalf("%v %v", res, err)
	}
	if seen[0] != "Bearer mca_one" || seen[1] != "Bearer mca_two" {
		t.Fatalf("tokens %v", seen)
	}
}

func TestSendErrors(t *testing.T) {
	cases := []struct {
		status int
		header string
		retry  bool
		after  time.Duration
	}{
		{503, "7", true, 7 * time.Second},
		{429, "", true, 10 * time.Second},
		{401, "", true, 15 * time.Second},
		{413, "", false, 0},
		{400, "", false, 0},
		{403, "", true, 60 * time.Second}, // permission removed: keep the data
		{404, "", true, 60 * time.Second}, // wrong endpoint: keep the data
		{408, "", true, 60 * time.Second},
	}
	for _, tc := range cases {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if tc.header != "" {
				w.Header().Set("Retry-After", tc.header)
			}
			w.WriteHeader(tc.status)
			_, _ = w.Write([]byte(`{"error":{"code":"x","message":"m"}}`))
		}))
		c, _ := New(srv.URL, "mca_t", "", "", time.Second, false)
		_, err := c.Send(context.Background(), msgs(1))
		var re *RetryError
		var be *BatchError
		switch {
		case tc.retry && (!errors.As(err, &re) || re.After != tc.after):
			t.Errorf("%d: want retry after %v, got %v", tc.status, tc.after, err)
		case !tc.retry && !errors.As(err, &be):
			t.Errorf("%d: want batch error, got %v", tc.status, err)
		}
		srv.Close()
	}
}

func TestUnreachableIsRetry(t *testing.T) {
	c, _ := New("http://127.0.0.1:1", "mca_t", "", "", 200*time.Millisecond, false)
	_, err := c.Send(context.Background(), msgs(1))
	var re *RetryError
	if !errors.As(err, &re) {
		t.Fatalf("got %v", err)
	}
}

func TestWrongResultCountIsRetry(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"results":[]}`))
	}))
	defer srv.Close()
	c, _ := New(srv.URL, "mca_t", "", "", time.Second, false)
	var re *RetryError
	if _, err := c.Send(context.Background(), msgs(2)); !errors.As(err, &re) {
		t.Fatalf("got %v", err)
	}
}

func TestPlainHTTPOnlyToLocalAddresses(t *testing.T) {
	ok := []string{"http://127.0.0.1:8082", "http://data-api:8082", "http://192.168.1.5", "https://data.example.com"}
	for _, e := range ok {
		if _, err := New(e, "mca_t", "", "", time.Second, false); err != nil {
			t.Errorf("%s: %v", e, err)
		}
	}
	bad := []string{"http://data.example.com", "ftp://x", "data.example.com"}
	for _, e := range bad {
		if _, err := New(e, "mca_t", "", "", time.Second, false); err == nil {
			t.Errorf("%s accepted", e)
		}
	}
	if _, err := New("http://data.example.com", "mca_t", "", "", time.Second, true); err != nil {
		t.Errorf("METEORCLOUD_ALLOW_INSECURE: %v", err)
	}
}

func TestTokenFileWinsOverTheInlineFallback(t *testing.T) {
	tf := filepath.Join(t.TempDir(), "token")
	c := &Client{Token: "mca_inline", TokenFile: tf}
	if tok, err := c.token(); err != nil || tok != "mca_inline" {
		t.Fatalf("no file yet: %q %v", tok, err)
	}
	_ = os.WriteFile(tf, []byte("mca_rotated\n"), 0o600)
	if tok, _ := c.token(); tok != "mca_rotated" {
		t.Fatalf("file not used: %q", tok)
	}
	_ = os.WriteFile(tf, nil, 0o600)
	if tok, _ := c.token(); tok != "mca_inline" {
		t.Fatalf("empty file: %q", tok)
	}
}

func TestRedirectToPlainHTTPIsRefused(t *testing.T) {
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Same idea as a downgrade to the public host: point at a non-local http address.
		http.Redirect(w, r, "http://api.example.invalid/v1/messages", http.StatusTemporaryRedirect)
	}))
	defer srv.Close()
	c, err := New(srv.URL, "mca_x", "", "", time.Second, false)
	if err != nil {
		t.Fatal(err)
	}
	c.HTTP.Transport = srv.Client().Transport
	if _, err := c.Send(context.Background(), msgs(1)); err == nil || !strings.Contains(err.Error(), "refused a redirect") {
		t.Fatalf("redirect to http:// followed: %v", err)
	}
}
