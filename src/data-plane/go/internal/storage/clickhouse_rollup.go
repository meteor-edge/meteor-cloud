package storage

import (
	"context"
	"fmt"
	"time"
)

// Hourly device metrics in ClickHouse.
//
// device_metrics_1h holds the min, max, sum and count of every metric key per
// device and hour. 7- and 30-day charts read it instead of 60 per-minute rows an
// hour, and it is kept long after the per-minute rows are gone (ClassMetrics1h).
//
// The retention job fills it (rollup), not a materialized view: a view sees every
// insert before ReplacingMergeTree folds duplicates, so a redelivered snapshot
// would count twice. Each run reads device_metrics FINAL for the hours that ended
// at least rollupGrace ago, and rolls the last rollupRedo hours again so that
// snapshots arriving late are counted. A snapshot later than that stays in
// device_metrics but is missing from the summary. A re-rolled hour replaces the
// earlier row (ReplacingMergeTree, version rolled_at).
//
// retention_progress keeps the end of the newest hour rolled up (the watermark),
// so a restart carries on where it stopped. Expire never drops a raw partition
// holding hours past the watermark, and reads use the hourly table only for hours
// before it.

const (
	rollupJob   = "device_metrics_1h"
	rollupGrace = 10 * time.Minute
	rollupRedo  = 6 * time.Hour
	// Hours rolled by one INSERT when catching up (first start, long downtime);
	// bounds the memory of one GROUP BY.
	rollupChunk = 24 * time.Hour
)

func clickhouseDeviceMetrics1hDDL(db string) string {
	return `CREATE TABLE IF NOT EXISTS ` + db + `.device_metrics_1h (
	organization_id String,
	device_id       String,
	name            LowCardinality(String),
	hour            DateTime('UTC') CODEC(DoubleDelta, ZSTD(1)),
	min_value       Float64 CODEC(Gorilla, ZSTD(1)),
	max_value       Float64 CODEC(Gorilla, ZSTD(1)),
	sum_value       Float64 CODEC(Gorilla, ZSTD(1)),
	samples         UInt32,
	rolled_at       DateTime64(6, 'UTC')
) ENGINE = ReplacingMergeTree(rolled_at)
PARTITION BY toStartOfMonth(hour)
ORDER BY (organization_id, device_id, name, hour)`
}

func clickhouseProgressDDL(db string) string {
	return `CREATE TABLE IF NOT EXISTS ` + db + `.retention_progress (
	job        LowCardinality(String),
	done_until DateTime64(6, 'UTC')
) ENGINE = ReplacingMergeTree(done_until)
ORDER BY job`
}

// rolledUntil returns the watermark: hours before it are in device_metrics_1h.
// Zero when nothing has been rolled up yet.
func (c *ClickHouse) rolledUntil(ctx context.Context) (time.Time, error) {
	us, err := c.queryInt(ctx, "SELECT toInt64(toUnixTimestamp64Micro(max(done_until))) AS n FROM "+c.database+
		".retention_progress WHERE job = {job:String}", map[string]string{"job": rollupJob})
	if err != nil || us <= 0 {
		return time.Time{}, err
	}
	return time.UnixMicro(us).UTC(), nil
}

// rollup summarizes every finished hour up to now-rollupGrace that is not rolled
// up yet, plus the last rollupRedo hours again. The first run starts at the
// oldest raw row kept. It returns the watermark reached, also after an error.
func (c *ClickHouse) rollup(ctx context.Context, now time.Time) (time.Time, error) {
	db := c.database
	target := now.Add(-rollupGrace).Truncate(time.Hour)
	done, err := c.rolledUntil(ctx)
	if err != nil {
		return time.Time{}, err
	}
	from := target.Add(-rollupRedo)
	if done.IsZero() {
		us, err := c.queryInt(ctx, "SELECT toInt64(toUnixTimestamp64Micro(min(ts))) AS n FROM "+db+".device_metrics", nil)
		if err != nil {
			return done, err
		}
		if oldest := time.UnixMicro(us).UTC().Truncate(time.Hour); us > 0 && oldest.Before(from) {
			from = oldest
		}
	} else if done.Before(from) {
		from = done
	}
	// Duplicates share a weekly partition (the week comes from ts), so FINAL
	// need not merge across partitions.
	settings := map[string]string{"do_not_merge_across_partitions_select_final": "1"}
	for start := from; start.Before(target); {
		end := start.Add(rollupChunk)
		if end.After(target) {
			end = target
		}
		p := map[string]string{"start": chTime(start), "end": chTime(end)}
		if err := c.exec(ctx, `INSERT INTO `+db+`.device_metrics_1h
			(organization_id, device_id, name, hour, min_value, max_value, sum_value, samples, rolled_at)
			SELECT organization_id, device_id, name, toStartOfHour(ts) AS h, min(value), max(value), sum(value), count(), now64(6)
			FROM `+db+`.device_metrics FINAL
			WHERE ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}
			GROUP BY organization_id, device_id, name, h`, p, settings); err != nil {
			return done, fmt.Errorf("roll up %s: %w", start.Format(time.RFC3339), err)
		}
		if end.After(done) {
			if err := c.exec(ctx, "INSERT INTO "+db+".retention_progress (job, done_until) VALUES ({job:String}, {end:DateTime64(6, 'UTC')})",
				map[string]string{"job": rollupJob, "end": chTime(end)}, nil); err != nil {
				return done, err
			}
			done = end
		}
		start = end
	}
	return done, nil
}

// hourlyRange returns the whole hours of [start, end) that device_metrics_1h can
// answer: inside the window and before the watermark. ok is false when the
// query reads raw rows only: buckets that are not whole hours, an open window, or
// nothing rolled up.
func hourlyRange(start, end time.Time, bucket time.Duration, rolled time.Time) (from, to time.Time, ok bool) {
	if bucket%time.Hour != 0 || start.IsZero() || end.IsZero() || rolled.IsZero() {
		return time.Time{}, time.Time{}, false
	}
	from = start.Truncate(time.Hour)
	if from.Before(start) {
		from = from.Add(time.Hour)
	}
	to = end.Truncate(time.Hour)
	if rolled.Before(to) {
		to = rolled
	}
	return from, to, from.Before(to)
}

// rolledFor reads the watermark only when a query could use the hourly table.
func (c *ClickHouse) rolledFor(ctx context.Context, bucket time.Duration) (time.Time, error) {
	if bucket%time.Hour != 0 {
		return time.Time{}, nil
	}
	return c.rolledUntil(ctx)
}
