package api

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// rangeServer serves body, honouring Range like S3, either directly or
// through a redirect to "storage" (honourRange false: ignores Range).
func rangeServer(t *testing.T, body []byte, redirect, honourRange bool, ranges *[]string) *httptest.Server {
	t.Helper()
	good := sum(body)
	serve := func(w http.ResponseWriter, r *http.Request) {
		*ranges = append(*ranges, r.Header.Get("Range"))
		w.Header().Set(checksumHeader, good)
		rg := r.Header.Get("Range")
		if rg == "" || !honourRange {
			w.Header().Set("Content-Length", strconv.Itoa(len(body)))
			_, _ = w.Write(body)
			return
		}
		start, _ := strconv.Atoi(strings.TrimSuffix(strings.TrimPrefix(rg, "bytes="), "-"))
		if start >= len(body) {
			w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
			return
		}
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", start, len(body)-1, len(body)))
		w.WriteHeader(http.StatusPartialContent)
		_, _ = w.Write(body[start:])
	}
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/storage/blob" {
			if r.Header.Get("Authorization") != "" {
				t.Error("device token sent to storage")
			}
			serve(w, r)
			return
		}
		if redirect {
			w.Header().Set("Location", "/storage/blob?X-Amz-Signature=abc")
			w.Header().Set(checksumHeader, good)
			w.WriteHeader(http.StatusFound)
			return
		}
		serve(w, r)
	}))
}

func TestDownloadResume(t *testing.T) {
	body := []byte(strings.Repeat("os image bytes ", 20000))
	for _, tc := range []struct {
		name             string
		redirect, honour bool
		partial          int
		wantRange        string
	}{
		{name: "fresh", honour: true, partial: 0, wantRange: ""},
		{name: "resume from the API", honour: true, partial: 1000, wantRange: "bytes=1000-"},
		{name: "resume from storage", redirect: true, honour: true, partial: 5000, wantRange: "bytes=5000-"},
		{name: "server ignores range", honour: false, partial: 3000, wantRange: "bytes=3000-"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var ranges []string
			srv := rangeServer(t, body, tc.redirect, tc.honour, &ranges)
			defer srv.Close()
			c, _ := New(Options{BaseURL: srv.URL, Version: "1.2.3", HTTPClient: srv.Client()})
			path := filepath.Join(t.TempDir(), "partial")
			if err := os.WriteFile(path, body[:tc.partial], 0o640); err != nil {
				t.Fatal(err)
			}
			f, _ := os.OpenFile(path, os.O_RDWR, 0)
			defer f.Close()
			var needed int64 = -1
			got, err := c.DownloadResume(context.Background(), "dev_x", "a1", f, func(n int64) error { needed = n; return nil }, nil)
			if err != nil {
				t.Fatal(err)
			}
			data, _ := os.ReadFile(path)
			if got != sum(body) || !bytes.Equal(data, body) {
				t.Fatalf("checksum %s, %d bytes", got, len(data))
			}
			if ranges[len(ranges)-1] != tc.wantRange {
				t.Errorf("Range = %q, want %q", ranges[len(ranges)-1], tc.wantRange)
			}
			wantNeed := int64(len(body) - tc.partial)
			if !tc.honour {
				wantNeed = int64(len(body))
			}
			if needed != wantNeed {
				t.Errorf("need(%d), want %d", needed, wantNeed)
			}
		})
	}
}

func TestDownloadResumeRefusals(t *testing.T) {
	body := []byte(strings.Repeat("x", 4096))
	var ranges []string
	srv := rangeServer(t, body, false, true, &ranges)
	defer srv.Close()
	c, _ := New(Options{BaseURL: srv.URL, HTTPClient: srv.Client()})
	dir := t.TempDir()

	// No space: nothing written.
	f, _ := os.Create(filepath.Join(dir, "a"))
	_, err := c.DownloadResume(context.Background(), "dev", "a1", f, func(int64) error { return errors.New("only 1 KiB free") }, nil)
	var e *Error
	if !errors.As(err, &e) || e.Code != ErrNoSpace {
		t.Fatalf("no space: %v", err)
	}
	if st, _ := f.Stat(); st.Size() != 0 {
		t.Errorf("wrote %d bytes without space", st.Size())
	}
	f.Close()

	// A partial file that is not a prefix of the artifact: checksum fails and
	// the file is emptied so the next attempt starts over.
	g, _ := os.Create(filepath.Join(dir, "b"))
	_, _ = g.Write([]byte("garbage"))
	_, err = c.DownloadResume(context.Background(), "dev", "a1", g, nil, nil)
	if !errors.As(err, &e) || e.Code != "checksum_mismatch" {
		t.Fatalf("corrupt prefix: %v", err)
	}
	if st, _ := g.Stat(); st.Size() != 0 {
		t.Errorf("corrupt partial kept: %d bytes", st.Size())
	}
	g.Close()

	// A partial file longer than the artifact: 416, emptied.
	h, _ := os.Create(filepath.Join(dir, "c"))
	_, _ = h.Write(bytes.Repeat([]byte("x"), 5000))
	_, err = c.DownloadResume(context.Background(), "dev", "a1", h, nil, nil)
	if !errors.As(err, &e) || e.Code != "range_not_satisfiable" {
		t.Fatalf("too long: %v", err)
	}
	if st, _ := h.Stat(); st.Size() != 0 {
		t.Errorf("too long partial kept: %d bytes", st.Size())
	}
	h.Close()

	if _, err := c.DownloadResume(context.Background(), "dev", "../x", h, nil, nil); err == nil {
		t.Error("bad id accepted")
	}
}

func TestParseContentRange(t *testing.T) {
	for in, want := range map[string][3]int64{
		"bytes 100-199/200": {100, 200, 1},
		"bytes 0-0/1":       {0, 1, 1},
		"bytes */200":       {0, 0, 0},
		"items 1-2/3":       {0, 0, 0},
		"":                  {0, 0, 0},
	} {
		start, size, ok := parseContentRange(in)
		if ok != (want[2] == 1) || (ok && (start != want[0] || size != want[1])) {
			t.Errorf("parseContentRange(%q) = %d %d %v", in, start, size, ok)
		}
	}
}
