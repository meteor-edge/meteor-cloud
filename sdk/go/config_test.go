package meteorcloud

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"testing"
	"time"
)

func TestConfigFromMapDefaults(t *testing.T) {
	c, err := ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": " https://data.example.com/ "})
	if err != nil {
		t.Fatal(err)
	}
	if c.Endpoint != "https://data.example.com" || c.TokenFile != DefaultTokenFile || c.Token != "" {
		t.Fatalf("got %+v", c)
	}
	if c.Timeout != 10*time.Second || c.RetryTime != 30*time.Second || c.SubscriptionBuffer != 1000 || c.ReconnectMaxDelay != 30*time.Second {
		t.Fatalf("defaults %+v", c)
	}
	c, err = ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": "https://x.example", "METEORCLOUD_TOKEN": "mca_1",
		"METEORCLOUD_TIMEOUT": "2.5", "METEORCLOUD_RETRY_TIME": "7", "METEORCLOUD_DEVICE_ID": "dev-1"})
	if err != nil {
		t.Fatal(err)
	}
	if c.Token != "mca_1" || c.TokenFile != "" || c.Timeout != 2500*time.Millisecond || c.RetryTime != 7*time.Second || c.DeviceID != "dev-1" {
		t.Fatalf("got %+v", c)
	}
}

func TestConfigPlainHTTP(t *testing.T) {
	for _, u := range []string{"http://localhost:8082", "http://127.0.0.1", "http://10.0.0.5", "http://192.168.1.9:80",
		"http://172.20.1.1", "http://169.254.1.1", "http://dataplane:8082", "http://[::1]:8082", "http://[fd00::1]", "http://a.localhost"} {
		if _, err := ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": u, "METEORCLOUD_TOKEN": "t"}); err != nil {
			t.Errorf("%s: %v", u, err)
		}
	}
	for _, u := range []string{"http://data.example.com", "http://8.8.8.8", "http://[2001:db8::1]"} {
		_, err := ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": u, "METEORCLOUD_TOKEN": "t"})
		var e *Error
		if !errors.Is(err, ErrConfiguration) || !errors.As(err, &e) || e.Code != "insecure_endpoint" {
			t.Errorf("%s: want insecure_endpoint, got %v", u, err)
		}
	}
	if _, err := ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": "http://data.example.com", "METEORCLOUD_TOKEN": "t",
		"METEORCLOUD_ALLOW_INSECURE": "yes"}); err != nil {
		t.Fatal(err)
	}
}

func TestConfigErrors(t *testing.T) {
	for name, env := range map[string]map[string]string{
		"no endpoint":   {"METEORCLOUD_TOKEN": "t"},
		"bad scheme":    {"METEORCLOUD_ENDPOINT": "ftp://x", "METEORCLOUD_TOKEN": "t"},
		"bad timeout":   {"METEORCLOUD_ENDPOINT": "https://x", "METEORCLOUD_TOKEN": "t", "METEORCLOUD_TIMEOUT": "soon"},
		"negative time": {"METEORCLOUD_ENDPOINT": "https://x", "METEORCLOUD_TOKEN": "t", "METEORCLOUD_RETRY_TIME": "-1"},
	} {
		if _, err := ConfigFromMap(env); !errors.Is(err, ErrConfiguration) {
			t.Errorf("%s: want ErrConfiguration, got %v", name, err)
		}
	}
	if _, err := New(Config{Endpoint: "https://x"}); !errors.Is(err, ErrConfiguration) {
		t.Fatalf("no credentials: %v", err)
	}
	if _, err := New(Config{Endpoint: "https://x", Token: "t", CAFile: "/does/not/exist"}); !errors.Is(err, ErrConfiguration) {
		t.Fatalf("missing CA file: %v", err)
	}
	c0, err := ConfigFromMap(map[string]string{"METEORCLOUD_ENDPOINT": "https://x", "METEORCLOUD_TOKEN": "t", "METEORCLOUD_RETRY_TIME": "0"})
	if err != nil || c0.RetryTime != 0 {
		t.Fatalf("METEORCLOUD_RETRY_TIME=0 means no retries: %v %v", err, c0.RetryTime)
	}
	c, err := New(Config{Endpoint: "https://x", Token: "t", RetryTime: -1})
	if err != nil || c.Config().RetryTime != 0 {
		t.Fatalf("negative RetryTime means no retries: %v %v", err, c.Config().RetryTime)
	}
}

func TestTokenFileRotation(t *testing.T) {
	path := filepath.Join(t.TempDir(), "token")
	write := func(s string) {
		tmp := path + ".tmp"
		if err := os.WriteFile(tmp, []byte(s), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(tmp, path); err != nil {
			t.Fatal(err)
		}
	}
	src := newTokenSource(Config{TokenFile: path})
	if _, err := src.get(); !errors.Is(err, ErrConfiguration) {
		t.Fatalf("missing file before any token: %v", err)
	}
	write("mca_one\n")
	if tok, err := src.get(); err != nil || tok != "mca_one" {
		t.Fatalf("got %q %v", tok, err)
	}
	if !src.fresh(time.Minute) {
		t.Fatal("a token just loaded is fresh")
	}
	write("mca_two_longer\n")
	if tok, _ := src.get(); tok != "mca_two_longer" {
		t.Fatalf("rotation not picked up: %q", tok)
	}
	os.Remove(path)
	if tok, err := src.get(); err != nil || tok != "mca_two_longer" {
		t.Fatalf("missing file keeps the last token: %q %v", tok, err)
	}
	write("   \n")
	if tok, err := src.get(); err != nil || tok != "mca_two_longer" {
		t.Fatalf("empty file keeps the last token: %q %v", tok, err)
	}
	write("mca_six\n") // same size as before would not be noticed by size alone; refresh forces a read
	if !src.refresh() {
		t.Fatal("refresh must report the change")
	}
	if src.refresh() {
		t.Fatal("a second refresh changes nothing")
	}
	static := newTokenSource(Config{Token: "mca_static"})
	if tok, _ := static.get(); tok != "mca_static" || static.refresh() {
		t.Fatal("static token")
	}
}

func TestMessageIDIsUUIDv7(t *testing.T) {
	re := regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	before := time.Now().UnixMilli()
	seen := map[string]bool{}
	for i := 0; i < 1000; i++ {
		id := newMessageID()
		if !re.MatchString(id) || seen[id] {
			t.Fatalf("bad or repeated id %q", id)
		}
		seen[id] = true
	}
	id := newMessageID()
	var ms int64
	for _, c := range id[:8] + id[9:13] {
		ms = ms*16 + int64(hexVal(c))
	}
	if ms < before || ms > time.Now().UnixMilli() {
		t.Fatalf("timestamp %d outside [%d, now]", ms, before)
	}
}

func hexVal(c rune) int {
	if c >= 'a' {
		return int(c-'a') + 10
	}
	return int(c - '0')
}
