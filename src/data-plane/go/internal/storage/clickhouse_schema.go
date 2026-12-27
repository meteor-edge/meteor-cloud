package storage

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// ClickHouse schema: versioned, safe to apply from several services.
//
// Every service that opens ClickHouse (the data API, clickhouse-writer) brings
// the schema to the version it was built for. Versions are recorded in
// schema_migrations and a schema_lock table lets one process at a time migrate,
// so the services never fight over a table definition.
//
// Version 1 (retention, docs/data-plane/operations.md#data-retention):
//   - events gets a retention_class column (StreamClass, set on insert) and is
//     partitioned by (retention_class, week), so expired data goes by dropping
//     whole partitions;
//   - device_metrics loses event_id (most of its size) and is partitioned by
//     week; ts gets DoubleDelta;
//   - no table TTL: the retention job (Expire) deletes old data.
//
// Upgrading a database from before version 1 copies the tables into the new
// layout and swaps them in (migrateToV1). Writes that arrive during the copy are
// caught up afterwards.
//
// Version 2 adds device_metrics_1h and retention_progress (clickhouse_rollup.go).
// They start empty; the next retention run fills the summaries from the raw rows
// kept.
//
// Version 3 adds app_metrics, the numeric fields of app events, with its view.
// The retention job copies the app events kept from before it
// (clickhouse_app_metrics.go).
//
// Version 4 adds export_hold: how far data exports got, so retention keeps app
// events until they are exported (clickhouse_export.go).
//
// Version 5 adds metric_latest, the newest value of every metric per device, with
// a view on device_metrics and one on app_metrics. The retention job adds the
// metrics stored before it (clickhouse_metric_latest.go).

const clickhouseSchemaVersion = 5

// retentionClassExpr is StreamClass in SQL. It is only the column default, for
// rows copied by a migration: InsertEvents sets the class itself, so changing
// eventClasses needs no schema change (rows already stored keep their class).
func retentionClassExpr() string {
	var b strings.Builder
	b.WriteString("multiIf(")
	for _, c := range eventClasses {
		quoted := make([]string, len(c.streams))
		for i, s := range c.streams {
			quoted[i] = "'" + s + "'"
		}
		fmt.Fprintf(&b, "stream IN (%s), '%s', ", strings.Join(quoted, ", "), c.class)
	}
	b.WriteString("'" + string(ClassApp) + "')")
	return b.String()
}

// eventColumns are the columns of events that rows are copied with
// (retention_class comes from its default).
const eventColumns = `organization_id, event_id, stream, kind, type, application_id, application, device_id,
	environment, ts, received_at, seq, schema_version, data`

func clickhouseEventsDDL(table string) string {
	return `CREATE TABLE IF NOT EXISTS ` + table + ` (
	organization_id String,
	event_id        String,
	stream          LowCardinality(String),
	kind            LowCardinality(String),
	type            LowCardinality(String),
	application_id  String,
	application     LowCardinality(String),
	device_id       String,
	environment     LowCardinality(String),
	ts              DateTime64(6, 'UTC'),
	received_at     DateTime64(6, 'UTC'),
	seq             Nullable(Int64),
	schema_version  UInt16,
	data            String CODEC(ZSTD(3)),
	retention_class LowCardinality(String) DEFAULT ` + retentionClassExpr() + `,
	PROJECTION by_id (SELECT organization_id, event_id ORDER BY organization_id, event_id)
) ENGINE = MergeTree
PARTITION BY (retention_class, toMonday(ts))
ORDER BY (organization_id, stream, ts, event_id)`
}

func clickhouseDeviceMetricsDDL(table string) string {
	return `CREATE TABLE IF NOT EXISTS ` + table + ` (
	organization_id String,
	device_id       String,
	name            LowCardinality(String),
	ts              DateTime64(6, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
	value           Float64 CODEC(Gorilla, ZSTD(1))
) ENGINE = ReplacingMergeTree
PARTITION BY toMonday(ts)
ORDER BY (organization_id, device_id, name, ts)`
}

// ensureSchema brings the database to clickhouseSchemaVersion. A process that
// starts while another one migrates waits for its lock.
func (c *ClickHouse) ensureSchema(ctx context.Context) error {
	if err := c.exec(ctx, "CREATE DATABASE IF NOT EXISTS "+c.database, nil, nil); err != nil {
		return fmt.Errorf("create database: %w", err)
	}
	if err := c.exec(ctx, "CREATE TABLE IF NOT EXISTS "+c.database+
		".schema_migrations (version UInt32, applied_at DateTime64(6, 'UTC')) ENGINE = MergeTree ORDER BY version", nil, nil); err != nil {
		return err
	}
	for {
		v, err := c.schemaVersion(ctx)
		if err != nil {
			return err
		}
		if v >= clickhouseSchemaVersion {
			return nil
		}
		got, err := c.lockSchema(ctx)
		if err != nil {
			return err
		}
		if got {
			// Keep the lock fresh while migrating, so a process that died is
			// noticed within minutes and a long copy is never taken over.
			hctx, stopBeat := context.WithCancel(ctx)
			go c.heartbeatLock(hctx)
			err := c.migrate(ctx, v)
			stopBeat()
			if uerr := c.exec(context.WithoutCancel(ctx), "DROP TABLE IF EXISTS "+c.database+".schema_lock", nil, nil); err == nil {
				err = uerr
			}
			return err
		}
		// Another replica is migrating: wait and look again.
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(2 * time.Second):
		}
	}
}

// schemaVersion returns the newest applied version, 0 for none.
func (c *ClickHouse) schemaVersion(ctx context.Context) (int, error) {
	v, err := c.queryInt(ctx, "SELECT max(version) AS n FROM "+c.database+".schema_migrations", nil)
	return int(v), err
}

// The process holding the schema lock adds a row every lockBeat; a lock without
// one for lockStale belongs to a process that died, and is taken over.
const (
	lockBeat  = 20 * time.Second
	lockStale = 2 * time.Minute
)

// lockSchema creates the lock table; CREATE without IF NOT EXISTS fails for every
// process but one. A stale lock is removed and taken.
func (c *ClickHouse) lockSchema(ctx context.Context) (bool, error) {
	err := c.exec(ctx, "CREATE TABLE "+c.database+".schema_lock (at DateTime) ENGINE = MergeTree ORDER BY tuple()", nil, nil)
	if err == nil {
		return true, c.exec(ctx, "INSERT INTO "+c.database+".schema_lock VALUES (now())", nil, nil)
	}
	if !strings.Contains(err.Error(), "already exists") {
		return false, err
	}
	// Seconds since the last beat, or since the table was made if it has none yet.
	age, qerr := c.queryInt(ctx, `SELECT toInt64(now() - greatest(
			(SELECT max(at) FROM `+c.database+`.schema_lock),
			(SELECT metadata_modification_time FROM system.tables WHERE database = {db:String} AND name = 'schema_lock'))) AS n`,
		map[string]string{"db": c.database})
	if qerr != nil {
		return false, qerr
	}
	if age > int64(lockStale.Seconds()) {
		if err := c.exec(ctx, "DROP TABLE IF EXISTS "+c.database+".schema_lock", nil, nil); err != nil {
			return false, err
		}
	}
	return false, nil
}

func (c *ClickHouse) heartbeatLock(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(lockBeat):
		}
		_ = c.exec(ctx, "INSERT INTO "+c.database+".schema_lock VALUES (now())", nil, nil)
	}
}

func (c *ClickHouse) migrate(ctx context.Context, from int) error {
	if from < 1 {
		if err := c.migrateToV1(ctx); err != nil {
			return fmt.Errorf("schema version 1: %w", err)
		}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".schema_migrations (version, applied_at) VALUES (1, now64(6))", nil, nil); err != nil {
			return err
		}
	}
	if from < 2 {
		for _, ddl := range []string{clickhouseDeviceMetrics1hDDL(c.database), clickhouseProgressDDL(c.database)} {
			if err := c.exec(ctx, ddl, nil, nil); err != nil {
				return fmt.Errorf("schema version 2: %w", err)
			}
		}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".schema_migrations (version, applied_at) VALUES (2, now64(6))", nil, nil); err != nil {
			return err
		}
	}
	if from < 3 {
		if err := c.migrateToV3(ctx); err != nil {
			return fmt.Errorf("schema version 3: %w", err)
		}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".schema_migrations (version, applied_at) VALUES (3, now64(6))", nil, nil); err != nil {
			return err
		}
	}
	if from < 4 {
		if err := c.exec(ctx, clickhouseExportHoldDDL(c.database), nil, nil); err != nil {
			return fmt.Errorf("schema version 4: %w", err)
		}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".schema_migrations (version, applied_at) VALUES (4, now64(6))", nil, nil); err != nil {
			return err
		}
	}
	if from < 5 {
		if err := c.migrateToV5(ctx); err != nil {
			return fmt.Errorf("schema version 5: %w", err)
		}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".schema_migrations (version, applied_at) VALUES (5, now64(6))", nil, nil); err != nil {
			return err
		}
	}
	return nil
}

// migrateToV1 creates the version 1 tables, or converts a database from before
// it. Every step can run again after a crash: a table already in the new layout
// is left alone, and the catch-up skips rows that are already there.
func (c *ClickHouse) migrateToV1(ctx context.Context) error {
	db := c.database
	oldEvents, oldMetrics := db+".events_before_v1", db+".device_metrics_before_v1"
	// No copy of metrics while tables are swapped; the view comes back on the new tables.
	if err := c.exec(ctx, "DROP VIEW IF EXISTS "+db+".device_metrics_mv", nil, nil); err != nil {
		return err
	}
	if err := c.convert(ctx, "events", clickhouseEventsDDL, eventColumns,
		func(cols map[string]bool) bool { return cols["retention_class"] }); err != nil {
		return err
	}
	if err := c.convert(ctx, "device_metrics", clickhouseDeviceMetricsDDL, "organization_id, device_id, name, ts, value",
		func(cols map[string]bool) bool { return !cols["event_id"] }); err != nil {
		return err
	}
	// Fill device_metrics from the snapshots kept: it adds the snapshot rows that
	// older metrics lack, and fills a table that did not exist before. Rows that
	// are already there fold into one. Nothing to do on a fresh install.
	snapshots := "AND retention_class = '" + string(ClassMetricSnapshots) + "' " // prunes to the metrics partitions
	if err := c.exec(ctx, "INSERT INTO "+db+".device_metrics "+c.deviceMetricsSelect(snapshots), nil, bulkInsert); err != nil {
		return fmt.Errorf("fill device_metrics: %w", err)
	}
	view := "CREATE MATERIALIZED VIEW IF NOT EXISTS " + db + ".device_metrics_mv TO " + db + ".device_metrics AS " + c.deviceMetricsSelect("")
	if err := c.exec(ctx, view, nil, nil); err != nil {
		return err
	}
	// Catch up what reached the old events table while it was being copied: those
	// events, and the metrics of everything stored since the view was dropped.
	hadOld, err := c.tableExists(ctx, "events_before_v1")
	if err != nil {
		return err
	}
	if hadOld {
		since, err := c.copyStarted(ctx)
		if err != nil {
			return err
		}
		p := map[string]string{"since": chTime(since)}
		after := " received_at >= {since:DateTime64(6, 'UTC')}"
		if err := c.exec(ctx, "INSERT INTO "+db+".events ("+eventColumns+") SELECT "+eventColumns+" FROM "+oldEvents+
			" WHERE"+after+" AND (organization_id, event_id) NOT IN (SELECT organization_id, event_id FROM "+db+".events WHERE"+after+")",
			p, bulkInsert); err != nil {
			return fmt.Errorf("catch-up: %w", err)
		}
		// Rows already copied fold into one in ReplacingMergeTree.
		if err := c.exec(ctx, "INSERT INTO "+db+".device_metrics "+c.deviceMetricsSelect(snapshots+"AND"+after), p, bulkInsert); err != nil {
			return fmt.Errorf("metrics catch-up: %w", err)
		}
	}
	for _, t := range []string{oldEvents, oldMetrics, db + ".device_metrics_backfill"} {
		if err := c.exec(ctx, "DROP TABLE IF EXISTS "+t, nil, nil); err != nil {
			return err
		}
	}
	return nil
}

// copyMark is the table comment that records when the copy of events began, so
// the catch-up after the swap starts there.
const copyMark = "v1 copy started at "

// copyStarted reads the copy mark from events. Without one (a table swapped by
// hand, or an older build) the catch-up looks at the whole old table.
func (c *ClickHouse) copyStarted(ctx context.Context) (time.Time, error) {
	us, err := c.queryInt(ctx, `SELECT toInt64OrZero(replaceOne(comment, {mark:String}, '')) AS n FROM system.tables
		WHERE database = {db:String} AND name = 'events' AND startsWith(comment, {mark:String})`,
		map[string]string{"db": c.database, "mark": copyMark})
	return time.UnixMicro(us).UTC(), err
}

// bulkInsert lets one INSERT ... SELECT of a migration write any number of weekly
// partitions (the default limit is 100).
var bulkInsert = map[string]string{"max_partitions_per_insert_block": "0"}

// convert creates table in the new layout. If an older table is there (current
// says it is not in the new layout), its columns are copied into the new table,
// the two are swapped, and the old one is left as <table>_before_v1 for the
// catch-up.
func (c *ClickHouse) convert(ctx context.Context, table string, ddl func(string) string, cols string,
	current func(cols map[string]bool) bool) error {
	db := c.database
	staging, before := table+"_v1", table+"_before_v1"
	exists, err := c.tableExists(ctx, table)
	if err != nil || !exists {
		if err == nil {
			err = c.exec(ctx, ddl(db+"."+table), nil, nil)
		}
		return err
	}
	have, err := c.columns(ctx, table)
	if err != nil {
		return err
	}
	if current(have) {
		// Already converted. A crash right after the swap leaves the old table
		// under the staging name: give it the name the catch-up looks for.
		stray, err := c.tableExists(ctx, staging)
		if err != nil || !stray {
			return err
		}
		if kept, err := c.tableExists(ctx, before); err != nil || kept {
			return err
		}
		return c.exec(ctx, "RENAME TABLE "+db+"."+staging+" TO "+db+"."+before, nil, nil)
	}
	// A margin for writers whose clock is behind this one's.
	mark := fmt.Sprintf("%s%d", copyMark, time.Now().Add(-5*time.Minute).UnixMicro())
	for _, sql := range []string{
		"DROP TABLE IF EXISTS " + db + "." + staging,
		ddl(db+"."+staging) + " COMMENT '" + mark + "'",
		"INSERT INTO " + db + "." + staging + " (" + cols + ") SELECT " + cols + " FROM " + db + "." + table,
		"EXCHANGE TABLES " + db + "." + table + " AND " + db + "." + staging,
		"RENAME TABLE " + db + "." + staging + " TO " + db + "." + before,
	} {
		if err := c.exec(ctx, sql, nil, bulkInsert); err != nil {
			return fmt.Errorf("convert %s: %w", table, err)
		}
	}
	return nil
}

func (c *ClickHouse) tableExists(ctx context.Context, table string) (bool, error) {
	found := false
	err := c.query(ctx, "SELECT 1 AS x FROM system.tables WHERE database = {db:String} AND name = {t:String}",
		map[string]string{"db": c.database, "t": table}, func([]byte) error { found = true; return nil })
	return found, err
}

func (c *ClickHouse) columns(ctx context.Context, table string) (map[string]bool, error) {
	cols := map[string]bool{}
	err := c.query(ctx, "SELECT name FROM system.columns WHERE database = {db:String} AND table = {t:String}",
		map[string]string{"db": c.database, "t": table}, func(line []byte) error {
			var r struct {
				Name string `json:"name"`
			}
			if err := json.Unmarshal(line, &r); err != nil {
				return err
			}
			cols[r.Name] = true
			return nil
		})
	return cols, err
}

// Partition names as system.parts shows them: ('history','2026-12-14') for events,
// 2026-12-14 for device_metrics and app_metrics (the Monday the week starts on) and
// device_metrics_1h (the first day of the month).
var (
	eventsPartition  = regexp.MustCompile(`^\('([a-z_]+)','(\d{4}-\d{2}-\d{2})'\)$`)
	metricsPartition = regexp.MustCompile(`^(\d{4}-\d{2}-\d{2})$`)
	partitionID      = regexp.MustCompile(`^[0-9a-f]+$`)
)

// partitionSpan returns the class and time span of a partition this code made.
func partitionSpan(table, partition string) (class RetentionClass, start, end time.Time, ok bool) {
	var day string
	m, d := eventsPartition.FindStringSubmatch(partition), metricsPartition.FindStringSubmatch(partition)
	switch {
	case table == "events" && m != nil:
		class, day = RetentionClass(m[1]), m[2]
	case table == "device_metrics" && d != nil:
		class, day = ClassMetrics, d[1]
	case table == "app_metrics" && d != nil:
		class, day = ClassApp, d[1]
	case table == "device_metrics_1h" && d != nil:
		class, day = ClassMetrics1h, d[1]
	default:
		return "", time.Time{}, time.Time{}, false
	}
	start, err := time.Parse("2006-01-02", day)
	if err != nil {
		return "", time.Time{}, time.Time{}, false
	}
	if class == ClassMetrics1h {
		return class, start, start.AddDate(0, 1, 0), true
	}
	return class, start, start.AddDate(0, 0, 7), true
}

// Expire summarizes finished hours of device_metrics (rollup), then drops every
// partition whose newest possible row is past its class's period. Nothing is
// rewritten; data goes up to a partition (a week, a month for hourly metrics)
// after its period. If the rollup fails, the other classes are still expired.
func (c *ClickHouse) Expire(ctx context.Context, r Retention, now time.Time) (ExpireResult, error) {
	rolled, rerr := c.rollup(ctx, now)
	if rerr != nil {
		rerr = fmt.Errorf("hourly metrics: %w", rerr)
	}
	// A hold the worker has not refreshed for the grace period is ignored.
	hold, herr := c.exportHold(ctx, now.Add(-time.Duration(max(r.ExportGraceDays, 1))*24*time.Hour))
	if herr != nil {
		// Unknown: keep app events this run rather than drop something not exported.
		herr = fmt.Errorf("export hold: %w", herr)
		hold = &time.Time{} // everything counts as not exported
	}
	res, err := c.dropExpired(ctx, r, now, rolled, hold)
	res.RolledUntil = rolled
	var ferr error
	if err == nil {
		if ferr = c.fillAppMetrics(ctx); ferr != nil {
			ferr = fmt.Errorf("app metrics history: %w", ferr)
		}
	}
	// Expired metrics leave the catalog even when its history could not be added.
	lerr := errors.Join(c.fillMetricLatest(ctx, now), c.expireMetricLatest(ctx, r, now))
	if lerr != nil {
		lerr = fmt.Errorf("metric catalog: %w", lerr)
	}
	return res, errors.Join(rerr, herr, err, ferr, lerr)
}

// dropExpired drops the expired partitions. A raw metrics partition goes only
// once all its hours are before rolled, the watermark of the hourly summaries.
//
// App events received at or after hold (data exports have not written them yet)
// stay until ExportGraceDays past their period; then they go anyway and count as
// DroppedUnexported.
func (c *ClickHouse) dropExpired(ctx context.Context, r Retention, now, rolled time.Time, hold *time.Time) (ExpireResult, error) {
	type part struct {
		Table     string `json:"table"`
		ID        string `json:"partition_id"`
		Partition string `json:"partition"`
		Rows      int64  `json:"rows"`
	}
	var parts []part
	err := c.query(ctx, `SELECT table, partition_id, any(partition) AS partition, toInt64(sum(rows)) AS rows FROM system.parts
		WHERE database = {db:String} AND active AND table IN ('events', 'device_metrics', 'device_metrics_1h', 'app_metrics')
		GROUP BY table, partition_id ORDER BY table, partition`, map[string]string{"db": c.database}, func(line []byte) error {
		var p part
		if err := json.Unmarshal(line, &p); err != nil {
			return err
		}
		parts = append(parts, p)
		return nil
	})
	if err != nil {
		return ExpireResult{}, err
	}
	res := ExpireResult{Oldest: map[RetentionClass]time.Time{}}
	removed := map[string]*Expired{} // by class and table: app rows live in events and app_metrics
	for _, p := range parts {
		class, start, end, ok := partitionSpan(p.Table, p.Partition)
		if !ok || !partitionID.MatchString(p.ID) {
			continue // not a partition this code made; leave it
		}
		before, expires := r.cutoff(class, now)
		if class == ClassMetrics && end.After(rolled) {
			expires = false // hours not in the hourly summaries yet
		}
		unexported := false
		if expires && !end.After(before) && class == ClassApp && p.Table == "events" && hold != nil {
			newest, err := c.newestReceived(ctx, p.ID)
			if err != nil {
				return res, fmt.Errorf("export hold check %s: %w", p.Partition, err)
			}
			if !newest.Before(*hold) {
				if end.After(before.Add(-time.Duration(r.ExportGraceDays) * 24 * time.Hour)) {
					expires = false // still inside the grace period: wait for the exports
					res.HeldForExport++
				} else {
					unexported = true
				}
			}
		}
		if !expires || end.After(before) {
			if o, seen := res.Oldest[class]; !seen || start.Before(o) {
				res.Oldest[class] = start
			}
			continue
		}
		if err := c.exec(ctx, fmt.Sprintf("ALTER TABLE %s.%s DROP PARTITION ID '%s'", c.database, p.Table, p.ID), nil, nil); err != nil {
			return res, fmt.Errorf("drop %s partition %s: %w", p.Table, p.Partition, err)
		}
		if unexported {
			res.DroppedUnexported++
		}
		key := string(class) + "/" + p.Table
		e := removed[key]
		if e == nil {
			e = &Expired{Class: class, Table: p.Table}
			removed[key] = e
		}
		e.Partitions++
		e.Rows += p.Rows
	}
	for _, class := range retentionClasses {
		for _, table := range []string{"events", "device_metrics", "device_metrics_1h", "app_metrics"} {
			if e := removed[string(class)+"/"+table]; e != nil {
				res.Removed = append(res.Removed, *e)
			}
		}
	}
	return res, nil
}
