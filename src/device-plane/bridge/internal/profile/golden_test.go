package profile

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"os"
	"path/filepath"
	"testing"
	"time"

	"meteorcloud/bridge/internal/thing"
)

var update = flag.Bool("update", false, "rewrite want.jsonl from the profiles' output")

// line is one input.jsonl entry: a topic, the payload (JSON, or text in
// payload_text for broken payloads) and when the bridge received it.
type line struct {
	Topic       string          `json:"topic"`
	Payload     json.RawMessage `json:"payload"`
	PayloadText string          `json:"payload_text"`
	Received    time.Time       `json:"received"`
}

// result is one want.jsonl entry: a message, or the error for an input line.
type result struct {
	Line    int            `json:"line"`
	Message *thing.Message `json:"message,omitempty"`
	Error   bool           `json:"error,omitempty"`
	Ignored bool           `json:"ignored,omitempty"`
}

// TestGolden runs every case under ../../testdata/<profile>/<case>/. A case from
// a real device (a recording of its local broker) is just another folder.
func TestGolden(t *testing.T) {
	root := filepath.Join("..", "..", "testdata")
	profiles, err := os.ReadDir(root)
	if err != nil {
		t.Fatal(err)
	}
	cases := 0
	for _, pd := range profiles {
		if !pd.IsDir() {
			continue
		}
		dirs, _ := os.ReadDir(filepath.Join(root, pd.Name()))
		for _, cd := range dirs {
			if !cd.IsDir() {
				continue
			}
			cases++
			dir := filepath.Join(root, pd.Name(), cd.Name())
			t.Run(pd.Name()+"/"+cd.Name(), func(t *testing.T) { runCase(t, pd.Name(), dir) })
		}
	}
	if cases == 0 {
		t.Fatal("no golden cases found")
	}
}

func runCase(t *testing.T, name, dir string) {
	settings := Settings{}
	if b, err := os.ReadFile(filepath.Join(dir, "config.json")); err == nil {
		if err := json.Unmarshal(b, &settings); err != nil {
			t.Fatalf("config.json: %v", err)
		}
	}
	if mf, ok := settings["MAPPINGS_FILE"]; ok {
		b, err := os.ReadFile(filepath.Join(dir, mf))
		if err != nil {
			t.Fatal(err)
		}
		settings["MAPPINGS"] = string(b)
		delete(settings, "MAPPINGS_FILE")
	}
	p, err := Build(name, settings)
	if err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(filepath.Join(dir, "input.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	var got bytes.Buffer
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	n := 0
	for sc.Scan() {
		n++
		if len(bytes.TrimSpace(sc.Bytes())) == 0 {
			continue
		}
		var in line
		if err := json.Unmarshal(sc.Bytes(), &in); err != nil {
			t.Fatalf("input line %d: %v", n, err)
		}
		payload := []byte(in.Payload)
		if in.PayloadText != "" {
			payload = []byte(in.PayloadText)
		}
		if !matchesAny(p.Filters(), in.Topic) {
			t.Fatalf("input line %d: topic %q is not under the profile's filters %v", n, in.Topic, p.Filters())
		}
		msgs, err := p.Map(Input{Topic: in.Topic, Payload: payload, Received: in.Received})
		if k, ok := p.(Keeper); ok {
			k.Kept()
		}
		var partial *PartialError
		switch {
		case errors.As(err, &partial):
			for i := range msgs {
				if err := msgs[i].Validate(); err != nil {
					t.Fatalf("input line %d: invalid message: %v", n, err)
				}
				writeResult(t, &got, result{Line: n, Message: &msgs[i]})
			}
			writeResult(t, &got, result{Line: n, Error: true})
		case errors.Is(err, ErrIgnored):
			writeResult(t, &got, result{Line: n, Ignored: true})
		case err != nil:
			writeResult(t, &got, result{Line: n, Error: true})
		default:
			for i := range msgs {
				if err := msgs[i].Validate(); err != nil {
					t.Fatalf("input line %d: invalid message: %v", n, err)
				}
				writeResult(t, &got, result{Line: n, Message: &msgs[i]})
			}
		}
	}
	if err := sc.Err(); err != nil {
		t.Fatalf("input.jsonl after line %d: %v", n, err) // never write a want.jsonl that skipped lines
	}
	wantPath := filepath.Join(dir, "want.jsonl")
	if *update {
		if err := os.WriteFile(wantPath, got.Bytes(), 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	want, err := os.ReadFile(wantPath)
	if err != nil {
		t.Fatalf("%v (run go test ./internal/profile -update to create it, then review it)", err)
	}
	if !bytes.Equal(bytes.TrimSpace(want), bytes.TrimSpace(got.Bytes())) {
		t.Errorf("output differs from %s\n--- got\n%s", wantPath, got.String())
	}
}

func writeResult(t *testing.T, w *bytes.Buffer, r result) {
	b, err := json.Marshal(r)
	if err != nil {
		t.Fatal(err)
	}
	w.Write(b)
	w.WriteByte('\n')
}

func matchesAny(filters []string, topic string) bool {
	for _, f := range filters {
		if Match(f, topic) {
			return true
		}
	}
	return false
}

func TestBadSettingsFailAtStartup(t *testing.T) {
	if _, err := Build("thingsboard-gateway", Settings{"PROTOCOL": "OPC_UA"}); err == nil {
		t.Error("a protocol that is no stream segment must be refused")
	}
	bad := []string{
		`[{"filter":"sensors/#/state","protocol":"wifi","thing_id":"topic:1"}]`,
		`[{"filter":"sensors/a+","protocol":"wifi","thing_id":"topic:1"}]`,
		`[{"filter":"sensors/+","protocol":"Wi Fi","thing_id":"topic:1"}]`,
	}
	for _, m := range bad {
		if _, err := NewGenericJSON([]byte(m)); err == nil {
			t.Errorf("accepted %s", m)
		}
	}
	if _, err := NewGenericJSON([]byte(`[{"filter":"sensors/+/state","protocol":"wifi","thing_id":"topic:1"}]`)); err != nil {
		t.Error(err)
	}
}

func TestThingsBoardRepliesOnlyToSessionLimits(t *testing.T) {
	p, _ := Build("thingsboard-gateway", Settings{})
	r := p.(Replier)
	if got := r.Replies(Input{Topic: "v1/devices/me/rpc/request/12", Payload: []byte(`{"method":"getSessionLimits"}`)}); len(got) != 1 || got[0].Topic != "v1/devices/me/rpc/response/12" {
		t.Fatalf("%+v", got)
	}
	for _, in := range []Input{
		{Topic: "v1/devices/me/rpc/request/12", Payload: []byte(`{"method":"reboot"}`)},
		{Topic: "v1/devices/me/rpc/request/", Payload: []byte(`{"method":"getSessionLimits"}`)},
		{Topic: "v1/gateway/telemetry", Payload: []byte(`{"method":"getSessionLimits"}`)},
	} {
		if got := r.Replies(in); len(got) != 0 {
			t.Errorf("%s: %+v", in.Topic, got)
		}
	}
}

func TestUnknownProfile(t *testing.T) {
	if _, err := Build("no-such-app", Settings{}); !errors.Is(err, ErrUnknown) {
		t.Fatalf("got %v, want ErrUnknown", err)
	}
	// A bad setting of a known profile is not "unknown": the bridge must stop on it.
	if _, err := Build("zigbee2mqtt", Settings{"BASE_TOPIC": "a/+"}); err == nil || errors.Is(err, ErrUnknown) {
		t.Fatalf("got %v, want a settings error", err)
	}
}

func TestZigbeeButtonPressAsTextIsIgnored(t *testing.T) {
	p, err := Build("zigbee2mqtt", Settings{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := p.Map(Input{Topic: "zigbee2mqtt/Remote/action", Payload: []byte("single")}); !errors.Is(err, ErrIgnored) {
		t.Fatalf("got %v, want ErrIgnored", err)
	}
	if _, err := p.Map(Input{Topic: "zigbee2mqtt/Remote", Payload: []byte("single")}); err == nil || errors.Is(err, ErrIgnored) {
		t.Fatalf("got %v, want an error about the output format", err)
	}
	// A device that is itself named action.
	if _, err := p.Map(Input{Topic: "zigbee2mqtt/action", Payload: []byte("single")}); err == nil || errors.Is(err, ErrIgnored) {
		t.Fatalf("got %v, want an error about the output format", err)
	}
}
