package api

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"hash"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

// ErrNoSpace is the code of a download refused because the disk is too full.
const ErrNoSpace = "insufficient_space"

// DownloadResume downloads an artifact into f, continuing after the bytes f
// already holds (an earlier, interrupted attempt). OS images are large and
// links drop: each attempt asks the server for a fresh URL and sends
// Range: bytes=<size>-. A server that ignores the range sends the whole file,
// and f starts over. There is no total time limit, only the stall limit.
//
// need, when set, is called with the bytes still to come before any is
// written; an error stops the download (a free-space check). It returns the
// SHA-256 of the whole file, checked against the server's checksum.
func (c *Client) DownloadResume(ctx context.Context, deviceToken, artifactID string, f *os.File, need func(remaining int64) error, progress func(received, total int64)) (string, error) {
	base, shared := c.target()
	if base == "" {
		return "", ErrNoServer
	}
	if !ValidArtifactID(artifactID) {
		return "", &Error{Code: "bad_artifact_id", Message: fmt.Sprintf("invalid artifact id %q", artifactID)}
	}
	noRedirect := *shared
	noRedirect.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	hc := &noRedirect

	// The bytes already there count toward the checksum.
	digest := sha256.New()
	offset, err := hashPrefix(f, digest)
	if err != nil {
		return "", fmt.Errorf("download %s: %w", artifactID, err)
	}

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	stall := time.AfterFunc(downloadStall, cancel)
	defer stall.Stop()

	apiURL := base + "/api/v1/agent/artifacts/" + artifactID + "/download"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, apiURL, nil)
	if err != nil {
		return "", fmt.Errorf("download %s: %w", artifactID, err)
	}
	req.Header.Set("Accept", "*/*")
	req.Header.Set("User-Agent", c.userAgent)
	req.Header.Set(ProtocolHeader, ProtocolVersion)
	req.Header.Set(redirectHeader, "1")
	req.Header.Set("Authorization", "Bearer "+deviceToken)
	if offset > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", offset))
	}
	resp, err := hc.Do(req)
	if err != nil {
		return "", &Error{Code: "network_error", Message: redactURLError(err, base)}
	}
	expected := ""
	fromStorage := false
	if isRedirect(resp.StatusCode) {
		resp, expected, err = c.followStorageRange(ctx, hc, apiURL, resp, offset)
		if err != nil {
			return "", err
		}
		fromStorage = true
	}
	defer resp.Body.Close()

	switch {
	case resp.StatusCode == http.StatusRequestedRangeNotSatisfiable:
		// The partial file is not a prefix of this artifact (or already whole):
		// start over next attempt.
		if err := restart(f, digest); err != nil {
			return "", err
		}
		return "", &Error{Code: "range_not_satisfiable", Message: "The partial download did not fit the artifact; starting over."}
	case resp.StatusCode < 200 || resp.StatusCode > 299:
		if fromStorage {
			return "", &Error{Code: "storage_error", Message: fmt.Sprintf("Artifact storage answered HTTP %d.", resp.StatusCode)}
		}
		data, _ := io.ReadAll(io.LimitReader(resp.Body, maxBody))
		return "", decodeError(resp, data)
	}
	if expected == "" {
		expected = strings.ToLower(strings.TrimSpace(resp.Header.Get(checksumHeader)))
	}

	total := int64(-1)
	if resp.StatusCode == http.StatusPartialContent {
		start, size, ok := parseContentRange(resp.Header.Get("Content-Range"))
		if !ok || start != offset {
			return "", &Error{Code: "bad_range", Message: "The server resumed the download at the wrong place."}
		}
		total = size
	} else {
		// A whole file: what was there is thrown away.
		if err := restart(f, digest); err != nil {
			return "", err
		}
		offset = 0
		if n, err := strconv.ParseInt(resp.Header.Get("Content-Length"), 10, 64); err == nil && n >= 0 {
			total = n
		}
	}
	if need != nil && total >= 0 {
		if err := need(total - offset); err != nil {
			return "", &Error{Code: ErrNoSpace, Message: err.Error()}
		}
	}

	received := offset
	buf := make([]byte, 256<<10)
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			stall.Reset(downloadStall)
			if _, err := f.Write(buf[:n]); err != nil {
				return "", fmt.Errorf("download %s: %w", artifactID, err)
			}
			digest.Write(buf[:n])
			received += int64(n)
			if progress != nil {
				progress(received, total)
			}
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			if ctx.Err() != nil {
				return "", &Error{Code: "network_error", Message: fmt.Sprintf("download %s stopped: %v", artifactID, ctx.Err())}
			}
			return "", &Error{Code: "network_error", Message: rerr.Error()}
		}
	}
	actual := hex.EncodeToString(digest.Sum(nil))
	if expected != "" && actual != expected {
		// A corrupt prefix would fail every resume: start over next time.
		_ = restart(f, digest)
		return "", &Error{Code: "checksum_mismatch", Message: "Downloaded artifact failed SHA-256 verification."}
	}
	return actual, nil
}

// followStorageRange is followStorage with the Range header (presigned S3 and
// MinIO URLs honour it).
func (c *Client) followStorageRange(ctx context.Context, hc *http.Client, apiURL string, redirect *http.Response, offset int64) (*http.Response, string, error) {
	if offset == 0 {
		return c.followStorage(ctx, hc, apiURL, redirect)
	}
	wrapped := *hc
	transport := wrapped.Transport
	if transport == nil {
		transport = http.DefaultTransport
	}
	wrapped.Transport = rangeTransport{next: transport, value: fmt.Sprintf("bytes=%d-", offset)}
	return c.followStorage(ctx, &wrapped, apiURL, redirect)
}

// rangeTransport adds a Range header to every request.
type rangeTransport struct {
	next  http.RoundTripper
	value string
}

func (t rangeTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Range", t.value)
	return t.next.RoundTrip(r)
}

// hashPrefix feeds f's current content to h and leaves f positioned at its end.
func hashPrefix(f *os.File, h hash.Hash) (int64, error) {
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return 0, err
	}
	n, err := io.Copy(h, f)
	if err != nil {
		return 0, err
	}
	return n, nil
}

// restart empties f and the digest.
func restart(f *os.File, h hash.Hash) error {
	h.Reset()
	if err := f.Truncate(0); err != nil {
		return err
	}
	_, err := f.Seek(0, io.SeekStart)
	return err
}

// parseContentRange reads "bytes <start>-<end>/<size>".
func parseContentRange(v string) (start, size int64, ok bool) {
	v, found := strings.CutPrefix(strings.TrimSpace(v), "bytes ")
	if !found {
		return 0, 0, false
	}
	span, total, found := strings.Cut(v, "/")
	if !found {
		return 0, 0, false
	}
	first, _, found := strings.Cut(span, "-")
	if !found {
		return 0, 0, false
	}
	start, err1 := strconv.ParseInt(first, 10, 64)
	size, err2 := strconv.ParseInt(total, 10, 64)
	if err1 != nil || err2 != nil || start < 0 {
		return 0, 0, false
	}
	return start, size, true
}
