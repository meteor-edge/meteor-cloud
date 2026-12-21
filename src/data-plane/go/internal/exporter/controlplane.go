// Package exporter runs data exports: it writes each organization's application
// events, one time window at a time, as Parquet files to the organization's own
// S3-compatible bucket (docs/data-plane/exports.md). The control plane says which
// exports run (a snapshot it serves); this package reports back how far each got.
package exporter

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"meteorcloud/dataplane/internal/storage"
)

// Destination is where an export writes (an S3-compatible bucket).
type Destination struct {
	EndpointURL     string `json:"endpoint_url"`
	Region          string `json:"region"`
	Bucket          string `json:"bucket"`
	Prefix          string `json:"prefix"`
	PathStyle       bool   `json:"path_style"`
	AccessKeyID     string `json:"access_key_id"`
	SecretAccessKey string `json:"secret_access_key"`
}

// Export is one running export from the control plane's snapshot.
type Export struct {
	ID             string     `json:"id"`
	OrganizationID string     `json:"organization_id"`
	DestinationID  string     `json:"destination_id"`
	ApplicationIDs []string   `json:"application_ids"`
	Streams        []string   `json:"streams"`
	Schedule       string     `json:"schedule"` // hourly | daily
	State          string     `json:"state"`    // active | failing
	StartAt        time.Time  `json:"start_at"`
	ExportedUntil  *time.Time `json:"exported_until"`
	Generation     int64      `json:"generation"` // raised by a re-export (watermark moved back)
	Format         string     `json:"format"`     // parquet (also when empty) | csv
	// Columns are payload fields written as typed columns; IncludeData nil means true.
	Columns     []storage.ExportField `json:"columns"`
	IncludeData *bool                 `json:"include_data"`
	HashSalt    string                `json:"hash_salt"`
	Destination Destination           `json:"destination"`
}

// Snapshot is GET /internal/exports/snapshot.
type Snapshot struct {
	Version string   `json:"version"`
	Exports []Export `json:"exports"`
	// Holds are running exports the worker cannot run now (their key is unreadable):
	// retention still waits for what they have not written.
	Holds []Hold `json:"holds"`
}

// Hold is a running export the worker cannot run: everything received before Since is exported.
type Hold struct {
	ID    string    `json:"id"`
	Since time.Time `json:"since"`
}

// TokenHeader carries EXPORT_WORKER_TOKEN between the control plane and the worker.
const TokenHeader = "X-Export-Worker-Token"

// ControlPlane reads the snapshot and reports progress.
type ControlPlane struct {
	BaseURL string
	Token   string
	HTTP    *http.Client

	etag string
	last *Snapshot
}

// Snapshot returns the current exports, asking only for changes (ETag). On an
// error the last good snapshot is kept by the caller.
func (c *ControlPlane) Snapshot(ctx context.Context) (*Snapshot, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(c.BaseURL, "/")+"/internal/exports/snapshot", nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set(TokenHeader, c.Token)
	if c.etag != "" && c.last != nil {
		req.Header.Set("If-None-Match", c.etag)
	}
	resp, err := c.client().Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusNotModified:
		return c.last, nil
	case http.StatusOK:
	default:
		return nil, fmt.Errorf("export snapshot: HTTP %d", resp.StatusCode)
	}
	var s Snapshot
	if err := json.NewDecoder(io.LimitReader(resp.Body, 64<<20)).Decode(&s); err != nil {
		return nil, fmt.Errorf("export snapshot: %w", err)
	}
	c.etag, c.last = resp.Header.Get("ETag"), &s
	return &s, nil
}

// Progress reports one finished window.
func (c *ControlPlane) Progress(ctx context.Context, exportID string, generation int64, until time.Time, rows, bytes, files int64) error {
	return c.post(ctx, "/internal/exports/"+exportID+"/progress",
		map[string]any{"exported_until": until.UTC().Format(time.RFC3339Nano), "rows": rows, "bytes": bytes, "files": files,
			"generation": generation})
}

// Failure reports a window that could not be written; message is shown to users.
func (c *ControlPlane) Failure(ctx context.Context, exportID, message string) error {
	if len(message) > 1000 {
		message = message[:1000]
	}
	return c.post(ctx, "/internal/exports/"+exportID+"/failure", map[string]any{"error": message})
}

// ErrExportGone is a report for an export the control plane no longer has.
var ErrExportGone = errors.New("export no longer exists")

func (c *ControlPlane) post(ctx context.Context, path string, body any) error {
	data, err := json.Marshal(body)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimRight(c.BaseURL, "/")+path, bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set(TokenHeader, c.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.client().Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
	if resp.StatusCode == http.StatusNotFound {
		return ErrExportGone
	}
	if resp.StatusCode/100 != 2 {
		return fmt.Errorf("%s: HTTP %d", path, resp.StatusCode)
	}
	return nil
}

func (c *ControlPlane) client() *http.Client {
	if c.HTTP != nil {
		return c.HTTP
	}
	return &http.Client{Timeout: 30 * time.Second}
}
