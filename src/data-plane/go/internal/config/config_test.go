package config

import (
	"strings"
	"testing"

	"meteorcloud/dataplane/internal/storage"
)

func baseEnv(t *testing.T) {
	t.Setenv("DATAPLANE_POLICY_FILE", "/dev/null")
	t.Setenv("DATAPLANE_DATABASE_URL", "postgres://x")
	t.Setenv("DATAPLANE_BUS", "memory")
}

func TestRetentionDefaultsAndOverrides(t *testing.T) {
	baseEnv(t)
	c, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if c.Retention != storage.DefaultRetention() {
		t.Fatalf("defaults: %+v", c.Retention)
	}
	t.Setenv("DATAPLANE_RETENTION_METRICS_DAYS", "14")
	t.Setenv("DATAPLANE_RETENTION_HISTORY_DAYS", "0")
	t.Setenv("DATAPLANE_RETENTION_METRICS_1H_DAYS", "365")
	if c, err = Load(); err != nil {
		t.Fatal(err)
	}
	if c.Retention.MetricsDays != 14 || c.Retention.HistoryDays != 0 || c.Retention.AppDays != 90 || c.Retention.Metrics1hDays != 365 {
		t.Fatalf("overrides: %+v", c.Retention)
	}
}

func TestRetentionRefusesOldAndNegativeSettings(t *testing.T) {
	baseEnv(t)
	t.Setenv("DATAPLANE_RETENTION_DAYS", "0")
	if _, err := Load(); err == nil || !strings.Contains(err.Error(), "DATAPLANE_RETENTION_DAYS was replaced") {
		t.Fatalf("old setting: %v", err)
	}
	t.Setenv("DATAPLANE_RETENTION_DAYS", "")
	t.Setenv("DATAPLANE_RETENTION_APP_DAYS", "-1")
	if _, err := Load(); err == nil || !strings.Contains(err.Error(), "DATAPLANE_RETENTION_APP_DAYS") {
		t.Fatalf("negative: %v", err)
	}
}
