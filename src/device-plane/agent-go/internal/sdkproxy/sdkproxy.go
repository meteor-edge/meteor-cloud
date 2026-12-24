// Package sdkproxy is the module that lets containers reach the data plane
// as http://data-api:8082. It forwards those requests to the installation's
// public data-plane URL. The application token stays in the container; this
// proxy does not add credentials.
package sdkproxy

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/credstore"
)

const (
	name = "sdkproxy"
	port = "8082"
)

// Module serves the local SDK endpoint on the Docker bridges.
type Module struct {
	// Listen replaces the Docker-bridge addresses (tests).
	Listen []string
}

// Name implements agent.Module.
func (m *Module) Name() string { return name }

// Critical implements agent.Module.
func (m *Module) Critical() bool { return false }

// Run implements agent.Module.
func (m *Module) Run(ctx context.Context, d agent.Deps) error {
	addrs := m.Listen
	if len(addrs) == 0 {
		addrs = bridgeAddrs()
	}
	handler := &proxy{upstreamFile: filepath.Join(d.Paths.AppCredentialsDir(), credstore.UpstreamFile)}
	servers := make([]*http.Server, 0, len(addrs))
	for _, addr := range addrs {
		ln, err := net.Listen("tcp", addr)
		if err != nil {
			for _, s := range servers {
				_ = s.Close()
			}
			return fmt.Errorf("sdk proxy listen %s: %w", addr, err)
		}
		srv := &http.Server{Handler: handler, ReadHeaderTimeout: 10 * time.Second}
		servers = append(servers, srv)
		go func() { _ = srv.Serve(ln) }()
	}
	d.Health.Set(name, agent.StateRunning, nil)
	<-ctx.Done()
	for _, s := range servers {
		_ = s.Close()
	}
	return nil
}

type proxy struct {
	upstreamFile string
}

func (p *proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	raw, err := os.ReadFile(p.upstreamFile)
	if err != nil || strings.TrimSpace(string(raw)) == "" {
		http.Error(w, "data plane address is not ready", http.StatusServiceUnavailable)
		return
	}
	target, err := url.Parse(strings.TrimSpace(string(raw)))
	if err != nil || target.Scheme == "" || target.Host == "" {
		http.Error(w, "data plane address is not ready", http.StatusServiceUnavailable)
		return
	}
	reverse := httputil.NewSingleHostReverseProxy(target)
	reverse.ErrorHandler = func(rw http.ResponseWriter, _ *http.Request, _ error) {
		http.Error(rw, "data plane is unreachable", http.StatusBadGateway)
	}
	reverse.ServeHTTP(w, r)
}

func bridgeAddrs() []string {
	ifaces, err := net.Interfaces()
	if err != nil {
		return []string{net.JoinHostPort("127.0.0.1", port)}
	}
	var out []string
	for _, iface := range ifaces {
		if iface.Name != "docker0" && !strings.HasPrefix(iface.Name, "br-") {
			continue
		}
		addrs, err := iface.Addrs()
		if err != nil {
			continue
		}
		for _, addr := range addrs {
			ipnet, ok := addr.(*net.IPNet)
			if !ok || ipnet.IP.To4() == nil {
				continue
			}
			out = append(out, net.JoinHostPort(ipnet.IP.String(), port))
		}
	}
	if len(out) == 0 {
		return []string{net.JoinHostPort("127.0.0.1", port)}
	}
	return out
}
