package storage

import (
	"context"
	"log/slog"
	"time"

	"github.com/jackc/pgx/v5"

	"meteorcloud/dataplane/internal/envelope"
)

const moveBatch = 1000

// moveTimeout bounds one batch, so a dead connection rolls back and is tried again
// instead of holding the row locks until the process stops. It is well above the two
// minutes ClickHouse itself waits for an async insert: giving up on an insert that
// still lands later would store the batch twice.
var moveTimeout = 10 * time.Minute

// RunMoveEvents moves events that PostgreSQL still holds from before the switch to
// another event store, so history stays visible and is kept as long as the new
// store's retention says. It looks again every interval: during a rolling upgrade
// an older replica can still write to PostgreSQL. It returns when ctx ends.
func RunMoveEvents(ctx context.Context, from *Postgres, to EventStore, interval time.Duration, log *slog.Logger) {
	for {
		total := 0
		var err error
		for ctx.Err() == nil {
			var n int
			if n, err = from.moveEvents(ctx, to, moveBatch); err != nil || n == 0 {
				break
			}
			total += n
		}
		wait := interval
		if err != nil && ctx.Err() == nil {
			log.Warn("moving stored events out of PostgreSQL failed; trying again", "moved", total, "error", err.Error())
			wait = min(interval, time.Minute)
		} else if total > 0 {
			log.Info("moved stored events out of PostgreSQL", "events", total)
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}

// moveEvents moves the oldest events, at most limit. They are deleted only after
// the other store confirmed them. A crash in between copies them again, which
// InsertEvents folds. Replicas skip each other's batch.
func (p *Postgres) moveEvents(ctx context.Context, to EventStore, limit int) (int, error) {
	ctx, cancel := context.WithTimeout(ctx, moveTimeout)
	defer cancel()
	tx, err := p.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(context.Background())
	rows, err := tx.Query(ctx, `SELECT `+scanColumns+` FROM dataplane.events ORDER BY ts LIMIT $1 FOR UPDATE SKIP LOCKED`, limit)
	if err != nil {
		return 0, err
	}
	events, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (*envelope.Event, error) { return scanEvent(row) })
	if err != nil || len(events) == 0 {
		return 0, err
	}
	if _, err := to.InsertEvents(ctx, events); err != nil {
		return 0, err
	}
	orgs, ids := make([]string, len(events)), make([]string, len(events))
	for i, ev := range events {
		orgs[i], ids[i] = ev.OrganizationID, ev.ID
	}
	if _, err := tx.Exec(ctx, `DELETE FROM dataplane.events e USING unnest($1::text[], $2::text[]) AS m(org, id)
		WHERE e.organization_id = m.org AND e.event_id = m.id`, orgs, ids); err != nil {
		return 0, err
	}
	return len(events), tx.Commit(ctx)
}
