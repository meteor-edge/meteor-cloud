package storage

import (
	"bytes"
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/envelope"
)

func TestClickHouseExport(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_export_test", true)
	ctx := context.Background()
	org, other := uuid.NewString(), uuid.NewString()
	appA, appB := uuid.NewString(), uuid.NewString()
	base := time.Date(2026, 12, 21, 8, 0, 0, 0, time.UTC)
	var batch []*envelope.Event
	for i := range 5 {
		batch = append(batch, appEvent(org, "dev-1", appA, "collector", uuid.NewString(), "sensors.temp",
			base.Add(time.Duration(i)*time.Minute), `{"temp":21.5}`))
	}
	cloud := appEvent(org, "", appB, "cloud-app", uuid.NewString(), "jobs.done", base.Add(10*time.Minute), `{"ok":true}`)
	late := appEvent(org, "dev-1", appA, "collector", uuid.NewString(), "sensors.temp", base.Add(-3*time.Hour), `{"temp":1}`)
	late.ReceivedAt = base.Add(30 * time.Minute) // sent offline earlier, received in this window
	batch = append(batch, cloud, late,
		appEvent(org, "dev-1", appA, "collector", uuid.NewString(), "meteor.lifecycle", base, `{}`),            // platform stream
		appEvent(other, "dev-9", appA, "collector", uuid.NewString(), "sensors.temp", base, `{"temp":99}`),     // other org
		appEvent(org, "dev-1", appA, "collector", uuid.NewString(), "sensors.temp", base.Add(time.Hour), `{}`)) // next window
	if _, err := ch.InsertEvents(ctx, batch); err != nil {
		t.Fatal(err)
	}
	w := ExportWindow{OrganizationID: org, Start: base, End: base.Add(time.Hour)}
	groups, err := ch.ExportGroups(ctx, w)
	if err != nil {
		t.Fatal(err)
	}
	if len(groups) != 2 {
		t.Fatalf("groups %+v", groups)
	}
	counts := map[string]int64{}
	for _, g := range groups {
		counts[g.ApplicationID+"/"+g.Stream] = g.Rows
	}
	if counts[appA+"/sensors.temp"] != 6 || counts[appB+"/jobs.done"] != 1 {
		t.Fatalf("counts %v", counts)
	}
	onlyB, _ := ch.ExportGroups(ctx, ExportWindow{OrganizationID: org, ApplicationIDs: []string{appB}, Start: base, End: base.Add(time.Hour)})
	if len(onlyB) != 1 || onlyB[0].ApplicationID != appB {
		t.Fatalf("application filter: %+v", onlyB)
	}

	var files [][]byte
	for _, offset := range []int64{0, 4} {
		err := ch.ExportParquet(ctx, w, appA, "sensors.temp", offset, 4, time.Minute, func(r io.Reader) error {
			data, err := io.ReadAll(r)
			files = append(files, data)
			return err
		})
		if err != nil {
			t.Fatal(err)
		}
	}
	for i, f := range files {
		if len(f) < 12 || !bytes.HasPrefix(f, []byte("PAR1")) || !bytes.HasSuffix(f, []byte("PAR1")) {
			t.Fatalf("file %d is not Parquet (%d bytes)", i, len(f))
		}
		footer := binary.LittleEndian.Uint32(f[len(f)-8 : len(f)-4])
		if int(footer) > len(f) {
			t.Fatalf("file %d: bad footer length", i)
		}
		for _, col := range ExportColumns {
			if !bytes.Contains(f[len(f)-8-int(footer):], []byte(col)) {
				t.Fatalf("file %d: column %s missing from the schema", i, col)
			}
		}
	}
}

func TestClickHouseRetentionWaitsForExports(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_export_hold_test", true)
	ctx := context.Background()
	org := uuid.NewString()
	if _, err := ch.InsertEvents(ctx, retentionEvents(org)); err != nil {
		t.Fatal(err)
	}
	if h, err := ch.exportHold(ctx, time.Now().Add(-time.Hour)); err != nil || h != nil {
		t.Fatalf("no hold yet: %v %v", h, err)
	}
	// app-old (received Aug 1) is not exported yet; a long grace keeps its week.
	notYet := time.Date(2026, 7, 1, 0, 0, 0, 0, time.UTC)
	if err := ch.SetExportHold(ctx, &notYet); err != nil {
		t.Fatal(err)
	}
	if h, err := ch.exportHold(ctx, time.Now().Add(-time.Hour)); err != nil || h == nil || !h.Equal(notYet) {
		t.Fatalf("hold %v %v", h, err)
	}
	r := DefaultRetention()
	r.ExportGraceDays = 200
	res, err := ch.Expire(ctx, r, retentionNow)
	if err != nil {
		t.Fatal(err)
	}
	if res.HeldForExport != 1 || res.DroppedUnexported != 0 {
		t.Fatalf("held %d dropped %d", res.HeldForExport, res.DroppedUnexported)
	}
	if got := fmt.Sprint(remaining(t, ch, org)); !strings.Contains(got, "app-old") {
		t.Fatalf("app-old dropped while held: %s", got)
	}
	// Past the grace period it goes anyway, and is counted.
	r.ExportGraceDays = 7
	if res, err = ch.Expire(ctx, r, retentionNow); err != nil || res.DroppedUnexported != 1 || res.HeldForExport != 0 {
		t.Fatalf("after grace: %+v %v", res, err)
	}
	if got := fmt.Sprint(remaining(t, ch, org)); strings.Contains(got, "app-old") {
		t.Fatalf("app-old kept past grace: %s", got)
	}
	// A hold not refreshed within the grace period is ignored (worker removed).
	if h, err := ch.exportHold(ctx, time.Now().Add(time.Hour)); err != nil || h != nil {
		t.Fatalf("stale hold still used: %v %v", h, err)
	}
	// A cleared hold (no export runs).
	if err := ch.SetExportHold(ctx, nil); err != nil {
		t.Fatal(err)
	}
	if h, err := ch.exportHold(ctx, time.Now().Add(-time.Hour)); err != nil || h != nil {
		t.Fatalf("cleared hold: %v %v", h, err)
	}
}
