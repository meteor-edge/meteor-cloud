package profile

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"meteorcloud/bridge/internal/thing"
)

// ChirpStack v4 (chirpstack/chirpstack) with its MQTT integration in JSON:
//
//	application/<app id>/device/<DevEUI>/event/up      {"time": "…", "deviceInfo": {"devEui": "…", "deviceName": "…", "deviceProfileName": "…"}, "fCnt": 10, "fPort": 1, "dr": 5, "object": {"temperature": 21.5}, "data": "AQI=", "rxInfo": [{"gatewayId": "…", "rssi": -57, "snr": 9.5}], "txInfo": {"frequency": 868100000}}
//	application/<app id>/device/<DevEUI>/event/join    {"time": "…", "deviceInfo": {…}, "devAddr": "…"}
//	application/<app id>/device/<DevEUI>/event/status  {"time": "…", "deviceInfo": {…}, "margin": 7, "batteryLevel": 87.5, "externalPowerSource": false}
//
// The thing key is "lorawan:<DevEUI>". An uplink's values are what the device
// profile's codec decoded ("object"); without a codec, the raw payload is sent
// as "data" (base64) with "f_port". The radio details (signal of the best
// gateway, frame counter, data rate) go in data.link. Other events (ack, txack,
// log, location, integration) and commands are ignored.
type chirpStack struct{}

func init() {
	Register("chirpstack", func(Settings) (Profile, error) { return chirpStack{}, nil })
}

func (chirpStack) Name() string { return "chirpstack" }

func (chirpStack) Filters() []string { return []string{"application/+/device/+/event/+"} }

type chirpEvent struct {
	Time       string `json:"time"`
	DeviceInfo struct {
		DevEUI            string `json:"devEui"`
		DeviceName        string `json:"deviceName"`
		DeviceProfileName string `json:"deviceProfileName"`
	} `json:"deviceInfo"`
	// up
	FCnt   *float64       `json:"fCnt"`
	FPort  *float64       `json:"fPort"`
	DR     *float64       `json:"dr"`
	Data   string         `json:"data"`
	Object map[string]any `json:"object"`
	RxInfo []struct {
		GatewayID string   `json:"gatewayId"`
		RSSI      *float64 `json:"rssi"`
		SNR       *float64 `json:"snr"`
	} `json:"rxInfo"`
	TxInfo struct {
		Frequency float64 `json:"frequency"`
	} `json:"txInfo"`
	// join
	DevAddr string `json:"devAddr"`
	// status
	Margin              *float64 `json:"margin"`
	BatteryLevel        *float64 `json:"batteryLevel"`
	BatteryLevelUnknown bool     `json:"batteryLevelUnavailable"`
	ExternalPowerSource *bool    `json:"externalPowerSource"`
}

func (chirpStack) Map(in Input) ([]thing.Message, error) {
	parts := strings.Split(in.Topic, "/")
	if len(parts) != 6 {
		return nil, ErrIgnored
	}
	event := parts[5]
	if event != "up" && event != "join" && event != "status" {
		return nil, ErrIgnored
	}
	var body chirpEvent
	if err := json.Unmarshal(in.Payload, &body); err != nil {
		return nil, fmt.Errorf("%s is not a ChirpStack JSON event (set the MQTT integration to JSON): %w", in.Topic, err)
	}
	eui := strings.ToLower(body.DeviceInfo.DevEUI)
	if eui == "" {
		eui = strings.ToLower(parts[3])
	}
	if eui == "" {
		return nil, fmt.Errorf("%s has no DevEUI", in.Topic)
	}
	at, sourceTime := in.Received, false
	if t, ok := parseTime(body.Time, "rfc3339"); ok {
		at, sourceTime = t.UTC(), true
	}

	var m thing.Message
	switch event {
	case "up":
		values := scalars(body.Object)
		if len(values) == 0 {
			if body.Data == "" {
				return nil, ErrIgnored // a frame with no payload (a MAC command only)
			}
			values = map[string]any{"data": body.Data}
			if body.FPort != nil {
				values["f_port"] = *body.FPort
			}
		}
		m = chirpMessage(thing.KindTelemetry, eui, body, at, values)
		m.Data.Link = chirpLink(body)
	case "join":
		m = chirpMessage(thing.KindEvent, eui, body, at, map[string]any{"dev_addr": body.DevAddr})
		m.Type, m.Data.Type = "thing.joined", "thing.joined"
	case "status":
		values := map[string]any{}
		if body.Margin != nil {
			values["margin"] = *body.Margin
		}
		// On external power the device reports battery 0, which is no battery level.
		external := body.ExternalPowerSource != nil && *body.ExternalPowerSource
		if body.BatteryLevel != nil && !body.BatteryLevelUnknown && !external {
			values["battery_level"] = *body.BatteryLevel
		}
		if body.ExternalPowerSource != nil {
			values["external_power"] = *body.ExternalPowerSource
		}
		if len(values) == 0 {
			return nil, ErrIgnored
		}
		m = chirpMessage(thing.KindTelemetry, eui, body, at, values)
		if _, ok := values["battery_level"]; ok {
			m.Data.Units = map[string]string{"battery_level": "%"}
		}
	}
	m.SourceTime = sourceTime
	m.ID = thing.StableID("cs", m)
	return []thing.Message{m}, nil
}

func chirpMessage(kind, eui string, body chirpEvent, at time.Time, values map[string]any) thing.Message {
	m := thing.New(kind, "lorawan", "chirpstack", eui, at, values)
	m.Data.Thing.Name = body.DeviceInfo.DeviceName
	m.Data.Thing.Model = body.DeviceInfo.DeviceProfileName
	return m
}

// chirpLink: the frame's radio details, with the gateway that heard it best.
func chirpLink(body chirpEvent) map[string]any {
	link := map[string]any{}
	if body.FCnt != nil {
		link["f_cnt"] = *body.FCnt
	}
	if body.DR != nil {
		link["dr"] = *body.DR
	}
	if body.TxInfo.Frequency > 0 {
		link["frequency"] = body.TxInfo.Frequency
	}
	best := -1
	for i, rx := range body.RxInfo {
		if rx.RSSI != nil && (best < 0 || body.RxInfo[best].RSSI == nil || *rx.RSSI > *body.RxInfo[best].RSSI) {
			best = i
		}
	}
	if best >= 0 {
		rx := body.RxInfo[best]
		link["gateway_id"] = rx.GatewayID
		link["rssi"] = *rx.RSSI
		if rx.SNR != nil {
			link["snr"] = *rx.SNR
		}
		link["gateways"] = float64(len(body.RxInfo))
	}
	if len(link) == 0 {
		return nil
	}
	return link
}
