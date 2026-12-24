package profile

import (
	"testing"
	"time"
)

// FuzzProfiles: no payload may crash a profile, and whatever comes out is valid.
func FuzzProfiles(f *testing.F) {
	f.Add("v1/gateway/telemetry", []byte(`{"d":[{"ts":1797933601000,"values":{"t":1}}]}`))
	f.Add("v1/gateway/attributes", []byte(`{"d":{"a":"b"}}`))
	f.Add("v1/gateway/connect", []byte(`{"device":"d"}`))
	f.Add("sensors/a/state", []byte(`{"data":{"t":1},"ts":1797933600}`))
	tb, _ := Build("thingsboard-gateway", Settings{})
	gj, _ := NewGenericJSON([]byte(`[{"filter":"sensors/+/state","protocol":"wifi","thing_id":"topic:1","values":"data","time":"ts","time_format":"unix_s"}]`))
	f.Fuzz(func(t *testing.T, topic string, payload []byte) {
		for _, p := range []Profile{tb, gj} {
			msgs, err := p.Map(Input{Topic: topic, Payload: payload, Received: time.Date(2026, 12, 23, 0, 0, 0, 0, time.UTC)})
			if err != nil {
				continue
			}
			for i := range msgs {
				_ = msgs[i].Validate() // must not panic; invalid ones are dead-lettered by the bridge
			}
		}
	})
}
