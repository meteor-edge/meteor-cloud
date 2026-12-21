package objstore

import (
	"bytes"
	"context"
	"crypto/md5"
	"encoding/hex"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"meteorcloud/dataplane/internal/outbound"
)

// The GET Object example of the AWS SigV4 documentation ("Example: GET Object").
func TestSignatureMatchesTheAWSExample(t *testing.T) {
	req, _ := http.NewRequest(http.MethodGet, "https://examplebucket.s3.amazonaws.com/test.txt", nil)
	req.Header.Set("Range", "bytes=0-9")
	at := time.Date(2013, 5, 24, 0, 0, 0, 0, time.UTC)
	signRequest(req, "/test.txt", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
		"us-east-1", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", at)
	want := "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, " +
		"SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, " +
		"Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
	if got := req.Header.Get("Authorization"); got != want {
		t.Fatalf("Authorization\n got %s\nwant %s", got, want)
	}
}

func TestEscapeAndQuery(t *testing.T) {
	if got := escapePath("a b/c+d/é=1.parquet"); got != "a%20b/c%2Bd/%C3%A9%3D1.parquet" {
		t.Fatalf("escapePath = %s", got)
	}
	q := map[string][]string{"uploadId": {"x/y"}, "partNumber": {"2"}, "uploads": {""}}
	if got := canonicalQuery(q); got != "partNumber=2&uploadId=x%2Fy&uploads=" {
		t.Fatalf("canonicalQuery = %s", got)
	}
}

func TestObjectURLStyles(t *testing.T) {
	path, _ := New(Config{Endpoint: "http://minio:9000/", Bucket: "lake", AccessKeyID: "a", SecretAccessKey: "b", PathStyle: true}, nil)
	u, canon := path.objectURL("p/x y.parquet")
	if u.String() != "http://minio:9000/lake/p/x%20y.parquet" || canon != "/lake/p/x%20y.parquet" {
		t.Fatalf("path style: %s %s", u, canon)
	}
	virt, _ := New(Config{Endpoint: "https://s3.eu-central-1.amazonaws.com", Bucket: "lake", AccessKeyID: "a", SecretAccessKey: "b"}, nil)
	u, canon = virt.objectURL("p/x.parquet")
	if u.String() != "https://lake.s3.eu-central-1.amazonaws.com/p/x.parquet" || canon != "/p/x.parquet" {
		t.Fatalf("virtual host style: %s %s", u, canon)
	}
	if virt.Key("/a/b") != "a/b" {
		t.Fatal("key without prefix")
	}
	prefixed, _ := New(Config{Endpoint: "http://m:9000", Bucket: "lake", Prefix: "/meteor/", AccessKeyID: "a", SecretAccessKey: "b"}, nil)
	if prefixed.Key("x.parquet") != "meteor/x.parquet" {
		t.Fatal("key with prefix")
	}
}

func TestNewRefusesBadConfig(t *testing.T) {
	for _, cfg := range []Config{
		{Endpoint: "ftp://x", Bucket: "b", AccessKeyID: "a", SecretAccessKey: "s"},
		{Endpoint: "https://u:p@x", Bucket: "b", AccessKeyID: "a", SecretAccessKey: "s"},
		{Endpoint: "https://x/path", Bucket: "b", AccessKeyID: "a", SecretAccessKey: "s"},
		{Endpoint: "https://x", AccessKeyID: "a", SecretAccessKey: "s"},
	} {
		if _, err := New(cfg, nil); err == nil {
			t.Fatalf("New(%+v) accepted", cfg)
		}
	}
}

// fakeS3 is a minimal path-style S3: it checks every signature with the same
// keys and keeps objects and multipart uploads in memory.
type fakeS3 struct {
	t        *testing.T
	mu       sync.Mutex
	objects  map[string][]byte
	uploads  map[string]map[int][]byte
	aborted  []string
	requests []string
	failPart int // answer this part number with a 500 once per attempt count below
	failLeft int
	deny     bool // answer every request AccessDenied
	region   string
}

func newFake(t *testing.T) (*fakeS3, *httptest.Server) {
	f := &fakeS3{t: t, objects: map[string][]byte{}, uploads: map[string]map[int][]byte{}, region: "us-east-1"}
	return f, httptest.NewServer(f)
}

func (f *fakeS3) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	f.mu.Lock()
	defer f.mu.Unlock()
	f.requests = append(f.requests, r.Method+" "+r.URL.RawQuery)
	// Verify the signature by signing a copy the same way.
	check := r.Clone(context.Background())
	check.URL.Host = r.Host
	auth := r.Header.Get("Authorization")
	check.Header = http.Header{}
	for k, v := range r.Header {
		lk := strings.ToLower(k)
		if lk == "authorization" || lk == "user-agent" || lk == "accept-encoding" || lk == "content-length" {
			continue
		}
		check.Header[k] = v
	}
	at, _ := time.Parse("20060102T150405Z", r.Header.Get("X-Amz-Date"))
	signRequest(check, r.URL.EscapedPath(), r.Header.Get("X-Amz-Content-Sha256"), f.region, "AKID", "SECRET", at)
	if check.Header.Get("Authorization") != auth {
		f.t.Errorf("bad signature for %s %s", r.Method, r.URL)
		writeErr(w, 403, "SignatureDoesNotMatch")
		return
	}
	if f.deny {
		writeErr(w, 403, "AccessDenied")
		return
	}
	key := strings.TrimPrefix(r.URL.Path, "/lake/")
	q := r.URL.Query()
	switch {
	case r.Method == http.MethodPut && q.Get("uploadId") != "":
		n, _ := strconv.Atoi(q.Get("partNumber"))
		if n == f.failPart && f.failLeft > 0 {
			f.failLeft--
			writeErr(w, 500, "InternalError")
			return
		}
		f.uploads[q.Get("uploadId")][n] = body
		sum := md5.Sum(body)
		w.Header().Set("ETag", `"`+hex.EncodeToString(sum[:])+`"`)
	case r.Method == http.MethodPut:
		f.objects[key] = body
		w.Header().Set("ETag", `"x"`)
	case r.Method == http.MethodPost && q.Has("uploads"):
		id := fmt.Sprintf("upload-%d", len(f.uploads)+1)
		f.uploads[id] = map[int][]byte{}
		fmt.Fprintf(w, "<InitiateMultipartUploadResult><UploadId>%s</UploadId></InitiateMultipartUploadResult>", id)
	case r.Method == http.MethodPost && q.Get("uploadId") != "":
		var done struct {
			Parts []completedPart `xml:"Part"`
		}
		if err := xml.Unmarshal(body, &done); err != nil {
			writeErr(w, 400, "MalformedXML")
			return
		}
		parts := f.uploads[q.Get("uploadId")]
		var all []byte
		for i, p := range done.Parts {
			if p.PartNumber != i+1 {
				writeErr(w, 400, "InvalidPartOrder")
				return
			}
			all = append(all, parts[p.PartNumber]...)
		}
		f.objects[key] = all
		delete(f.uploads, q.Get("uploadId"))
		fmt.Fprint(w, "<CompleteMultipartUploadResult><ETag>\"x\"</ETag></CompleteMultipartUploadResult>")
	case r.Method == http.MethodDelete && q.Get("uploadId") != "":
		f.aborted = append(f.aborted, q.Get("uploadId"))
		delete(f.uploads, q.Get("uploadId"))
		w.WriteHeader(204)
	case r.Method == http.MethodDelete:
		delete(f.objects, key)
		w.WriteHeader(204)
	default:
		writeErr(w, 405, "MethodNotAllowed")
	}
}

func writeErr(w http.ResponseWriter, status int, code string) {
	w.WriteHeader(status)
	fmt.Fprintf(w, "<Error><Code>%s</Code><Message>secret internal detail</Message></Error>", code)
}

func client(t *testing.T, srv *httptest.Server) *Client {
	c, err := New(Config{Endpoint: srv.URL, Bucket: "lake", Prefix: "meteor", PathStyle: true, AccessKeyID: "AKID", SecretAccessKey: "SECRET"},
		outbound.Options{AllowPrivate: true}.Client())
	if err != nil {
		t.Fatal(err)
	}
	c.SetPartSize(1024)
	c.backoff = time.Millisecond
	return c
}

func TestSmallUploadIsOnePut(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	c := client(t, srv)
	n, err := c.Upload(context.Background(), c.Key("a/x.parquet"), strings.NewReader("hello"), "application/vnd.apache.parquet")
	if err != nil || n != 5 {
		t.Fatalf("Upload = %d, %v", n, err)
	}
	if string(f.objects["meteor/a/x.parquet"]) != "hello" || len(f.requests) != 1 {
		t.Fatalf("objects %v requests %v", f.objects, f.requests)
	}
}

func TestLargeUploadIsMultipart(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	c := client(t, srv)
	for _, size := range []int{1024, 1025, 3 * 1024, 3*1024 + 7} {
		data := bytes.Repeat([]byte("0123456789abcdef"), size/16+1)[:size]
		key := c.Key(fmt.Sprintf("big-%d.parquet", size))
		n, err := c.Upload(context.Background(), key, bytes.NewReader(data), "")
		if err != nil || n != int64(size) {
			t.Fatalf("size %d: Upload = %d, %v", size, n, err)
		}
		if !bytes.Equal(f.objects[key], data) {
			t.Fatalf("size %d: stored %d bytes", size, len(f.objects[key]))
		}
	}
	if len(f.uploads) != 0 {
		t.Fatalf("multipart uploads left open: %v", f.uploads)
	}
}

func TestPartIsRetriedAndFailedUploadIsAborted(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	c := client(t, srv)
	data := bytes.Repeat([]byte("x"), 3000)

	f.failPart, f.failLeft = 2, 1 // one 500, then success
	if _, err := c.Upload(context.Background(), c.Key("retry.parquet"), bytes.NewReader(data), ""); err != nil {
		t.Fatalf("one 500 should be retried: %v", err)
	}

	f.failPart, f.failLeft = 2, 100
	_, err := c.Upload(context.Background(), c.Key("fails.parquet"), bytes.NewReader(data), "")
	var se *Error
	if !errors.As(err, &se) || se.Code != "InternalError" || !se.Retryable() {
		t.Fatalf("err = %v", err)
	}
	if _, ok := f.objects["meteor/fails.parquet"]; ok || len(f.aborted) != 1 || len(f.uploads) != 0 {
		t.Fatalf("failed upload left data: objects=%v aborted=%v uploads=%v", f.objects, f.aborted, f.uploads)
	}
}

func TestErrorsKeepOnlyTheCode(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	c := client(t, srv)
	f.deny = true
	err := c.Check(context.Background())
	var se *Error
	if !errors.As(err, &se) || se.Status != 403 || se.Code != "AccessDenied" || se.Retryable() {
		t.Fatalf("err = %v", err)
	}
	if strings.Contains(err.Error(), "secret internal detail") {
		t.Fatalf("error repeats the response body: %v", err)
	}
	if len(f.requests) != 1 {
		t.Fatalf("a 403 is not retried: %v", f.requests)
	}
}

func TestCheckWritesAndDeletes(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	c := client(t, srv)
	if err := c.Check(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(f.objects) != 0 {
		t.Fatalf("check object left behind: %v", f.objects)
	}
	var methods []string
	for _, r := range f.requests {
		methods = append(methods, strings.Fields(r)[0])
	}
	sort.Strings(methods)
	if strings.Join(methods, ",") != "DELETE,PUT" {
		t.Fatalf("requests %v", f.requests)
	}
}

func TestGuardRefusesPrivateAddresses(t *testing.T) {
	_, srv := newFake(t)
	defer srv.Close()
	c, _ := New(Config{Endpoint: srv.URL, Bucket: "lake", PathStyle: true, AccessKeyID: "AKID", SecretAccessKey: "SECRET"},
		outbound.Options{What: "bucket", Setting: "EXPORT_ALLOW_PRIVATE_ENDPOINTS"}.Client())
	c.backoff = time.Millisecond
	err := c.Check(context.Background())
	if err == nil || !strings.Contains(err.Error(), "bucket address 127.0.0.1 is not public (set EXPORT_ALLOW_PRIVATE_ENDPOINTS=true") {
		t.Fatalf("err = %v", err)
	}
	if !strings.HasPrefix(err.Error(), "put: bucket address") {
		t.Fatalf("error should be short: %v", err)
	}
}

func TestRedirectIsNotFollowed(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "http://169.254.169.254/latest/meta-data/", http.StatusTemporaryRedirect)
	}))
	defer srv.Close()
	c, _ := New(Config{Endpoint: srv.URL, Bucket: "lake", PathStyle: true, AccessKeyID: "a", SecretAccessKey: "b"},
		outbound.Options{AllowPrivate: true}.Client())
	err := c.PutObject(context.Background(), "k", []byte("x"), "")
	var se *Error
	if !errors.As(err, &se) || se.Code != "Redirect" {
		t.Fatalf("err = %v", err)
	}
}

// The bucket completed the upload but the answer was lost: the retry sees
// NoSuchUpload, and the object being there makes it a success.
func TestLostCompleteAnswerIsASuccess(t *testing.T) {
	f, srv := newFake(t)
	defer srv.Close()
	inner := srv.Config.Handler
	completes := 0
	srv.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost && r.URL.Query().Get("uploadId") != "" {
			completes++
			if completes == 1 {
				inner.ServeHTTP(httptest.NewRecorder(), r) // completes, then the connection drops
				hj, _ := w.(http.Hijacker)
				conn, _, _ := hj.Hijack()
				conn.Close()
				return
			}
			writeErr(w, 404, "NoSuchUpload")
			return
		}
		if r.Method == http.MethodHead {
			f.mu.Lock()
			_, ok := f.objects[strings.TrimPrefix(r.URL.Path, "/lake/")]
			f.mu.Unlock()
			if !ok {
				w.WriteHeader(404)
			}
			return
		}
		inner.ServeHTTP(w, r)
	})
	c := client(t, srv)
	data := bytes.Repeat([]byte("y"), 2500)
	n, err := c.Upload(context.Background(), c.Key("lost.parquet"), bytes.NewReader(data), "")
	if err != nil || n != 2500 || completes != 2 {
		t.Fatalf("Upload = %d, %v (completes %d)", n, err, completes)
	}
}
