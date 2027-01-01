package local

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net"
	"os"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/eclipse/paho.golang/packets"
	"github.com/eclipse/paho.golang/paho"
)

// Needs a broker: BRIDGE_TEST_MQTT_URL=mqtt://127.0.0.1:1883 (CI starts eclipse-mosquitto).
func brokerURL(t *testing.T) string {
	u := os.Getenv("BRIDGE_TEST_MQTT_URL")
	if u == "" {
		t.Skip("BRIDGE_TEST_MQTT_URL not set")
	}
	return u
}

func publish(t *testing.T, url, topic string, payloads ...string) {
	t.Helper()
	addr, _ := address(url)
	conn, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	c := paho.NewClient(paho.ClientConfig{Conn: packets.NewThreadSafeConn(conn)})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := c.Connect(ctx, &paho.Connect{ClientID: "test-pub-" + t.Name(), CleanStart: true, KeepAlive: 10}); err != nil {
		t.Fatal(err)
	}
	for _, p := range payloads {
		if _, err := c.Publish(ctx, &paho.Publish{Topic: topic, QoS: 1, Payload: []byte(p)}); err != nil {
			t.Fatal(err)
		}
	}
	_ = c.Disconnect(&paho.Disconnect{})
}

// A message the handler could not keep is delivered again after reconnect,
// and messages published while the bridge is away are queued for it.
func TestNotAckedIsRedeliveredAndAwayIsQueued(t *testing.T) {
	url := brokerURL(t)
	topic := "test/" + t.Name()
	var mu sync.Mutex
	var got []string
	var fail atomic.Bool
	fail.Store(true)
	r, err := New(Settings{URL: url, ClientID: "bridge-" + t.Name(), Filters: []string{topic}, SessionExpiry: time.Minute},
		func(_ string, p []byte, _ time.Time, _ bool, _ uint16) error {
			if fail.Swap(false) {
				return errors.New("disk full")
			}
			mu.Lock()
			got = append(got, string(p))
			mu.Unlock()
			return nil
		}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { r.Run(ctx); close(done) }()
	waitFor(t, r.Connected)
	publish(t, url, topic, "one")
	waitFor(t, func() bool { mu.Lock(); defer mu.Unlock(); return len(got) == 1 })
	cancel()
	<-done
	// Away: the persistent session queues these.
	publish(t, url, topic, "two", "three")
	ctx2, cancel2 := context.WithCancel(context.Background())
	defer cancel2()
	go r.Run(ctx2)
	waitFor(t, func() bool { mu.Lock(); defer mu.Unlock(); return len(got) > 0 && got[len(got)-1] == "three" })
	mu.Lock()
	defer mu.Unlock()
	// At least once: an acknowledgement still in flight at shutdown means a
	// repeat, which the bridge turns into the same id (a duplicate in the cloud).
	var unique []string
	for _, g := range got {
		if len(unique) == 0 || unique[len(unique)-1] != g {
			unique = append(unique, g)
		}
	}
	if len(unique) != 3 || unique[0] != "one" || unique[1] != "two" || unique[2] != "three" {
		t.Fatalf("got %v", got)
	}
}

// A retained state topic is read again in a session that goes on; other retained topics are not.
func TestStateTopicIsReadAtEveryConnect(t *testing.T) {
	url := brokerURL(t)
	base := "test/" + t.Name()
	addr, _ := address(url)
	conn, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	c := paho.NewClient(paho.ClientConfig{Conn: packets.NewThreadSafeConn(conn)})
	ctx := t.Context()
	if _, err := c.Connect(ctx, &paho.Connect{ClientID: "test-pub-" + t.Name(), CleanStart: true, KeepAlive: 10}); err != nil {
		t.Fatal(err)
	}
	for _, topic := range []string{"/other", "/list"} {
		if _, err := c.Publish(ctx, &paho.Publish{Topic: base + topic, QoS: 1, Retain: true, Payload: []byte("x")}); err != nil {
			t.Fatal(err)
		}
	}
	var lists, others atomic.Int32
	r, err := New(Settings{URL: url, ClientID: "bridge-" + t.Name(), Filters: []string{base + "/#"}, StateTopics: []string{base + "/list"}, SessionExpiry: time.Minute},
		func(topic string, _ []byte, _ time.Time, _ bool, _ uint16) error {
			if topic == base+"/list" {
				lists.Add(1)
			} else {
				others.Add(1)
			}
			return nil
		}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	run := func() {
		rctx, cancel := context.WithCancel(ctx)
		done := make(chan struct{})
		go func() { r.Run(rctx); close(done) }()
		waitFor(t, func() bool { return lists.Load() > 0 && others.Load() > 0 })
		time.Sleep(300 * time.Millisecond) // the list may come once per subscription
		cancel()
		<-done
	}
	run()
	lists.Store(0)
	run()
	if n := others.Load(); n != 1 {
		t.Fatalf("the other topic was read %d times, want 1", n)
	}
}

func waitFor(t *testing.T, ok func() bool) {
	t.Helper()
	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		if ok() {
			return
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatal("timed out")
}

func TestBadURL(t *testing.T) {
	if _, err := New(Settings{URL: "http://x", Filters: []string{"a"}}, nil, nil); err == nil {
		t.Fatal("http URL accepted")
	}
	if _, err := New(Settings{URL: "mqtt://x"}, nil, nil); err == nil {
		t.Fatal("no filters accepted")
	}
}

func TestFailedConnectAttemptsDoNotEndASession(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close() // nothing listens there now: every attempt fails
	var ended atomic.Int32
	r, err := New(Settings{
		URL:          "mqtt://" + addr,
		ClientID:     "t",
		Filters:      []string{"x/#"},
		OnSessionEnd: func(time.Time) { ended.Add(1) },
	}, func(string, []byte, time.Time, bool, uint16) error { return nil }, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2500*time.Millisecond)
	defer cancel()
	r.Run(ctx) // two or more failed attempts
	if n := ended.Load(); n != 0 {
		t.Fatalf("OnSessionEnd called %d times without a session", n)
	}
}
