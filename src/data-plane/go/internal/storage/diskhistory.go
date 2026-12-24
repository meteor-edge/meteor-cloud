package storage

import (
	"bytes"
	"encoding/json"
	"sort"
	"time"

	"meteorcloud/dataplane/internal/envelope"
)

// Disk changes slowly, and the console shows the latest usage rather than a
// chart. History keeps the first numeric disk sample of each UTC day per
// device. Live usage, rules and the latest MQTT snapshot still see every
// metrics message; only stored history is thinned.
var diskHistoryKeys = []string{"disk_percent", "disk_used_bytes", "disk_total_bytes"}

type diskDaySet map[string]struct{}

func diskDay(t time.Time) string {
	return t.UTC().Format("2006-01-02")
}

func diskDayID(org, device, day string) string {
	return org + "\x00" + device + "\x00" + day
}

func jsonNumber(raw json.RawMessage) bool {
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 {
		return false
	}
	switch raw[0] {
	case '"', '{', '[', 'n', 't', 'f':
		return false
	}
	return true
}

func hasNumericDisk(data json.RawMessage) bool {
	var obj map[string]json.RawMessage
	if json.Unmarshal(data, &obj) != nil {
		return false
	}
	for _, key := range diskHistoryKeys {
		if raw, ok := obj[key]; ok && jsonNumber(raw) {
			return true
		}
	}
	return false
}

func withoutDiskHistory(data json.RawMessage) json.RawMessage {
	var obj map[string]json.RawMessage
	if json.Unmarshal(data, &obj) != nil {
		return data
	}
	for _, key := range diskHistoryKeys {
		delete(obj, key)
	}
	out, err := json.Marshal(obj)
	if err != nil {
		return data
	}
	return out
}

// diskHistoryPayloads returns the JSON to store for each event. Later disk
// samples on the same UTC day lose disk_percent, disk_used_bytes and
// disk_total_bytes. Events are considered in time order so the earliest
// sample of the day is the one kept.
func diskHistoryPayloads(events []*envelope.Event, seen diskDaySet) []json.RawMessage {
	if seen == nil {
		seen = diskDaySet{}
	}
	out := make([]json.RawMessage, len(events))
	order := make([]int, 0, len(events))
	for i, ev := range events {
		out[i] = ev.Data
		if ev != nil && ev.Stream == DeviceMetricsStream && ev.DeviceID != "" && hasNumericDisk(ev.Data) {
			order = append(order, i)
		}
	}
	sort.Slice(order, func(i, j int) bool {
		return events[order[i]].Time.Before(events[order[j]].Time)
	})
	for _, i := range order {
		ev := events[i]
		id := diskDayID(ev.OrganizationID, ev.DeviceID, diskDay(ev.Time))
		if _, ok := seen[id]; ok {
			out[i] = withoutDiskHistory(ev.Data)
			continue
		}
		seen[id] = struct{}{}
	}
	return out
}

func diskHistoryWindow(events []*envelope.Event) (orgs map[string][]string, start, end time.Time, ok bool) {
	orgs = map[string][]string{}
	seenDev := map[string]struct{}{}
	for _, ev := range events {
		if ev == nil || ev.Stream != DeviceMetricsStream || ev.DeviceID == "" || !hasNumericDisk(ev.Data) {
			continue
		}
		key := ev.OrganizationID + "\x00" + ev.DeviceID
		if _, dup := seenDev[key]; !dup {
			seenDev[key] = struct{}{}
			orgs[ev.OrganizationID] = append(orgs[ev.OrganizationID], ev.DeviceID)
		}
		day := ev.Time.UTC().Truncate(24 * time.Hour)
		if start.IsZero() || day.Before(start) {
			start = day
		}
		next := day.Add(24 * time.Hour)
		if end.IsZero() || next.After(end) {
			end = next
		}
	}
	return orgs, start, end, len(orgs) > 0
}
