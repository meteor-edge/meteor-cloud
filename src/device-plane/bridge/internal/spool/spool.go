// Package spool keeps thing messages on disk until the cloud has confirmed
// them, so readings survive no internet, a restart and a power loss.
//
// Layout: append-only segment files (seg-<number>.log) of records
// [4-byte length][4-byte CRC-32C][JSON], and a checkpoint file naming the first
// record the cloud has not confirmed. Append fsyncs before it returns, so a
// message the bridge acknowledged to the local broker is on disk. A torn record
// at the end of the newest segment (power loss mid-write) is cut off on open.
// When the spool is over its size limit the oldest segments are dropped and
// counted: newest data wins.
package spool

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
)

const (
	headerSize = 8
	maxRecord  = 1 << 20
)

var crcTable = crc32.MakeTable(crc32.Castagnoli)

// Options size the spool.
type Options struct {
	// MaxBytes is the most disk the segments may use (default 512 MiB).
	MaxBytes int64
	// SegmentBytes is when a new segment starts (default 8 MiB).
	SegmentBytes int64
}

// Position is a place in the spool: a segment and a byte offset in it.
type Position struct {
	Segment uint64 `json:"segment"`
	Offset  int64  `json:"offset"`
}

// Record is one spooled entry and where the next one starts.
type Record struct {
	Data []byte
	Next Position
}

// Stats describe the spool for the bridge status.
type Stats struct {
	Bytes    int64
	Segments int
	Dropped  uint64
}

// Spool is safe for concurrent use: one writer (the MQTT handler) and one reader (the uploader).
type Spool struct {
	dir  string
	opts Options

	mu       sync.Mutex
	segments []uint64 // sorted
	cur      *os.File
	curSeg   uint64
	curSize  int64
	check    Position
	dropped  uint64
	sizes    map[uint64]int64
	notifyCh chan struct{}
}

// Open opens or creates a spool in dir.
func Open(dir string, opts Options) (*Spool, error) {
	if opts.MaxBytes <= 0 {
		opts.MaxBytes = 512 << 20
	}
	if opts.SegmentBytes <= 0 {
		opts.SegmentBytes = 8 << 20
	}
	if opts.SegmentBytes > opts.MaxBytes/2 {
		opts.SegmentBytes = max(opts.MaxBytes/2, 4096)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	s := &Spool{dir: dir, opts: opts, sizes: map[uint64]int64{}, notifyCh: make(chan struct{}, 1)}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	for _, e := range entries {
		name := e.Name()
		if !strings.HasPrefix(name, "seg-") || !strings.HasSuffix(name, ".log") {
			continue
		}
		n, err := strconv.ParseUint(strings.TrimSuffix(strings.TrimPrefix(name, "seg-"), ".log"), 10, 64)
		if err != nil {
			continue
		}
		info, err := e.Info()
		if err != nil {
			return nil, err
		}
		s.segments = append(s.segments, n)
		s.sizes[n] = info.Size()
	}
	sort.Slice(s.segments, func(i, j int) bool { return s.segments[i] < s.segments[j] })
	if b, err := os.ReadFile(filepath.Join(dir, "checkpoint")); err == nil {
		_ = json.Unmarshal(b, &s.check)
	}
	if len(s.segments) == 0 {
		s.segments = []uint64{1}
		s.sizes[1] = 0
	}
	last := s.segments[len(s.segments)-1]
	if err := s.repair(last); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(s.path(last), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return nil, err
	}
	s.cur, s.curSeg, s.curSize = f, last, s.sizes[last]
	// A checkpoint before the oldest segment (segments dropped while it was old) moves up.
	if s.check.Segment < s.segments[0] {
		s.check = Position{Segment: s.segments[0]}
	}
	return s, nil
}

func (s *Spool) path(seg uint64) string {
	return filepath.Join(s.dir, fmt.Sprintf("seg-%020d.log", seg))
}

// repair cuts a torn or corrupt tail off a segment.
func (s *Spool) repair(seg uint64) error {
	f, err := os.OpenFile(s.path(seg), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return err
	}
	defer f.Close()
	good, err := scanValid(f)
	if err != nil {
		return err
	}
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if info.Size() != good {
		if err := f.Truncate(good); err != nil {
			return err
		}
		if err := f.Sync(); err != nil {
			return err
		}
	}
	s.sizes[seg] = good
	return nil
}

// scanValid returns the offset after the last intact record.
func scanValid(r io.ReadSeeker) (int64, error) {
	if _, err := r.Seek(0, io.SeekStart); err != nil {
		return 0, err
	}
	br := bufio.NewReader(r)
	var off int64
	for {
		data, err := readRecord(br)
		if err != nil {
			return off, nil
		}
		off += int64(headerSize + len(data))
	}
}

func readRecord(r io.Reader) ([]byte, error) {
	var h [headerSize]byte
	if _, err := io.ReadFull(r, h[:]); err != nil {
		return nil, err
	}
	n := binary.BigEndian.Uint32(h[0:4])
	if n == 0 || n > maxRecord {
		return nil, errors.New("bad record length")
	}
	data := make([]byte, n)
	if _, err := io.ReadFull(r, data); err != nil {
		return nil, err
	}
	if crc32.Checksum(data, crcTable) != binary.BigEndian.Uint32(h[4:8]) {
		return nil, errors.New("bad record checksum")
	}
	return data, nil
}

// Append writes records and syncs them to disk before it returns.
func (s *Spool) Append(records ...[]byte) error {
	if len(records) == 0 {
		return nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	var buf []byte
	for _, data := range records {
		if len(data) == 0 || len(data) > maxRecord {
			return fmt.Errorf("record of %d bytes", len(data))
		}
		var h [headerSize]byte
		binary.BigEndian.PutUint32(h[0:4], uint32(len(data)))
		binary.BigEndian.PutUint32(h[4:8], crc32.Checksum(data, crcTable))
		buf = append(buf, h[:]...)
		buf = append(buf, data...)
	}
	if s.curSize > 0 && s.curSize+int64(len(buf)) > s.opts.SegmentBytes {
		if err := s.rotate(); err != nil {
			return err
		}
	}
	if _, err := s.cur.Write(buf); err != nil {
		return s.undo(err)
	}
	if err := s.cur.Sync(); err != nil {
		return s.undo(err)
	}
	s.curSize += int64(len(buf))
	s.sizes[s.curSeg] = s.curSize
	s.enforceLimit()
	select {
	case s.notifyCh <- struct{}{}:
	default:
	}
	return nil
}

// undo cuts a failed or partial write (a full disk) off the segment, so the
// next records are not written after torn bytes that readers stop at.
func (s *Spool) undo(err error) error {
	if terr := s.cur.Truncate(s.curSize); terr != nil {
		return fmt.Errorf("%w (and the partial write could not be removed: %v)", err, terr)
	}
	_ = s.cur.Sync()
	return err
}

func (s *Spool) rotate() error {
	if err := s.cur.Close(); err != nil {
		return err
	}
	next := s.curSeg + 1
	f, err := os.OpenFile(s.path(next), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	s.cur, s.curSeg, s.curSize = f, next, 0
	s.segments = append(s.segments, next)
	s.sizes[next] = 0
	return syncDir(s.dir)
}

// enforceLimit drops the oldest segments while the spool is over MaxBytes.
func (s *Spool) enforceLimit() {
	for s.totalLocked() > s.opts.MaxBytes && len(s.segments) > 1 {
		oldest := s.segments[0]
		s.dropped += countRecords(s.path(oldest), s.offsetIn(oldest))
		_ = os.Remove(s.path(oldest))
		delete(s.sizes, oldest)
		s.segments = s.segments[1:]
		if s.check.Segment <= oldest {
			s.check = Position{Segment: s.segments[0]}
			_ = s.writeCheckpoint()
		}
	}
}

// offsetIn is where unconfirmed records of seg start.
func (s *Spool) offsetIn(seg uint64) int64 {
	switch {
	case s.check.Segment == seg:
		return s.check.Offset
	case s.check.Segment > seg:
		return -1 // all confirmed
	}
	return 0
}

func countRecords(path string, from int64) uint64 {
	if from < 0 {
		return 0
	}
	f, err := os.Open(path)
	if err != nil {
		return 0
	}
	defer f.Close()
	if _, err := f.Seek(from, io.SeekStart); err != nil {
		return 0
	}
	br := bufio.NewReader(f)
	var n uint64
	for {
		if _, err := readRecord(br); err != nil {
			return n
		}
		n++
	}
}

func (s *Spool) totalLocked() int64 {
	var total int64
	for _, n := range s.sizes {
		total += n
	}
	return total
}

// Peek returns up to max unconfirmed records, oldest first, without removing them.
func (s *Spool) Peek(limit int) ([]Record, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []Record
	pos := s.check
	for _, seg := range s.segments {
		if seg < pos.Segment {
			continue
		}
		if seg > pos.Segment {
			pos = Position{Segment: seg}
		}
		f, err := os.Open(s.path(seg))
		if err != nil {
			return nil, err
		}
		if _, err := f.Seek(pos.Offset, io.SeekStart); err != nil {
			f.Close()
			return nil, err
		}
		br := bufio.NewReader(io.LimitReader(f, s.sizes[seg]-pos.Offset))
		for len(out) < limit {
			data, err := readRecord(br)
			if err != nil {
				break
			}
			pos.Offset += int64(headerSize + len(data))
			out = append(out, Record{Data: data, Next: pos})
		}
		f.Close()
		if len(out) >= limit {
			break
		}
	}
	return out, nil
}

// Commit marks everything before pos as confirmed and deletes finished segments.
func (s *Spool) Commit(pos Position) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if pos.Segment < s.check.Segment || (pos.Segment == s.check.Segment && pos.Offset <= s.check.Offset) {
		return nil
	}
	s.check = pos
	for len(s.segments) > 1 && s.segments[0] < pos.Segment {
		_ = os.Remove(s.path(s.segments[0]))
		delete(s.sizes, s.segments[0])
		s.segments = s.segments[1:]
	}
	return s.writeCheckpoint()
}

func (s *Spool) writeCheckpoint() error {
	b, _ := json.Marshal(s.check)
	tmp := filepath.Join(s.dir, "checkpoint.tmp")
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(b); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, filepath.Join(s.dir, "checkpoint")); err != nil {
		return err
	}
	return syncDir(s.dir)
}

// Notify is signalled after each Append, so the uploader need not poll.
func (s *Spool) Notify() <-chan struct{} { return s.notifyCh }

// Stats reports size and drops.
func (s *Spool) Stats() Stats {
	s.mu.Lock()
	defer s.mu.Unlock()
	return Stats{Bytes: s.totalLocked(), Segments: len(s.segments), Dropped: s.dropped}
}

// Close closes the current segment.
func (s *Spool) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.cur.Close()
}

func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	_ = d.Sync() // not supported everywhere; the data itself is synced
	return nil
}
