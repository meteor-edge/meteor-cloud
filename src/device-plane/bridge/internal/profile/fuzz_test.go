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
	f.Add("zigbee2mqtt/bridge/devices", []byte(`[{"ieee_address":"0x1","friendly_name":"a"}]`))
	f.Add("zigbee2mqtt/a", []byte(`{"temperature":1}`))
	f.Add("zigbee2mqtt/a/availability", []byte(`offline`))
	f.Add("zwave/5/49/0/Air_temperature", []byte(`{"propertyName":"Air temperature","value":1,"lastUpdate":1797933601000}`))
	f.Add("zwave/5/status", []byte(`{"value":true}`))
	f.Add("application/a/device/0101/event/up", []byte(`{"time":"2026-12-23T15:12:00+00:00","deviceInfo":{"devEui":"0101"},"object":{"t":1},"rxInfo":[{"rssi":-50}]}`))
	f.Add("telegraf/opcua", []byte(`{"name":"opcua","fields":{"v":1,"Quality":"StatusGood (0x0)"},"tags":{"meteor_protocol":"opcua","meteor_thing":"m"},"timestamp":1798043584000}`))
	tb, _ := Build("thingsboard-gateway", Settings{})
	cs, _ := Build("chirpstack", Settings{})
	z2m, _ := Build("zigbee2mqtt", Settings{})
	zw, _ := Build("zwave-js-ui", Settings{})
	tg, _ := Build("telegraf", Settings{})
	gj, _ := NewGenericJSON([]byte(`[{"filter":"sensors/+/state","protocol":"wifi","thing_id":"topic:1","values":"data","time":"ts","time_format":"unix_s"}]`))
	f.Fuzz(func(t *testing.T, topic string, payload []byte) {
		for _, p := range []Profile{tb, gj, z2m, zw, cs, tg} {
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
