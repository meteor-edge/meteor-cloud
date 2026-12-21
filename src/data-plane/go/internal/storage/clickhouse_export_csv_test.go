package storage

import (
	"bufio"
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
)

// A CSV body cut off mid-stream must fail the upload: never a plain
// io.ErrUnexpectedEOF, which an uploader reads as a short last part.
func TestExportCSVFailsWhenClickHouseCutsTheBody(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		defer conn.Close()
		bw := bufio.NewWriter(conn)
		bw.WriteString("HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nContent-Type: text/csv\r\n\r\n\"a\",\"b\"\n\"1\",\"2\"\n")
		bw.Flush()
	}))
	defer srv.Close()
	c, err := newClickHouse(ClickHouseOptions{URL: srv.URL, Database: "meteor"})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()

	err = c.exportCSV(context.Background(), "SELECT 1", nil, 0, func(r io.Reader) error {
		buf := make([]byte, 1<<20)
		_, err := io.ReadFull(r, buf)
		return err
	})
	if err == nil || err == io.ErrUnexpectedEOF || err == io.EOF {
		t.Fatalf("err = %v, want a wrapped read error", err)
	}
	if !errors.Is(err, io.ErrUnexpectedEOF) {
		t.Fatalf("err = %v, want it to wrap io.ErrUnexpectedEOF", err)
	}
}
