package landns

import (
	"context"
	"encoding/binary"
	"errors"
	"io"
	"log/slog"
	"net"
	"sync"
	"time"

	"golang.org/x/net/dns/dnsmessage"
)

// tcpIdle bounds how long a TCP client may keep a connection without asking.
const tcpIdle = 10 * time.Second

// maxUDP is the largest UDP answer: every client takes 512 bytes (RFC 1035),
// and only an unusually long zone name needs more.
const maxUDP = 512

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
		if out := s.Answer(buf[:n]); out != nil {
			if len(out) > maxUDP {
				out = truncated(out)
			}
			_, _ = pc.WriteTo(out, from)
		}
	}
}

// truncated is the answer with only its question and the TC bit, which tells
// the client to ask again over TCP.
func truncated(answer []byte) []byte {
	var p dnsmessage.Parser
	h, err := p.Start(answer)
	if err != nil {
		return nil
	}
	q, err := p.Question()
	if err != nil {
		return nil
	}
	h.Truncated = true
	b := dnsmessage.NewBuilder(nil, h)
	_ = b.StartQuestions()
	_ = b.Question(q)
	out, err := b.Finish()
	if err != nil {
		return nil
	}
	return out
}

// ServeTCP answers on l until ctx ends, then closes the open connections (RFC 7766: length-prefixed messages).
func (s *Server) ServeTCP(ctx context.Context, l net.Listener, log *slog.Logger) error {
	ctx, cancel := context.WithCancel(ctx)
	go func() { <-ctx.Done(); _ = l.Close() }()
	limit := s.MaxTCP
	if limit <= 0 {
		limit = 256
	}
	slots := make(chan struct{}, limit)
	var open sync.WaitGroup
	defer func() { cancel(); open.Wait() }()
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
		open.Go(func() {
			defer func() { <-slots }()
			defer context.AfterFunc(ctx, func() { _ = c.Close() })()
			s.serveConn(c)
		})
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
