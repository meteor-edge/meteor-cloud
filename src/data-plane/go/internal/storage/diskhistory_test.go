package storage

import (
	"context"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func TestDiskHistoryKeepsOneSamplePerUTCDay(t *testing.T) {
	for name, s := range stores(t) {
		t.Run(name, func(t *testing.T) {
			ctx := context.Background()
			org, dev := uuid.NewString(), uuid.NewString()
			day := time.Date(2026, 11, 14, 10, 0, 0, 0, time.UTC)
			batch := []*envelope.Event{
				metricEvent(org, dev, "d1", day, `{"cpu_percent":10,"disk_percent":40,"disk_used_bytes":400,"disk_total_bytes":1000}`),
				metricEvent(org, dev, "d2", day.Add(time.Minute), `{"cpu_percent":20,"disk_percent":41,"disk_used_bytes":410,"disk_total_bytes":1000}`),
				metricEvent(org, dev, "d3", day.Add(24*time.Hour), `{"cpu_percent":30,"disk_percent":42}`),
			}
			if _, err := s.InsertEvents(ctx, batch); err != nil {
				t.Fatal(err)
			}
			got, err := QueryDeviceMetrics(ctx, s, DeviceMetricsQuery{
				OrganizationID: org, DeviceID: dev, Names: []string{"cpu_percent", "disk_percent", "disk_used_bytes"},
				Start: day, End: day.Add(48 * time.Hour), Bucket: 24 * time.Hour,
			})
			if err != nil {
				t.Fatal(err)
			}
			if cpu := got[0].Points; len(cpu) != 2 || cpu[0].Count != 2 || cpu[1].Count != 1 {
				t.Fatalf("cpu still keeps every sample: %+v", cpu)
			}
			disk := got[1].Points
			if len(disk) != 2 || disk[0].Avg != 40 || disk[0].Count != 1 || disk[1].Avg != 42 || disk[1].Count != 1 {
				t.Fatalf("disk history: %+v", disk)
			}
			if used := got[2].Points; len(used) != 1 || used[0].Avg != 400 {
				t.Fatalf("disk bytes follow the same daily sample: %+v", used)
			}
			// A later insert the same day must not add another disk sample.
			if _, err := s.InsertEvents(ctx, []*envelope.Event{
				metricEvent(org, dev, "d4", day.Add(2*time.Hour), `{"cpu_percent":25,"disk_percent":50}`),
			}); err != nil {
				t.Fatal(err)
			}
			got, err = QueryDeviceMetrics(ctx, s, DeviceMetricsQuery{
				OrganizationID: org, DeviceID: dev, Names: []string{"disk_percent"},
				Start: day, End: day.Add(24 * time.Hour), Bucket: time.Hour,
			})
			if err != nil {
				t.Fatal(err)
			}
			if pts := got[0].Points; len(pts) != 1 || pts[0].Avg != 40 {
				t.Fatalf("same-day disk after restart of the batch: %+v", pts)
			}
		})
	}
}
