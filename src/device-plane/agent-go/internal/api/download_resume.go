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
// want, when set, is the trusted (signed) SHA-256 of the whole file: a
// partial file that already matches it is complete and is not fetched again.
//
// need, when set, is called with the bytes still to come before any is
// written; an error stops the download (a free-space check). When the size is
// unknown it is called with 0 before the first write and again every
// needCheckEvery bytes, so the reserve it keeps holds anyway. It returns the
// SHA-256 of the whole file, checked against the server's checksum, which the
// server must send.
func (c *Client) DownloadResume(ctx context.Context, deviceToken, artifactID, want string, f *os.File, need func(remaining int64) error, progress func(received, total int64)) (string, error) {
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
	resumed := offset > 0
	if want = strings.ToLower(want); resumed && want != "" && hex.EncodeToString(digest.Sum(nil)) == want {
		// Complete already (stopped before it was moved into place).
		return want, nil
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
	if !isSHA256(expected) {
		return "", &Error{Code: "missing_checksum", Message: "The server sent no valid SHA-256 for the artifact."}
	}

	total := int64(-1)
	if resp.StatusCode == http.StatusPartialContent {
		start, end, size, ok := parseContentRange(resp.Header.Get("Content-Range"))
		if !ok || start != offset || end < start || end >= size {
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
	if need != nil {
		// Unknown size: at least the reserve must be free before the first byte.
		if err := need(max(total-offset, 0)); err != nil {
			return "", &Error{Code: ErrNoSpace, Message: err.Error()}
		}
	}

	received := offset
	checked := offset
	buf := make([]byte, 256<<10)
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			stall.Reset(downloadStall)
			if need != nil && total < 0 && received-checked >= needCheckEvery {
				checked = received
				if err := need(0); err != nil {
					return "", &Error{Code: ErrNoSpace, Message: err.Error()}
				}
			}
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
	if actual != expected {
		// A corrupt prefix would fail every resume: start over next time.
		_ = restart(f, digest)
		if resumed {
			// The prefix from an earlier attempt may be what was wrong: a
			// clean download can still pass.
			return "", &Error{Code: ErrResumeMismatch, Message: "The resumed download failed SHA-256 verification; starting over."}
		}
		return "", &Error{Code: "checksum_mismatch", Message: "Downloaded artifact failed SHA-256 verification."}
	}
	return actual, nil
}

// ErrResumeMismatch is the code of a resumed download whose checksum failed;
// the partial file was emptied, so the next attempt starts from zero.
const ErrResumeMismatch = "resume_checksum_mismatch"

// needCheckEvery is how often the free space is checked again while a
// download of unknown size runs.
const needCheckEvery = 16 << 20

func isSHA256(s string) bool {
	if len(s) != 64 {
		return false
	}
	_, err := hex.DecodeString(s)
	return err == nil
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
func parseContentRange(v string) (start, end, size int64, ok bool) {
	v, found := strings.CutPrefix(strings.TrimSpace(v), "bytes ")
	if !found {
		return 0, 0, 0, false
	}
	span, total, found := strings.Cut(v, "/")
	if !found {
		return 0, 0, 0, false
	}
	first, last, found := strings.Cut(span, "-")
	if !found {
		return 0, 0, 0, false
	}
	start, err1 := strconv.ParseInt(first, 10, 64)
	end, err2 := strconv.ParseInt(last, 10, 64)
	size, err3 := strconv.ParseInt(total, 10, 64)
	if err1 != nil || err2 != nil || err3 != nil || start < 0 {
		return 0, 0, 0, false
	}
	return start, end, size, true
}
