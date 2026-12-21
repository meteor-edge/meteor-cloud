package storage

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/csv"
	"encoding/hex"
	"encoding/json"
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
		err := ch.ExportFile(ctx, w, ExportShape{}, appA, "sensors.temp", offset, 4, time.Minute, func(r io.Reader) error {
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

	// CSV: gzipped, a header row, one line per event, NULL as an empty field.
	var csvFile []byte
	err = ch.ExportFile(ctx, w, ExportShape{Format: ExportCSV}, appB, "jobs.done", 0, 10, time.Minute, func(r io.Reader) error {
		zr, err := gzip.NewReader(r)
		if err != nil {
			return err
		}
		csvFile, err = io.ReadAll(zr)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	rows, err := csv.NewReader(bytes.NewReader(csvFile)).ReadAll()
	if err != nil {
		t.Fatal(err)
	}
	if len(rows) != 2 || strings.Join(rows[0], ",") != strings.Join(ExportColumns, ",") {
		t.Fatalf("csv rows %q", rows)
	}
	got := map[string]string{}
	for i, col := range rows[0] {
		got[col] = rows[1][i]
	}
	if got["application_id"] != appB || got["device_id"] != "" || got["data"] != `{"ok":true}` || got["stream"] != "jobs.done" {
		t.Fatalf("csv row %v", got)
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

func TestClickHouseExportTypedAndHashedColumns(t *testing.T) {
	ch := clickhouseDB(t, "dataplane_export_columns_test", true)
	ctx := context.Background()
	org, app := uuid.NewString(), uuid.NewString()
	base := time.Date(2026, 12, 21, 8, 0, 0, 0, time.UTC)
	payloads := []string{
		`{"temp":21.5,"count":3,"ok":true,"at":"2026-12-21T08:00:00Z","user":{"email":"a@example.com"}}`,
		`{"temp":"warm","user":{}}`, // wrong type and missing fields: NULL, not an error
	}
	var batch []*envelope.Event
	for i, p := range payloads {
		batch = append(batch, appEvent(org, "dev-1", app, "collector", uuid.NewString(), "s", base.Add(time.Duration(i)*time.Minute), p))
	}
	if _, err := ch.InsertEvents(ctx, batch); err != nil {
		t.Fatal(err)
	}
	shape := ExportShape{OmitData: true, HashSalt: "salt", Fields: []ExportField{
		{Name: "temp", Path: "temp", Type: "float64"},
		{Name: "count", Path: "count", Type: "int64"},
		{Name: "ok", Path: "ok", Type: "bool"},
		{Name: "at", Path: "at", Type: "timestamp"},
		{Name: "email", Path: "user.email", Type: "string", Hash: true},
	}}
	w := ExportWindow{OrganizationID: org, Start: base, End: base.Add(time.Hour)}
	sql, params, err := ch.exportSelect(w, shape, app, "s", 0, 10)
	if err != nil {
		t.Fatal(err)
	}
	var rows []map[string]any
	if err := ch.query(ctx, sql, params, func(line []byte) error {
		var r map[string]any
		rows = append(rows, r)
		return json.Unmarshal(line, &rows[len(rows)-1])
	}); err != nil {
		t.Fatal(err)
	}
	if len(rows) != 2 {
		t.Fatalf("rows %v", rows)
	}
	first, second := rows[0], rows[1]
	if _, has := first["data"]; has {
		t.Fatalf("payload written although omitted: %v", first)
	}
	sum := sha256.Sum256([]byte("salta@example.com"))
	if first["data_temp"] != 21.5 || first["data_count"] != float64(3) || first["data_ok"] != true ||
		first["data_email"] != hex.EncodeToString(sum[:]) || !strings.HasPrefix(fmt.Sprint(first["data_at"]), "2026-12-21 08:00:00") {
		t.Fatalf("first row %v", first)
	}
	for _, col := range []string{"data_temp", "data_count", "data_ok", "data_at", "data_email"} {
		if second[col] != nil {
			t.Fatalf("%s should be NULL: %v", col, second)
		}
	}
	if got := fmt.Sprint(shape.Columns()); !strings.HasSuffix(got, "schema_version data_temp data_count data_ok data_at data_email]") {
		t.Fatalf("columns %s", got)
	}
	// Anything outside the validated shapes is refused before it reaches SQL.
	for _, bad := range []ExportField{{Name: "x", Path: "a'b", Type: "string"}, {Name: "X", Path: "a", Type: "string"}, {Name: "x", Path: "a", Type: "Decimal"}} {
		if _, _, err := ch.exportSelect(w, ExportShape{Fields: []ExportField{bad}}, app, "s", 0, 1); err == nil {
			t.Fatalf("accepted %+v", bad)
		}
	}
}
