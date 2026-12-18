package storage

import (
	"context"
	"encoding/json"

	"meteorcloud/dataplane/internal/envelope"
)

// OutboxEntry is an event waiting to be published on subject.
type OutboxEntry struct {
	Subject string
	Event   *envelope.Event
}

// AddOutbox keeps entries until RelayOutbox publishes them.
func (p *Postgres) AddOutbox(ctx context.Context, entries []OutboxEntry) error {
	if len(entries) == 0 {
		return nil
	}
	subjects := make([]string, len(entries))
	bodies := make([]string, len(entries))
	for i, e := range entries {
		b, err := json.Marshal(e.Event)
		if err != nil {
			return err
		}
		subjects[i], bodies[i] = e.Subject, string(b)
	}
	_, err := p.pool.Exec(ctx, `INSERT INTO dataplane.app_event_outbox (subject, event)
		SELECT s, e::jsonb FROM unnest($1::text[], $2::text[]) AS t(s, e)`, subjects, bodies)
	return err
}

// RelayOutbox hands up to limit of the oldest entries to publish and deletes the
// ones it published. It stops at the first failure so order is kept as far as
// possible. Rows are locked (SKIP LOCKED), so replicas share the work.
func (p *Postgres) RelayOutbox(ctx context.Context, limit int, publish func(context.Context, OutboxEntry) error) (int, error) {
	tx, err := p.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(context.Background())
	rows, err := tx.Query(ctx, `SELECT id, subject, event FROM dataplane.app_event_outbox
		ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED`, limit)
	if err != nil {
		return 0, err
	}
	type row struct {
		id    int64
		entry OutboxEntry
	}
	var pending []row
	// done holds rows to delete: published ones, and ones that no longer parse
	// (they would block the outbox forever; they were stored already).
	var done []int64
	for rows.Next() {
		var r row
		var body []byte
		if err := rows.Scan(&r.id, &r.entry.Subject, &body); err != nil {
			rows.Close()
			return 0, err
		}
		r.entry.Event = &envelope.Event{}
		if json.Unmarshal(body, r.entry.Event) != nil {
			done = append(done, r.id)
			continue
		}
		pending = append(pending, r)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return 0, err
	}
	published := 0
	var perr error
	for _, r := range pending {
		if perr = publish(ctx, r.entry); perr != nil {
			break
		}
		done = append(done, r.id)
		published++
	}
	if len(done) > 0 {
		if _, err := tx.Exec(ctx, `DELETE FROM dataplane.app_event_outbox WHERE id = ANY($1)`, done); err != nil {
			return 0, err
		}
		if err := tx.Commit(ctx); err != nil {
			return 0, err
		}
	}
	return published, perr
}

// OutboxDepth counts entries waiting.
func (p *Postgres) OutboxDepth(ctx context.Context) (int64, error) {
	var n int64
	err := p.pool.QueryRow(ctx, `SELECT count(*) FROM dataplane.app_event_outbox`).Scan(&n)
	return n, err
}
