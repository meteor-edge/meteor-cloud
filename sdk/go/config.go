package meteorcloud

import (
	"fmt"
	"net/netip"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

// DefaultTokenFile is where MeteorCloud mounts the application token on a device.
const DefaultTokenFile = "/run/secrets/meteorcloud-token"

// Config is how a client reaches MeteorCloud. Most applications use
// [ConfigFromEnv]: MeteorCloud sets the variables for applications it deploys to
// a device, and a cloud application sets the same ones itself.
//
//	METEORCLOUD_ENDPOINT        base URL of the data API, e.g. https://data.example.com
//	METEORCLOUD_TOKEN_FILE      file holding the application token (default /run/secrets/meteorcloud-token)
//	METEORCLOUD_TOKEN           the token itself; prefer the file
//	METEORCLOUD_APP_ID          application name (informational)
//	METEORCLOUD_DEVICE_ID       device the application runs on (informational)
//	METEORCLOUD_ENVIRONMENT     environment name (informational)
//	METEORCLOUD_CA_FILE         CA bundle for a private certificate authority
//	METEORCLOUD_TIMEOUT         seconds for one HTTP request (default 10)
//	METEORCLOUD_RETRY_TIME      seconds to keep retrying a failed call (default 30)
//	METEORCLOUD_ALLOW_INSECURE  true allows http:// to a public address
//
// The identity a call acts as always comes from the token.
type Config struct {
	Endpoint    string
	Token       string
	TokenFile   string
	AppID       string
	DeviceID    string
	Environment string
	CAFile      string
	// Timeout is the limit for one HTTP request (default 10 s).
	Timeout time.Duration
	// RetryTime is how long a call keeps retrying network errors, overload and
	// rate limits (default 30 s). A negative value means no retries.
	RetryTime time.Duration
	// ReconnectMaxDelay is the longest pause between reconnects of the live connection (default 30 s).
	ReconnectMaxDelay time.Duration
	// SubscriptionBuffer is how many events a subscription holds before the SDK
	// stops reading the connection (backpressure, default 1000).
	SubscriptionBuffer int
	// AllowInsecure allows http:// to a public address. The token would travel unencrypted.
	AllowInsecure bool
}

// ConfigFromEnv reads the METEORCLOUD_* environment variables.
func ConfigFromEnv() (Config, error) {
	return ConfigFromLookup(os.LookupEnv)
}

// ConfigFromMap reads settings from a map with the same names as the environment variables.
func ConfigFromMap(env map[string]string) (Config, error) {
	return ConfigFromLookup(func(k string) (string, bool) { v, ok := env[k]; return v, ok })
}

// ConfigFromLookup reads settings through lookup, which works like [os.LookupEnv].
func ConfigFromLookup(lookup func(string) (string, bool)) (Config, error) {
	get := func(name string) string {
		v, _ := lookup(name)
		return strings.TrimSpace(v)
	}
	c := Config{
		Endpoint:      get("METEORCLOUD_ENDPOINT"),
		Token:         get("METEORCLOUD_TOKEN"),
		TokenFile:     get("METEORCLOUD_TOKEN_FILE"),
		AppID:         get("METEORCLOUD_APP_ID"),
		DeviceID:      get("METEORCLOUD_DEVICE_ID"),
		Environment:   get("METEORCLOUD_ENVIRONMENT"),
		CAFile:        get("METEORCLOUD_CA_FILE"),
		AllowInsecure: truthy(get("METEORCLOUD_ALLOW_INSECURE")),
	}
	if c.Token == "" && c.TokenFile == "" {
		c.TokenFile = DefaultTokenFile
	}
	for _, s := range []struct {
		name string
		dst  *time.Duration
	}{{"METEORCLOUD_TIMEOUT", &c.Timeout}, {"METEORCLOUD_RETRY_TIME", &c.RetryTime}} {
		raw := get(s.name)
		if raw == "" {
			continue
		}
		secs, err := strconv.ParseFloat(raw, 64)
		if err != nil || secs < 0 {
			return Config{}, newError(ErrConfiguration, "bad_setting", s.name+" must be a number of seconds", 0)
		}
		*s.dst = time.Duration(secs * float64(time.Second))
	}
	if c.RetryTime == 0 && get("METEORCLOUD_RETRY_TIME") != "" {
		c.RetryTime = -1 // an explicit 0 means no retries; a zero field means the default
	}
	if err := c.normalize(); err != nil {
		return Config{}, err
	}
	return c, nil
}

func truthy(v string) bool {
	switch strings.ToLower(v) {
	case "1", "true", "yes":
		return true
	}
	return false
}

// normalize checks the settings, fills in defaults and trims the endpoint.
func (c *Config) normalize() error {
	endpoint := strings.TrimRight(strings.TrimSpace(c.Endpoint), "/")
	if endpoint == "" {
		return newError(ErrConfiguration, "no_endpoint",
			"No endpoint. Set METEORCLOUD_ENDPOINT, for example https://data.example.com", 0)
	}
	if !strings.HasPrefix(endpoint, "https://") && !strings.HasPrefix(endpoint, "http://") {
		return newError(ErrConfiguration, "bad_endpoint", "METEORCLOUD_ENDPOINT must start with https:// or http://", 0)
	}
	u, err := url.Parse(endpoint)
	if err != nil || u.Host == "" {
		return newError(ErrConfiguration, "bad_endpoint", fmt.Sprintf("METEORCLOUD_ENDPOINT %q is not a URL", endpoint), 0)
	}
	if u.Scheme == "http" && !c.AllowInsecure && !localHost(u.Hostname()) {
		return newError(ErrConfiguration, "insecure_endpoint",
			"METEORCLOUD_ENDPOINT uses http:// to a public address, which would send the token unencrypted. "+
				"Use https://, or set METEORCLOUD_ALLOW_INSECURE=true if you accept that.", 0)
	}
	c.Endpoint = endpoint
	if c.Token == "" && c.TokenFile == "" {
		return newError(ErrConfiguration, "no_credentials", "No credentials. Set METEORCLOUD_TOKEN_FILE (or METEORCLOUD_TOKEN).", 0)
	}
	if c.Timeout == 0 {
		c.Timeout = 10 * time.Second
	}
	if c.RetryTime == 0 {
		c.RetryTime = 30 * time.Second
	} else if c.RetryTime < 0 {
		c.RetryTime = 0
	}
	if c.ReconnectMaxDelay == 0 {
		c.ReconnectMaxDelay = 30 * time.Second
	}
	if c.SubscriptionBuffer <= 0 {
		c.SubscriptionBuffer = 1000
	}
	return nil
}

// localHost reports whether plain http is acceptable: this machine, a private
// network address, or a single-label name such as a container or LAN host name.
func localHost(host string) bool {
	if host == "localhost" || strings.HasSuffix(host, ".localhost") {
		return true
	}
	addr, err := netip.ParseAddr(host)
	if err != nil {
		return host != "" && !strings.Contains(host, ".")
	}
	addr = addr.Unmap()
	return addr.IsLoopback() || addr.IsPrivate() || addr.IsLinkLocalUnicast()
}
