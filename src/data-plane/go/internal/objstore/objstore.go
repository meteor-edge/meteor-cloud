// Package objstore writes objects to an S3-compatible bucket (AWS S3, Cloudflare R2,
// Google Cloud Storage's XML API, MinIO, Ceph, ...) with AWS Signature Version 4.
//
// Only what exports need: put, delete, and a streaming upload that switches to a
// multipart upload when the data is larger than one part, so a large file is never
// held in memory whole. Standard library only.
package objstore

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Config says where a bucket is and how to sign requests to it.
type Config struct {
	Endpoint        string // service URL, for example https://s3.eu-central-1.amazonaws.com
	Region          string // signing region; "us-east-1" when empty
	Bucket          string
	Prefix          string // key prefix without leading or trailing slash; may be empty
	PathStyle       bool   // endpoint/bucket/key instead of bucket.endpoint/key
	AccessKeyID     string
	SecretAccessKey string
}

// Client talks to one bucket.
type Client struct {
	cfg      Config
	base     *url.URL
	http     *http.Client
	partSize int
	now      func() time.Time
	retries  int
	backoff  time.Duration
}

// MinPartSize is the smallest part S3 accepts (except the last one).
const MinPartSize = 5 << 20

// DefaultPartSize is held in memory per upload in flight.
const DefaultPartSize = 16 << 20

// New checks cfg and returns a client using hc (use an outbound-guarded client).
func New(cfg Config, hc *http.Client) (*Client, error) {
	u, err := url.Parse(strings.TrimRight(cfg.Endpoint, "/"))
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return nil, fmt.Errorf("objstore: endpoint must be an http or https URL")
	}
	if u.User != nil || (u.Path != "" && u.Path != "/") || u.RawQuery != "" {
		return nil, fmt.Errorf("objstore: endpoint must be the service URL only")
	}
	if cfg.Bucket == "" || cfg.AccessKeyID == "" || cfg.SecretAccessKey == "" {
		return nil, fmt.Errorf("objstore: bucket and keys are required")
	}
	if cfg.Region == "" {
		cfg.Region = "us-east-1"
	}
	cfg.Prefix = strings.Trim(cfg.Prefix, "/")
	u.Path = ""
	if hc == nil {
		hc = http.DefaultClient
	}
	return &Client{cfg: cfg, base: u, http: hc, partSize: DefaultPartSize, now: time.Now, retries: 3, backoff: time.Second}, nil
}

// SetPartSize changes the multipart part size (at least MinPartSize, except in tests).
func (c *Client) SetPartSize(n int) { c.partSize = n }

// Key joins the configured prefix and a relative key.
func (c *Client) Key(rel string) string {
	rel = strings.TrimLeft(rel, "/")
	if c.cfg.Prefix == "" {
		return rel
	}
	return c.cfg.Prefix + "/" + rel
}

// Error is an answer from the store that is not a success. Only the HTTP status and
// the S3 error code are kept: the rest of the body is not repeated to users.
type Error struct {
	Op     string
	Status int
	Code   string
}

func (e *Error) Error() string {
	code := e.Code
	if code == "" {
		code = http.StatusText(e.Status)
	}
	return fmt.Sprintf("%s: %s (HTTP %d)", e.Op, code, e.Status)
}

// Retryable reports whether trying again later may work.
func (e *Error) Retryable() bool {
	return e.Status == 0 || e.Status == http.StatusRequestTimeout || e.Status == http.StatusTooManyRequests ||
		e.Status >= 500 || e.Code == "SlowDown" || e.Code == "RequestTimeout" || e.Code == "InternalError"
}

// PutObject stores body under key (full key, see Key).
func (c *Client) PutObject(ctx context.Context, key string, body []byte, contentType string) error {
	h := http.Header{}
	if contentType != "" {
		h.Set("Content-Type", contentType)
	}
	resp, err := c.send(ctx, "put", http.MethodPut, key, nil, h, body)
	if err != nil {
		return err
	}
	drain(resp)
	return nil
}

// DeleteObject removes key. A missing key is not an error.
func (c *Client) DeleteObject(ctx context.Context, key string) error {
	resp, err := c.send(ctx, "delete", http.MethodDelete, key, nil, nil, nil)
	if err != nil {
		var se *Error
		if errors.As(err, &se) && se.Status == http.StatusNotFound {
			return nil
		}
		return err
	}
	drain(resp)
	return nil
}

// Upload streams r to key and returns the number of bytes written. Data up to one
// part goes in a single PUT; more becomes a multipart upload, aborted on failure
// so no half-written object or stray parts are left.
func (c *Client) Upload(ctx context.Context, key string, r io.Reader, contentType string) (int64, error) {
	first := make([]byte, c.partSize)
	n, err := io.ReadFull(r, first)
	if err == io.EOF || err == io.ErrUnexpectedEOF {
		return int64(n), c.PutObject(ctx, key, first[:n], contentType)
	}
	if err != nil {
		return 0, fmt.Errorf("read: %w", err)
	}
	uploadID, err := c.createMultipart(ctx, key, contentType)
	if err != nil {
		return 0, err
	}
	total, err := c.uploadParts(ctx, key, uploadID, first, r)
	if err != nil {
		// Best effort: a failed abort leaves parts that a bucket lifecycle rule can clean up.
		actx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
		defer cancel()
		if resp, aerr := c.send(actx, "abort multipart upload", http.MethodDelete, key,
			url.Values{"uploadId": {uploadID}}, nil, nil); aerr == nil {
			drain(resp)
		}
		return 0, err
	}
	return total, nil
}

type completedPart struct {
	PartNumber int    `xml:"PartNumber"`
	ETag       string `xml:"ETag"`
}

func (c *Client) uploadParts(ctx context.Context, key, uploadID string, first []byte, r io.Reader) (int64, error) {
	var parts []completedPart
	var total int64
	buf, last := first, false
	for number := 1; ; number++ {
		if number > 10000 {
			return 0, fmt.Errorf("upload part: more than 10000 parts; raise the part size")
		}
		q := url.Values{"partNumber": {strconv.Itoa(number)}, "uploadId": {uploadID}}
		resp, err := c.send(ctx, "upload part", http.MethodPut, key, q, nil, buf)
		if err != nil {
			return 0, err
		}
		etag := resp.Header.Get("ETag")
		drain(resp)
		if etag == "" {
			return 0, &Error{Op: "upload part", Status: resp.StatusCode, Code: "MissingETag"}
		}
		parts = append(parts, completedPart{PartNumber: number, ETag: etag})
		total += int64(len(buf))
		if last {
			break
		}
		// Reuse the buffer: the part above is sent.
		n, err := io.ReadFull(r, first[:c.partSize])
		if err == io.EOF {
			break
		}
		if err == io.ErrUnexpectedEOF {
			last = true
		} else if err != nil {
			return 0, fmt.Errorf("read: %w", err)
		}
		buf = first[:n]
	}
	body, err := xml.Marshal(struct {
		XMLName xml.Name        `xml:"CompleteMultipartUpload"`
		Parts   []completedPart `xml:"Part"`
	}{Parts: parts})
	if err != nil {
		return 0, err
	}
	resp, err := c.send(ctx, "complete multipart upload", http.MethodPost, key,
		url.Values{"uploadId": {uploadID}}, nil, body)
	var se *Error
	if errors.As(err, &se) && se.Code == "NoSuchUpload" && c.exists(ctx, key) {
		// A retry after an answer that got lost: the first attempt completed the upload.
		return total, nil
	}
	if err != nil {
		return 0, err
	}
	// S3 can answer 200 and still report an error in the body.
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	resp.Body.Close()
	if code := errorCode(data); code != "" {
		return 0, &Error{Op: "complete multipart upload", Status: resp.StatusCode, Code: code}
	}
	return total, nil
}

// exists reports whether key is there (HEAD answered 2xx).
func (c *Client) exists(ctx context.Context, key string) bool {
	resp, err := c.send(ctx, "head", http.MethodHead, key, nil, nil, nil)
	if err != nil {
		return false
	}
	drain(resp)
	return true
}

func (c *Client) createMultipart(ctx context.Context, key, contentType string) (string, error) {
	h := http.Header{}
	if contentType != "" {
		h.Set("Content-Type", contentType)
	}
	resp, err := c.send(ctx, "create multipart upload", http.MethodPost, key, url.Values{"uploads": {""}}, h, nil)
	if err != nil {
		return "", err
	}
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	resp.Body.Close()
	var out struct {
		UploadID string `xml:"UploadId"`
	}
	if err := xml.Unmarshal(data, &out); err != nil || out.UploadID == "" {
		return "", &Error{Op: "create multipart upload", Status: resp.StatusCode, Code: "InvalidResponse"}
	}
	return out.UploadID, nil
}

// Check proves the keys may write to the bucket: it puts a small object under
// <prefix>/_meteorcloud_check/ and deletes it again. A refused delete is not a
// failure (write-only keys are fine for exports); the object is a few bytes.
func (c *Client) Check(ctx context.Context) error {
	var id [8]byte
	_, _ = rand.Read(id[:])
	key := c.Key("_meteorcloud_check/" + hex.EncodeToString(id[:]) + ".txt")
	if err := c.PutObject(ctx, key, []byte("MeteorCloud export connection check. Safe to delete.\n"), "text/plain"); err != nil {
		return err
	}
	_ = c.DeleteObject(ctx, key)
	return nil
}

func drain(resp *http.Response) {
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
	resp.Body.Close()
}

func errorCode(body []byte) string {
	if !bytes.Contains(body, []byte("<Error")) {
		return ""
	}
	var e struct {
		XMLName xml.Name `xml:"Error"`
		Code    string   `xml:"Code"`
	}
	if xml.Unmarshal(body, &e) != nil {
		return "UnknownError"
	}
	if e.Code == "" {
		return "UnknownError"
	}
	return e.Code
}

// send signs and sends one request, retrying network errors and retryable answers.
func (c *Client) send(ctx context.Context, op, method, key string, q url.Values, h http.Header, body []byte) (*http.Response, error) {
	var last error
	for attempt := 0; attempt <= c.retries; attempt++ {
		if attempt > 0 {
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-time.After(c.backoff * time.Duration(1<<(attempt-1))):
			}
		}
		req, err := c.request(ctx, method, key, q, h, body)
		if err != nil {
			return nil, err
		}
		resp, err := c.http.Do(req)
		if err != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			last = &netError{op: op, err: err}
			if isRefusal(err) {
				return nil, last
			}
			continue
		}
		if resp.StatusCode >= 200 && resp.StatusCode < 300 {
			return resp, nil
		}
		data, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
		resp.Body.Close()
		code := errorCode(data)
		if resp.StatusCode >= 300 && resp.StatusCode < 400 {
			code = "Redirect" // wrong region or endpoint; redirects are not followed
		}
		se := &Error{Op: op, Status: resp.StatusCode, Code: code}
		last = se
		if !se.Retryable() {
			return nil, se
		}
	}
	return nil, last
}

// netError is a failure to reach the store. Its text names the operation and a
// short cause, never a response body.
type netError struct {
	op  string
	err error
}

func (e *netError) Error() string { return e.op + ": " + shortNetError(e.err) }
func (e *netError) Unwrap() error { return e.err }

func isRefusal(err error) bool { return strings.Contains(err.Error(), " is not public") }

func shortNetError(err error) string {
	msg := err.Error()
	if i := strings.Index(msg, " is not public"); i >= 0 {
		// "Put "...": dial tcp ...: bucket address 10.0.0.5 is not public (set ...)" -> from "bucket address".
		if j := strings.LastIndex(msg[:i], ": "); j >= 0 {
			return msg[j+2:]
		}
	}
	var ue *url.Error
	if errors.As(err, &ue) {
		msg = ue.Err.Error()
	}
	if len(msg) > 200 {
		msg = msg[:200]
	}
	return msg
}

// ---- signing ------------------------------------------------------------------

func (c *Client) objectURL(key string) (*url.URL, string) {
	u := *c.base
	escaped := escapePath(key)
	if c.cfg.PathStyle {
		u.Path = "/" + c.cfg.Bucket + "/" + key
		u.RawPath = "/" + escapePath(c.cfg.Bucket) + "/" + escaped
	} else {
		u.Host = c.cfg.Bucket + "." + c.base.Host
		u.Path = "/" + key
		u.RawPath = "/" + escaped
	}
	return &u, u.RawPath
}

func (c *Client) request(ctx context.Context, method, key string, q url.Values, h http.Header, body []byte) (*http.Request, error) {
	u, canonicalPath := c.objectURL(key)
	u.RawQuery = canonicalQuery(q)
	req, err := http.NewRequestWithContext(ctx, method, u.String(), bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.ContentLength = int64(len(body))
	if len(body) == 0 {
		req.Body = http.NoBody
	}
	for k, vs := range h {
		for _, v := range vs {
			req.Header.Add(k, v)
		}
	}
	sum := sha256.Sum256(body)
	signRequest(req, canonicalPath, hex.EncodeToString(sum[:]), c.cfg.Region, c.cfg.AccessKeyID, c.cfg.SecretAccessKey, c.now().UTC())
	return req, nil
}

// signRequest adds x-amz-date, x-amz-content-sha256 and Authorization (SigV4, service s3).
// Every header already on req is signed, plus host.
func signRequest(req *http.Request, canonicalPath, payloadHash, region, keyID, secret string, t time.Time) {
	amzDate := t.Format("20060102T150405Z")
	day := t.Format("20060102")
	req.Header.Set("X-Amz-Date", amzDate)
	req.Header.Set("X-Amz-Content-Sha256", payloadHash)

	headers := map[string]string{"host": req.URL.Host}
	for k, vs := range req.Header {
		headers[strings.ToLower(k)] = strings.Join(trimAll(vs), ",")
	}
	names := make([]string, 0, len(headers))
	for k := range headers {
		names = append(names, k)
	}
	sort.Strings(names)
	var canonHeaders strings.Builder
	for _, k := range names {
		canonHeaders.WriteString(k + ":" + headers[k] + "\n")
	}
	signed := strings.Join(names, ";")
	canonical := strings.Join([]string{req.Method, canonicalPath, req.URL.RawQuery, canonHeaders.String(), signed, payloadHash}, "\n")
	scope := day + "/" + region + "/s3/aws4_request"
	sum := sha256.Sum256([]byte(canonical))
	toSign := "AWS4-HMAC-SHA256\n" + amzDate + "\n" + scope + "\n" + hex.EncodeToString(sum[:])
	key := hmacSHA256([]byte("AWS4"+secret), day)
	key = hmacSHA256(key, region)
	key = hmacSHA256(key, "s3")
	key = hmacSHA256(key, "aws4_request")
	signature := hex.EncodeToString(hmacSHA256(key, toSign))
	req.Header.Set("Authorization", "AWS4-HMAC-SHA256 Credential="+keyID+"/"+scope+", SignedHeaders="+signed+", Signature="+signature)
}

func trimAll(vs []string) []string {
	out := make([]string, len(vs))
	for i, v := range vs {
		out[i] = strings.Join(strings.Fields(v), " ")
	}
	return out
}

func hmacSHA256(key []byte, data string) []byte {
	m := hmac.New(sha256.New, key)
	m.Write([]byte(data))
	return m.Sum(nil)
}

// canonicalQuery encodes q sorted by key, as SigV4 wants (and sends it the same way).
func canonicalQuery(q url.Values) string {
	if len(q) == 0 {
		return ""
	}
	keys := make([]string, 0, len(q))
	for k := range q {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var parts []string
	for _, k := range keys {
		vs := append([]string(nil), q[k]...)
		sort.Strings(vs)
		for _, v := range vs {
			parts = append(parts, escape(k, false)+"="+escape(v, false))
		}
	}
	return strings.Join(parts, "&")
}

// escapePath encodes a key for the URL path: every byte but unreserved ones and '/'.
func escapePath(s string) string { return escape(s, true) }

func escape(s string, keepSlash bool) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		ch := s[i]
		if ch >= 'A' && ch <= 'Z' || ch >= 'a' && ch <= 'z' || ch >= '0' && ch <= '9' ||
			ch == '-' || ch == '_' || ch == '.' || ch == '~' || (keepSlash && ch == '/') {
			b.WriteByte(ch)
			continue
		}
		fmt.Fprintf(&b, "%%%02X", ch)
	}
	return b.String()
}
