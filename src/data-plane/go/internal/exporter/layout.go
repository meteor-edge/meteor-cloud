package exporter

import (
	"fmt"
	"time"

	"meteorcloud/dataplane/internal/storage"
)

// Root is where every export file goes below the destination's prefix. The
// version lets a later layout live next to this one.
const Root = "meteorcloud/v1"

// ParquetContentType is the media type of Parquet data files.
const ParquetContentType = "application/vnd.apache.parquet"

// ContentType is the media type of data files in a format. CSV files are
// gzipped objects, not text served with Content-Encoding.
func ContentType(format string) string {
	if format == storage.ExportCSV {
		return "application/gzip"
	}
	return ParquetContentType
}

// FileFormat is the export's data file format (parquet when not set).
func (e *Export) FileFormat() string {
	if e.Format == storage.ExportCSV {
		return storage.ExportCSV
	}
	return storage.ExportParquet
}

func extension(format string) string {
	if format == storage.ExportCSV {
		return ".csv.gz"
	}
	return ".parquet"
}

// Window is one export period [Start, End) of arrival time (received_at), UTC.
type Window struct {
	Start, End time.Time
}

// Length is the window length of a schedule.
func Length(schedule string) time.Duration {
	if schedule == "daily" {
		return 24 * time.Hour
	}
	return time.Hour
}

// Floor is the start of the window that holds t.
func Floor(t time.Time, schedule string) time.Time {
	return t.UTC().Truncate(Length(schedule))
}

// partition is the Hive-style date path of a window: dt=YYYY-MM-DD[/hour=HH].
func partition(w Window, schedule string) string {
	if schedule == "daily" {
		return "dt=" + w.Start.Format("2006-01-02")
	}
	return "dt=" + w.Start.Format("2006-01-02") + "/hour=" + w.Start.Format("15")
}

func windowTag(w Window, schedule string) string {
	if schedule == "daily" {
		return w.Start.Format("20060102")
	}
	return w.Start.Format("20060102T15")
}

// DataKey is the key of file n (from 0) of one application stream in a window,
// relative to the destination prefix. The same window always gives the same
// names, so writing a window again replaces its files instead of adding copies.
func DataKey(e *Export, w Window, applicationID, stream string, n int) string {
	return fmt.Sprintf("%s/app_events/org=%s/app=%s/stream=%s/%s/part-%s-%s-%03d%s",
		Root, e.OrganizationID, applicationID, stream, partition(w, e.Schedule), shortID(e.ID), windowTag(w, e.Schedule), n,
		extension(e.FileFormat()))
}

// ManifestKey is written last for every window, empty windows included.
func ManifestKey(e *Export, w Window) string {
	return fmt.Sprintf("%s/_manifests/export=%s/%s/manifest.json", Root, e.ID, partition(w, e.Schedule))
}

func shortID(id string) string {
	if len(id) > 8 {
		return id[:8]
	}
	return id
}
