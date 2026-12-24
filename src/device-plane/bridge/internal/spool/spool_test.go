package spool

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func rec(i int) []byte { return []byte(fmt.Sprintf(`{"n":%d}`, i)) }

func open(t *testing.T, dir string, opts Options) *Spool {
	t.Helper()
	s, err := Open(dir, opts)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.Close() })
	return s
}

func TestAppendPeekCommitAndReopen(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{})
	for i := 0; i < 10; i++ {
		if err := s.Append(rec(i)); err != nil {
			t.Fatal(err)
		}
	}
	got, err := s.Peek(4)
	if err != nil || len(got) != 4 || string(got[0].Data) != `{"n":0}` {
		t.Fatalf("peek: %v %v", got, err)
	}
	// Peek does not consume.
	again, _ := s.Peek(1)
	if string(again[0].Data) != `{"n":0}` {
		t.Fatal("peek consumed records")
	}
	if err := s.Commit(got[3].Next); err != nil {
		t.Fatal(err)
	}
	s.Close()

	s2 := open(t, dir, Options{})
	rest, _ := s2.Peek(100)
	if len(rest) != 6 || string(rest[0].Data) != `{"n":4}` {
		t.Fatalf("after reopen got %d records, first %q", len(rest), rest[0].Data)
	}
}

func TestTornTailIsCut(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{})
	_ = s.Append(rec(1), rec(2))
	s.Close()
	// Power loss in the middle of the third record: half a header and garbage.
	seg := filepath.Join(dir, "seg-00000000000000000001.log")
	f, _ := os.OpenFile(seg, os.O_APPEND|os.O_WRONLY, 0o600)
	f.Write([]byte{0, 0, 0, 9, 1, 2})
	f.Close()

	s2 := open(t, dir, Options{})
	got, _ := s2.Peek(10)
	if len(got) != 2 {
		t.Fatalf("got %d records, want 2", len(got))
	}
	// New appends land after the good records, not after the garbage.
	_ = s2.Append(rec(3))
	got, _ = s2.Peek(10)
	if len(got) != 3 || string(got[2].Data) != `{"n":3}` {
		t.Fatalf("append after repair: %d records", len(got))
	}
}

func TestCorruptRecordStopsAtLastGood(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{})
	_ = s.Append(rec(1), rec(2), rec(3))
	s.Close()
	seg := filepath.Join(dir, "seg-00000000000000000001.log")
	b, _ := os.ReadFile(seg)
	b[len(b)-2] ^= 0xff // flip a byte in the last record
	os.WriteFile(seg, b, 0o600)
	s2 := open(t, dir, Options{})
	got, _ := s2.Peek(10)
	if len(got) != 2 {
		t.Fatalf("got %d records, want 2", len(got))
	}
}

func TestRotationAndCommitDeletesSegments(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{MaxBytes: 1 << 20, SegmentBytes: 64})
	for i := 0; i < 20; i++ {
		_ = s.Append(rec(i))
	}
	if s.Stats().Segments < 3 {
		t.Fatalf("want several segments, got %d", s.Stats().Segments)
	}
	all, _ := s.Peek(100)
	if len(all) != 20 {
		t.Fatalf("peek across segments: %d", len(all))
	}
	_ = s.Commit(all[len(all)-1].Next)
	if s.Stats().Segments != 1 {
		t.Fatalf("committed segments kept: %d", s.Stats().Segments)
	}
	rest, _ := s.Peek(100)
	if len(rest) != 0 {
		t.Fatalf("%d records left", len(rest))
	}
}

func TestOverLimitDropsOldestAndCounts(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{MaxBytes: 300, SegmentBytes: 100})
	for i := 0; i < 50; i++ {
		_ = s.Append(rec(i))
	}
	st := s.Stats()
	if st.Bytes > 300 || st.Dropped == 0 {
		t.Fatalf("stats %+v", st)
	}
	got, _ := s.Peek(100)
	if string(got[len(got)-1].Data) != `{"n":49}` {
		t.Fatal("newest record lost")
	}
	if uint64(len(got))+st.Dropped != 50 {
		t.Fatalf("kept %d + dropped %d != 50", len(got), st.Dropped)
	}
}

func TestOldCommitIgnored(t *testing.T) {
	s := open(t, t.TempDir(), Options{})
	_ = s.Append(rec(1), rec(2))
	got, _ := s.Peek(2)
	_ = s.Commit(got[1].Next)
	_ = s.Commit(got[0].Next) // a late commit must not move back
	if rest, _ := s.Peek(10); len(rest) != 0 {
		t.Fatal("checkpoint moved back")
	}
}

func TestFailedWriteLeavesNoTornBytes(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{})
	if err := s.Append([]byte("one")); err != nil {
		t.Fatal(err)
	}
	// A partial write: torn bytes at the end of the segment, as a full disk leaves them.
	if _, err := s.cur.Write([]byte{0, 0, 0, 9, 1, 2}); err != nil {
		t.Fatal(err)
	}
	if err := s.undo(errors.New("no space left on device")); err == nil {
		t.Fatal("undo must return the write error")
	}
	if err := s.Append([]byte("two")); err != nil {
		t.Fatal(err)
	}
	recs, err := s.Peek(10)
	if err != nil || len(recs) != 2 || string(recs[1].Data) != "two" {
		t.Fatalf("records %v, err %v", recs, err)
	}
	s.Close()
	s = open(t, dir, Options{})
	if recs, _ := s.Peek(10); len(recs) != 2 {
		t.Fatalf("after reopen %d records, want 2", len(recs))
	}
}

func TestBatchLargerThanTheLimitStaysWithinIt(t *testing.T) {
	s := open(t, t.TempDir(), Options{MaxBytes: 300, SegmentBytes: 100})
	batch := make([][]byte, 60)
	for i := range batch {
		batch[i] = rec(i)
	}
	if err := s.Append(batch...); err != nil {
		t.Fatal(err)
	}
	st := s.Stats()
	if st.Bytes > 300 || st.Dropped == 0 {
		t.Fatalf("stats %+v", st)
	}
	got, _ := s.Peek(100)
	if string(got[len(got)-1].Data) != `{"n":59}` || uint64(len(got))+st.Dropped != 60 {
		t.Fatalf("kept %d, dropped %d, last %s", len(got), st.Dropped, got[len(got)-1].Data)
	}
}

func TestFailedRotationKeepsWriting(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{MaxBytes: 1 << 20, SegmentBytes: 20})
	if err := s.Append(rec(1)); err != nil {
		t.Fatal(err)
	}
	// The next segment cannot be created (a directory is in its way, as a full disk would refuse it).
	blocker := s.path(s.curSeg + 1)
	if err := os.Mkdir(blocker, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := s.Append(rec(2)); err == nil {
		t.Fatal("rotation into a blocked file succeeded")
	}
	_ = os.Remove(blocker)
	if err := s.Append(rec(2)); err != nil {
		t.Fatalf("spool did not recover: %v", err)
	}
	if got, _ := s.Peek(10); len(got) != 2 {
		t.Fatalf("%d records, want 2", len(got))
	}
}

func TestDamagedOlderSegmentIsSkippedAndCounted(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{MaxBytes: 1 << 20, SegmentBytes: 40})
	for i := 0; i < 6; i++ {
		_ = s.Append(rec(i))
	}
	if s.Stats().Segments < 3 {
		t.Fatalf("segments %d", s.Stats().Segments)
	}
	// Damage the first record of the oldest segment.
	first := s.path(s.segments[0])
	b, _ := os.ReadFile(first)
	b[headerSize] ^= 0xff
	_ = os.WriteFile(first, b, 0o600)
	got, err := s.Peek(100)
	if err != nil {
		t.Fatal(err)
	}
	if len(got) == 0 || string(got[len(got)-1].Data) != `{"n":5}` {
		t.Fatalf("records after the damage not read: %d", len(got))
	}
	if s.Stats().Unreadable != 1 {
		t.Fatalf("unreadable %d", s.Stats().Unreadable)
	}
}

func TestATornWriteThatCannotBeCutBlocksAppends(t *testing.T) {
	s := open(t, t.TempDir(), Options{})
	_ = s.Append(rec(1))
	s.torn = true // as after a failed cut
	_, _ = s.cur.Write([]byte{0, 0, 0, 9})
	if err := s.Append(rec(2)); err != nil {
		t.Fatalf("heal should cut the bytes and go on: %v", err)
	}
	if got, _ := s.Peek(10); len(got) != 2 || string(got[1].Data) != `{"n":2}` {
		t.Fatalf("%d records", len(got))
	}
}

func TestScanStopsOnlyAtTornOrDamagedRecords(t *testing.T) {
	if _, err := scanValid(failingReader{}); err == nil {
		t.Fatal("a read error must not be taken for the end of the segment")
	}
}

type failingReader struct{}

func (failingReader) Read([]byte) (int, error)       { return 0, errors.New("input/output error") }
func (failingReader) Seek(int64, int) (int64, error) { return 0, nil }

func TestSpoolOfAnotherOwnerIsSetAside(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "spool")
	s, err := Open(dir, Options{Owner: "endpoint-a|device-1"})
	if err != nil {
		t.Fatal(err)
	}
	_ = s.Append(rec(1))
	s.Close()
	// Same owner: kept.
	s, _ = Open(dir, Options{Owner: "endpoint-a|device-1"})
	if got, _ := s.Peek(10); len(got) != 1 || s.SetAside != "" {
		t.Fatalf("same owner: %d records, set aside %q", len(got), s.SetAside)
	}
	s.Close()
	// The volume now belongs to another device: its records must not go out with the new token.
	s = open(t, dir, Options{Owner: "endpoint-a|device-2"})
	if got, _ := s.Peek(10); len(got) != 0 {
		t.Fatalf("another owner's %d records would be sent", len(got))
	}
	if s.SetAside == "" {
		t.Fatal("old spool not kept aside")
	}
	if _, err := os.Stat(filepath.Join(s.SetAside, "seg-00000000000000000001.log")); err != nil {
		t.Fatalf("set-aside spool lost: %v", err)
	}
}

func TestABatchThatFailsHalfWayLeavesNothing(t *testing.T) {
	dir := t.TempDir()
	s := open(t, dir, Options{MaxBytes: 1 << 20, SegmentBytes: 40})
	if err := s.Append(rec(0)); err != nil {
		t.Fatal(err)
	}
	// The second segment cannot be created, so the batch fails after its first part was written.
	blocker := s.path(s.curSeg + 1)
	_ = os.Mkdir(blocker, 0o700)
	if err := s.Append(rec(1), rec(2), rec(3), rec(4)); err == nil {
		t.Fatal("batch reported as kept")
	}
	if got, _ := s.Peek(10); len(got) != 1 {
		t.Fatalf("%d records after a failed batch, want only the first", len(got))
	}
	_ = os.Remove(blocker)
	if err := s.Append(rec(1), rec(2), rec(3), rec(4)); err != nil {
		t.Fatal(err)
	}
	if got, _ := s.Peek(10); len(got) != 5 {
		t.Fatalf("%d records, want 5", len(got))
	}
}
