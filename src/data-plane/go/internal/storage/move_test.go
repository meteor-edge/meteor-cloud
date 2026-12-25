package storage

import (
	"context"
	"errors"
	neturl "net/url"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"meteorcloud/dataplane/internal/envelope"
)

type failingStore struct{ EventStore }

func (failingStore) InsertEvents(context.Context, []*envelope.Event) ([]bool, error) {
	return nil, errors.New("clickhouse is away")
}

type stalledStore struct{ EventStore }

func (stalledStore) InsertEvents(ctx context.Context, _ []*envelope.Event) ([]bool, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

func TestMoveEventsOutOfPostgres(t *testing.T) {
	url := os.Getenv("DATAPLANE_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("DATAPLANE_TEST_DATABASE_URL not set")
	}
	// Its own database: moving takes every organization's events, also those of tests
	// in other packages that run at the same time.
	ctx := context.Background()
	admin, err := pgx.Connect(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(ctx)
	const db = "dataplane_move_test"
	for _, sql := range []string{"DROP DATABASE IF EXISTS " + db + " WITH (FORCE)", "CREATE DATABASE " + db} {
		if _, err := admin.Exec(ctx, sql); err != nil {
			t.Fatal(err)
		}
	}
	u, err := neturl.Parse(url)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + db
	targets := map[string]func(*testing.T) EventStore{
		"memory":     func(*testing.T) EventStore { return NewMemory() },
		"clickhouse": func(t *testing.T) EventStore { return clickhouseForTest(t) },
	}
	for name, open := range targets {
		t.Run(name, func(t *testing.T) {
			pg, err := OpenPostgres(ctx, u.String(), 4, 5*time.Second)
			if err != nil {
				t.Fatal(err)
			}
			defer pg.Close()
			to := open(t)
			org, base := uuid.NewString(), time.Now().UTC().Truncate(time.Second).Add(-time.Hour)
			seq := int64(9007199254740993)
			var events []*envelope.Event
			for i, id := range []string{"a", "b", "c"} {
				events = append(events, event(org, id, "energy.power", base.Add(time.Duration(i)*time.Second), `{"power":1.5}`))
			}
			events[0].Seq = &seq
			if _, err := pg.InsertEvents(ctx, events); err != nil {
				t.Fatal(err)
			}
			count := func() (n int) {
				if err := pg.pool.QueryRow(ctx, `SELECT count(*) FROM dataplane.events`).Scan(&n); err != nil {
					t.Fatal(err)
				}
				return n
			}

			if _, err := pg.moveEvents(ctx, failingStore{}, 10); err == nil || count() != 3 {
				t.Fatalf("a failed copy must keep the rows: %v, %d left", err, count())
			}
			timeout := moveTimeout
			moveTimeout = 200 * time.Millisecond
			_, err = pg.moveEvents(ctx, stalledStore{}, 10)
			moveTimeout = timeout
			if err == nil || count() != 3 {
				t.Fatalf("a stalled copy must end and keep the rows: %v, %d left", err, count())
			}
			// Copied before a crash, not yet deleted: must not appear twice.
			if _, err := to.InsertEvents(ctx, events[:1]); err != nil {
				t.Fatal(err)
			}
			for _, want := range []int{2, 1, 0} {
				if n, err := pg.moveEvents(ctx, to, 2); err != nil || n != want {
					t.Fatalf("moved %d, want %d: %v", n, want, err)
				}
			}
			if count() != 0 {
				t.Fatalf("%d rows left in PostgreSQL", count())
			}
			got, _, err := to.QueryEvents(ctx, Query{OrganizationID: org, Stream: "energy.power", Limit: 10})
			if err != nil || len(got) != 3 {
				t.Fatalf("moved events: %d %v", len(got), err)
			}
			if !got[0].Time.Equal(base) || got[0].Seq == nil || *got[0].Seq != seq || string(got[0].Data) == "" {
				t.Fatalf("event changed on the way: %+v", got[0])
			}
		})
	}
}
