// Package local reads the device's local broker (the MeteorHub Mosquitto on
// the meteor-local network). It keeps a persistent MQTT 5 session, so the
// broker queues QoS 1 messages while the bridge restarts, and acknowledges a
// message only after the handler (the spool write) succeeded. A failed write
// drops the connection: the broker sends the message again on reconnect.
package local

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/url"
	"sync/atomic"
	"time"

	"github.com/eclipse/paho.golang/packets"
	"github.com/eclipse/paho.golang/paho"
)

// ackInterval is how often acknowledgements are sent to the broker.
const ackInterval = 100 * time.Millisecond

// AckWindow is how long after a message's handling its acknowledgement may
// still not have reached the broker. Only such messages can come again.
const AckWindow = time.Second

// Handler gets every message. A nil error acknowledges it. dup is the MQTT
// DUP flag: the broker may have delivered this message before; packetID stays
// the same on such a redelivery.
type Handler func(topic string, payload []byte, received time.Time, dup bool, packetID uint16) error

// Settings for the local broker.
type Settings struct {
	URL      string // mqtt://mosquitto:1883
	Username string
	Password string
	ClientID string
	Filters  []string
	// StateTopics are read again (their retained message) at every connect.
	StateTopics []string
	// SessionExpiry is how long the broker keeps the session and its queue while the bridge is away.
	SessionExpiry time.Duration
	// OnSessionEnd is called when a connection ends (for the bridge's redelivery filter).
	OnSessionEnd func(at time.Time)
}

// Reader keeps one connection up until its context ends.
type Reader struct {
	s         Settings
	handle    Handler
	log       *slog.Logger
	connected atomic.Bool
	lastUp    atomic.Int64
	client    atomic.Pointer[paho.Client]
}

// Publish sends a message on the local broker (QoS 1), for a profile's
// answers. It does not wait: a handler runs on the connection's own reader,
// which must stay free to read the broker's acknowledgement.
func (r *Reader) Publish(topic string, payload []byte) {
	// The client is stored before Connect: with a resumed session the broker
	// sends queued requests before Connect returns, and they need an answer too.
	c := r.client.Load()
	if c == nil {
		r.log.Warn("not connected, answer dropped", "topic", topic)
		return
	}
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if _, err := c.Publish(ctx, &paho.Publish{Topic: topic, QoS: 1, Payload: payload}); err != nil {
			r.log.Warn("answer not sent", "topic", topic, "err", err)
		}
	}()
}

// New builds a reader.
func New(s Settings, h Handler, log *slog.Logger) (*Reader, error) {
	if _, err := address(s.URL); err != nil {
		return nil, err
	}
	if len(s.Filters) == 0 {
		return nil, errors.New("no topics to read: enable at least one profile")
	}
	if s.ClientID == "" {
		s.ClientID = "meteor-bridge"
	}
	if s.SessionExpiry <= 0 {
		s.SessionExpiry = 24 * time.Hour
	}
	return &Reader{s: s, handle: h, log: log}, nil
}

func address(raw string) (string, error) {
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "mqtt" || u.Hostname() == "" {
		return "", fmt.Errorf("BRIDGE_MQTT_URL %q is not mqtt://host:port", raw)
	}
	port := u.Port()
	if port == "" {
		port = "1883"
	}
	return net.JoinHostPort(u.Hostname(), port), nil
}

// Connected reports whether the session is up.
func (r *Reader) Connected() bool { return r.connected.Load() }

// LastConnected is when the session was last up (zero if never).
func (r *Reader) LastConnected() time.Time {
	n := r.lastUp.Load()
	if n == 0 {
		return time.Time{}
	}
	return time.Unix(0, n)
}

// Run connects and reconnects with backoff until ctx ends.
func (r *Reader) Run(ctx context.Context) {
	delay := time.Second
	for ctx.Err() == nil {
		up, err := r.session(ctx)
		r.connected.Store(false)
		// Only a session that was up has deliveries the broker may send again;
		// a failed attempt must not prune what the last real session kept.
		if up && r.s.OnSessionEnd != nil {
			r.s.OnSessionEnd(time.Now().UTC())
		}
		if ctx.Err() != nil {
			return
		}
		if up {
			delay = time.Second
		}
		r.log.Warn("local broker connection lost", "err", err, "retry_in", delay)
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		delay = min(delay*2, 30*time.Second)
	}
}

func (r *Reader) session(ctx context.Context) (bool, error) {
	addr, _ := address(r.s.URL)
	dctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	raw, err := (&net.Dialer{}).DialContext(dctx, "tcp", addr)
	if err != nil {
		return false, err
	}
	defer raw.Close()
	lost := make(chan error, 1)
	report := func(err error) {
		select {
		case lost <- err:
		default:
		}
	}
	var c *paho.Client
	c = paho.NewClient(paho.ClientConfig{
		ClientID:                   r.s.ClientID,
		Conn:                       packets.NewThreadSafeConn(raw),
		EnableManualAcknowledgment: true,
		SendAcksInterval:           ackInterval,
		OnPublishReceived: []func(paho.PublishReceived) (bool, error){func(pr paho.PublishReceived) (bool, error) {
			if err := r.handle(pr.Packet.Topic, pr.Packet.Payload, time.Now().UTC(), pr.Packet.Duplicate(), pr.Packet.PacketID); err != nil {
				// Not acknowledged: the broker keeps it for the next session.
				report(fmt.Errorf("could not keep a message, reconnecting: %w", err))
				return true, nil
			}
			if err := c.Ack(pr.Packet); err != nil {
				report(err)
			}
			return true, nil
		}},
		OnClientError:      func(err error) { report(err) },
		OnServerDisconnect: func(d *paho.Disconnect) { report(fmt.Errorf("broker closed the session (reason %d)", d.ReasonCode)) },
	})
	r.client.Store(c)
	expiry := uint32(r.s.SessionExpiry / time.Second)
	conn := &paho.Connect{
		ClientID:   r.s.ClientID,
		KeepAlive:  30,
		CleanStart: false,
		Properties: &paho.ConnectProperties{SessionExpiryInterval: &expiry},
	}
	if r.s.Username != "" {
		conn.Username, conn.UsernameFlag = r.s.Username, true
		conn.Password, conn.PasswordFlag = []byte(r.s.Password), true
	}
	ack, err := c.Connect(dctx, conn)
	if err != nil {
		if ack != nil && (ack.ReasonCode == 0x86 || ack.ReasonCode == 0x87) {
			return false, fmt.Errorf("the local broker refused the bridge's login (reason %d)", ack.ReasonCode)
		}
		return false, fmt.Errorf("connect: %w", err)
	}
	subs := make([]paho.SubscribeOptions, 0, len(r.s.StateTopics)+len(r.s.Filters))
	for _, topic := range r.s.StateTopics {
		subs = append(subs, paho.SubscribeOptions{Topic: topic, QoS: 1, RetainHandling: 0})
	}
	for _, f := range r.s.Filters {
		// RetainHandling 1: retained messages only for a new subscription, not on
		// every reconnect of the persistent session (they would be new readings).
		subs = append(subs, paho.SubscribeOptions{Topic: f, QoS: 1, RetainHandling: 1})
	}
	if _, err := c.Subscribe(dctx, &paho.Subscribe{Subscriptions: subs}); err != nil {
		_ = c.Disconnect(&paho.Disconnect{})
		return false, fmt.Errorf("subscribe: %w", err)
	}
	r.connected.Store(true)
	r.lastUp.Store(time.Now().UnixNano())
	r.log.Info("reading the local broker", "broker", addr, "topics", r.s.Filters)
	select {
	case <-ctx.Done():
		// Acknowledgements go out in batches: let the last one leave, so the
		// broker does not send those messages again to the next process.
		time.Sleep(3 * ackInterval)
		_ = c.Disconnect(&paho.Disconnect{})
		return true, nil
	case err = <-lost:
	case <-c.Done():
		err = errors.New("connection closed")
	}
	raw.Close()
	select {
	case <-c.Done():
	case <-time.After(5 * time.Second):
	}
	return true, err
}
