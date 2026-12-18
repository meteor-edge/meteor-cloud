package storage

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"meteorcloud/dataplane/internal/envelope"
)

func TestPostgresOutbox(t *testing.T) {
	url := os.Getenv("DATAPLANE_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("DATAPLANE_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	pg, err := OpenPostgres(ctx, url, 4, 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pg.Close)
	if _, err := pg.pool.Exec(ctx, `DELETE FROM dataplane.app_event_outbox`); err != nil {
		t.Fatal(err)
	}
	ev := func(id string) *envelope.Event {
		return &envelope.Event{ID: id, OrganizationID: "o", DeviceID: "d", ApplicationID: "a", Stream: "s",
			Data: []byte(`{"t":1}`)}
	}
	if err := pg.AddOutbox(ctx, []OutboxEntry{{"app.v1.o.d", ev("1")}, {"app.v1.o.d", ev("2")}, {"app.v1.o.d", ev("3")}}); err != nil {
		t.Fatal(err)
	}
	// A row that no longer parses is dropped instead of blocking the rest.
	if _, err := pg.pool.Exec(ctx, `INSERT INTO dataplane.app_event_outbox (subject, event) VALUES ('app.v1.o.d', '[1]')`); err != nil {
		t.Fatal(err)
	}
	if d, _ := pg.OutboxDepth(ctx); d != 4 {
		t.Fatalf("depth %d", d)
	}

	// Publishing stops at the first failure; earlier entries are deleted, order kept.
	var got []string
	n, err := pg.RelayOutbox(ctx, 10, func(_ context.Context, e OutboxEntry) error {
		if e.Event.ID == "2" {
			return errors.New("nats down")
		}
		got = append(got, e.Event.ID)
		return nil
	})
	if err == nil || n != 1 || len(got) != 1 || got[0] != "1" {
		t.Fatalf("n=%d err=%v got=%v", n, err, got)
	}
	if d, _ := pg.OutboxDepth(ctx); d != 2 { // 2 and 3 wait; the bad row is gone
		t.Fatalf("depth after partial relay %d", d)
	}

	got = nil
	n, err = pg.RelayOutbox(ctx, 10, func(_ context.Context, e OutboxEntry) error {
		if e.Subject != "app.v1.o.d" || string(e.Event.Data) != `{"t": 1}` && string(e.Event.Data) != `{"t":1}` {
			t.Errorf("entry %+v", e)
		}
		got = append(got, e.Event.ID)
		return nil
	})
	if err != nil || n != 2 || len(got) != 2 || got[0] != "2" || got[1] != "3" {
		t.Fatalf("n=%d err=%v got=%v", n, err, got)
	}
	if d, _ := pg.OutboxDepth(ctx); d != 0 {
		t.Fatalf("depth %d", d)
	}
}
