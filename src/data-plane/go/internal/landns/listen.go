package landns

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"log/slog"
	"net"
	"time"

	"golang.org/x/net/dns/dnsmessage"
)

// tcpIdle bounds how long a TCP client may keep a connection without asking.
const tcpIdle = 10 * time.Second

// ServeUDP answers on pc until ctx ends.
func (s *Server) ServeUDP(ctx context.Context, pc net.PacketConn, log *slog.Logger) error {
	go func() { <-ctx.Done(); _ = pc.Close() }()
	buf := make([]byte, 1500)
	for {
		n, from, err := pc.ReadFrom(buf)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			if errors.Is(err, net.ErrClosed) {
				return err
			}
			log.Warn("lan-dns udp read", "error", err.Error())
			continue
		}
		if !s.Limit.Allow(from) {
			continue
		}
		if out := truncate(s.Answer(buf[:n])); out != nil {
			_, _ = pc.WriteTo(out, from)
		}
	}
}

// maxUDP is what every client takes in one UDP message (RFC 1035).
const maxUDP = 512

// truncate empties a reply too long for UDP and says so, which makes the client ask over TCP.
func truncate(out []byte) []byte {
	if len(out) <= maxUDP {
		return out
	}
	var m dnsmessage.Message
	if m.Unpack(out) != nil {
		return nil
	}
	m.Truncated = true
	m.Answers, m.Authorities, m.Additionals = nil, nil, nil
	short, err := m.Pack()
	if err != nil {
		return nil
	}
	return short
}

// ServeTCP answers on l until ctx ends (RFC 7766: length-prefixed messages).
func (s *Server) ServeTCP(ctx context.Context, l net.Listener, log *slog.Logger) error {
	go func() { <-ctx.Done(); _ = l.Close() }()
	limit := s.MaxTCP
	if limit <= 0 {
		limit = 256
	}
	slots := make(chan struct{}, limit)
	for {
		c, err := l.Accept()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			if errors.Is(err, net.ErrClosed) {
				return err
			}
			log.Warn("lan-dns tcp accept", "error", err.Error())
			time.Sleep(100 * time.Millisecond)
			continue
		}
		select {
		case slots <- struct{}{}:
		default:
			_ = c.Close() // full: clients retry over UDP or later
			continue
		}
		go func() {
			defer func() { <-slots }()
			s.serveConn(c)
		}()
	}
}

func (s *Server) serveConn(c net.Conn) {
	defer c.Close()
	var size [2]byte
	for {
		_ = c.SetDeadline(time.Now().Add(tcpIdle))
		if _, err := io.ReadFull(c, size[:]); err != nil {
			return
		}
		msg := make([]byte, binary.BigEndian.Uint16(size[:]))
		if _, err := io.ReadFull(c, msg); err != nil {
			return
		}
		if !s.Limit.Allow(c.RemoteAddr()) {
			return
		}
		out := s.Answer(msg)
		if out == nil {
			return
		}
		frame := binary.BigEndian.AppendUint16(make([]byte, 0, len(out)+2), uint16(len(out)))
		if _, err := c.Write(append(frame, out...)); err != nil {
			return
		}
	}
}
