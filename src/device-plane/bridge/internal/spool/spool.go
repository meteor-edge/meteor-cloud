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
	"syscall"
	"time"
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
	// Owner names who the records are for (the bridge: endpoint and device). A
	// spool kept for another owner is set aside, never sent with this one's token.
	Owner string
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
	// Unreadable counts older segments whose rest could not be read (a damaged
	// record): it was skipped, so the records after it are lost.
	Unreadable uint64
}

// errCorrupt marks a record that is torn or damaged (not a failed read).
var errCorrupt = errors.New("damaged record")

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

	// torn: a failed write could not be cut off; nothing is appended until it is.
	torn bool
	// dirPending: a new segment's directory entry is not on disk yet.
	dirPending bool
	unreadable uint64
	skipped    map[uint64]bool // segments counted in unreadable

	// SetAside is where Open moved a spool kept for another owner ("" if none).
	SetAside string
}

const ownerFile = "owner"

// claim makes dir the spool of owner. A spool of another owner (the endpoint or
// device changed while the volume was kept) is renamed to dir.set-aside-<time>
// and a new one started. A spool without an owner file (older bridge) is adopted.
func claim(dir, owner string) (string, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	if owner == "" {
		return "", nil
	}
	path := filepath.Join(dir, ownerFile)
	b, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return "", err
	}
	aside := ""
	if err == nil && strings.TrimSpace(string(b)) != owner {
		aside = fmt.Sprintf("%s.set-aside-%d", dir, time.Now().UnixNano())
		if err := os.Rename(dir, aside); err != nil {
			return "", err
		}
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return "", err
		}
	} else if err == nil {
		return "", nil
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, []byte(owner+"\n"), 0o600); err != nil {
		return "", err
	}
	if err := os.Rename(tmp, path); err != nil {
		return "", err
	}
	return aside, syncDir(dir)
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
	aside, err := claim(dir, opts.Owner)
	if err != nil {
		return nil, err
	}
	// The directory itself may be new: make its entry durable too.
	if err := syncDir(filepath.Dir(dir)); err != nil {
		return nil, err
	}
	s := &Spool{dir: dir, opts: opts, sizes: map[uint64]int64{}, notifyCh: make(chan struct{}, 1), skipped: map[uint64]bool{}, SetAside: aside}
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
	// repair may have created the first segment: its name must survive a power loss
	// before the first record is acknowledged.
	if err := syncDir(dir); err != nil {
		f.Close()
		return nil, err
	}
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
		if errors.Is(err, io.EOF) || errors.Is(err, errCorrupt) {
			return off, nil // the end, or a torn or damaged tail to cut off
		}
		if err != nil {
			return 0, err // the disk failed: cut nothing
		}
		off += int64(headerSize + len(data))
	}
}

func readRecord(r io.Reader) ([]byte, error) {
	var h [headerSize]byte
	if _, err := io.ReadFull(r, h[:]); err != nil {
		if errors.Is(err, io.ErrUnexpectedEOF) {
			return nil, fmt.Errorf("%w: torn header", errCorrupt)
		}
		return nil, err // io.EOF: a clean end
	}
	n := binary.BigEndian.Uint32(h[0:4])
	if n == 0 || n > maxRecord {
		return nil, fmt.Errorf("%w: bad length", errCorrupt)
	}
	data := make([]byte, n)
	if _, err := io.ReadFull(r, data); err != nil {
		if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
			return nil, fmt.Errorf("%w: torn record", errCorrupt)
		}
		return nil, err
	}
	if crc32.Checksum(data, crcTable) != binary.BigEndian.Uint32(h[4:8]) {
		return nil, fmt.Errorf("%w: bad checksum", errCorrupt)
	}
	return data, nil
}

func encode(data []byte) []byte {
	out := make([]byte, headerSize, headerSize+len(data))
	binary.BigEndian.PutUint32(out[0:4], uint32(len(data)))
	binary.BigEndian.PutUint32(out[4:8], crc32.Checksum(data, crcTable))
	return append(out, data...)
}

// Append writes records and syncs them to disk before it returns. A batch
// larger than a segment is spread over several, so the size limit still holds
// (the oldest records go first, also of this batch).
func (s *Spool) Append(records ...[]byte) error {
	if len(records) == 0 {
		return nil
	}
	for _, data := range records {
		if len(data) == 0 || len(data) > maxRecord {
			return fmt.Errorf("record of %d bytes", len(data))
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.heal(); err != nil {
		return err
	}
	// All or nothing: a batch that fails half way is cut back off every segment
	// it reached, so its redelivery does not store the first part twice.
	type mark struct {
		seg  uint64
		size int64
	}
	marks := []mark{{s.curSeg, s.curSize}}
	fail := func(err error) error {
		for i := len(marks) - 1; i >= 0; i-- {
			m := marks[i]
			if m.seg == s.curSeg {
				s.curSize = m.size
				if cerr := s.cut(); cerr != nil {
					s.torn = true
					return fmt.Errorf("%w (and the partial write could not be removed: %v)", err, cerr)
				}
			} else if cerr := os.Truncate(s.path(m.seg), m.size); cerr != nil {
				return fmt.Errorf("%w (and the partial write could not be removed: %v)", err, cerr)
			}
			s.sizes[m.seg] = m.size
		}
		return err
	}
	var buf []byte
	for _, data := range records {
		rec := encode(data)
		if size := s.curSize + int64(len(buf)); size > 0 && size+int64(len(rec)) > s.opts.SegmentBytes {
			if err := s.write(buf); err != nil {
				return fail(err)
			}
			buf = nil
			if s.curSize > 0 {
				if err := s.rotate(); err != nil {
					return fail(err)
				}
				marks = append(marks, mark{s.curSeg, 0})
			}
		}
		buf = append(buf, rec...)
	}
	if err := s.write(buf); err != nil {
		return fail(err)
	}
	s.enforceLimit()
	select {
	case s.notifyCh <- struct{}{}:
	default:
	}
	return nil
}

// write appends encoded records to the current segment and syncs them. On a
// failure the caller cuts them off again (Append's fail).
func (s *Spool) write(buf []byte) error {
	if len(buf) == 0 {
		return nil
	}
	if _, err := s.cur.Write(buf); err != nil {
		return err
	}
	if err := s.cur.Sync(); err != nil {
		return err
	}
	s.curSize += int64(len(buf))
	s.sizes[s.curSeg] = s.curSize
	return nil
}

// heal retries what an earlier failure left undone, before anything new is written.
func (s *Spool) heal() error {
	if s.torn {
		if err := s.cut(); err != nil {
			return fmt.Errorf("the spool has a partial write it cannot remove: %w", err)
		}
		s.torn = false
	}
	if s.dirPending {
		if err := syncDir(s.dir); err != nil {
			return fmt.Errorf("spool directory: %w", err)
		}
		s.dirPending = false
	}
	return nil
}

func (s *Spool) cut() error {
	if err := s.cur.Truncate(s.curSize); err != nil {
		return err
	}
	return s.cur.Sync()
}

// undo cuts a failed or partial write (a full disk) off the segment, so the
// next records are not written after torn bytes that readers stop at. When it
// cannot, the spool takes nothing more until heal manages it.
func (s *Spool) undo(err error) error {
	if cerr := s.cut(); cerr != nil {
		s.torn = true
		return fmt.Errorf("%w (and the partial write could not be removed: %v)", err, cerr)
	}
	return err
}

// rotate starts the next segment. The new file is opened first, so a failure
// (a full disk) leaves the current one in use.
func (s *Spool) rotate() error {
	next := s.curSeg + 1
	f, err := os.OpenFile(s.path(next), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	_ = s.cur.Close() // its records are already synced
	s.cur, s.curSeg, s.curSize = f, next, 0
	s.segments = append(s.segments, next)
	s.sizes[next] = 0
	s.dirPending = true
	if err := syncDir(s.dir); err != nil {
		return fmt.Errorf("spool directory: %w", err)
	}
	s.dirPending = false
	return nil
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
			if errors.Is(err, io.EOF) {
				break
			}
			if errors.Is(err, errCorrupt) && seg != s.curSeg {
				// A damaged record in an older segment (the disk, not a power loss:
				// open repairs only the newest). Nothing after it can be framed, so
				// move on and count it rather than hold up the queue for ever.
				if !s.skipped[seg] {
					s.skipped[seg] = true
					s.unreadable++
				}
				break
			}
			if err != nil {
				f.Close()
				return out, err // a failed read: nothing past it may be committed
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
	return Stats{Bytes: s.totalLocked(), Segments: len(s.segments), Dropped: s.dropped, Unreadable: s.unreadable}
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
	if err := d.Sync(); err != nil && !errors.Is(err, syscall.EINVAL) && !errors.Is(err, syscall.ENOTSUP) {
		return err // EINVAL/ENOTSUP: the file system cannot sync a directory
	}
	return nil
}
