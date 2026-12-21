package exporter

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"io"
	"net/http"
	"time"
)

// TestHandler answers POST /internal/exports/test-destination: the control plane
// asks whether a bucket accepts a write before it saves the destination.
type TestHandler struct {
	Token     string
	NewBucket func(Destination) (Checker, error)
	Metrics   *Metrics
	Timeout   time.Duration
}

// Checker writes and deletes a small object (objstore.Client.Check).
type Checker interface {
	Check(ctx context.Context) error
}

type testResult struct {
	OK    bool    `json:"ok"`
	Error *string `json:"error"`
}

func (h *TestHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if h.Token == "" || subtle.ConstantTimeCompare([]byte(r.Header.Get(TokenHeader)), []byte(h.Token)) != 1 {
		http.Error(w, `{"error":"forbidden"}`, http.StatusUnauthorized)
		return
	}
	var body struct {
		OrganizationID string      `json:"organization_id"`
		Destination    Destination `json:"destination"`
	}
	if err := json.NewDecoder(io.LimitReader(r.Body, 64<<10)).Decode(&body); err != nil {
		http.Error(w, `{"error":"invalid body"}`, http.StatusBadRequest)
		return
	}
	res := testResult{OK: true}
	bucket, err := h.NewBucket(body.Destination)
	if err == nil {
		timeout := h.Timeout
		if timeout <= 0 {
			timeout = 30 * time.Second
		}
		ctx, cancel := context.WithTimeout(r.Context(), timeout)
		err = bucket.Check(ctx)
		cancel()
	}
	if err != nil {
		msg := (&bucketError{err: err}).Error()
		if len(msg) > 300 {
			msg = msg[:300]
		}
		res = testResult{OK: false, Error: &msg}
		h.Metrics.tests.WithLabelValues("failed").Inc()
	} else {
		h.Metrics.tests.WithLabelValues("ok").Inc()
	}
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(res)
}
