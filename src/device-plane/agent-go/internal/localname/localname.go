// Package localname is the module that gives the device a stable name on its
// local network: meteor-<public id>.local, answered over mDNS (multicast DNS)
// with the device's current address. Sensors and phones on the same network
// use the name instead of an IP that DHCP may change. It needs no avahi and
// runs next to it: the socket is bound to the mDNS group address, so it gets
// only multicast questions and never takes avahi's unicast traffic on 5353.
//
// The public ID comes with the heartbeat answer and is kept in device.json, so
// the name also works when the device starts without internet. config.json
// "local_name": "off" turns it off.
package localname

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"os"
	"strings"
	"syscall"
	"time"

	"golang.org/x/net/ipv4"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/config"
)

const (
	name = "local_name"
	// rescan is how often interfaces and addresses are checked for changes.
	rescan = 30 * time.Second
	// idle is how long to wait for a public ID or for the setting to be on again.
	idle = 30 * time.Second
	// announceGap spaces the two announcements RFC 6762 asks for.
	announceGap = time.Second
)

var group = &net.UDPAddr{IP: net.IPv4(224, 0, 0, 251), Port: Port}

// skipInterfaces are virtual interfaces: containers and their bridges, VPNs.
// A bridge that carries the LAN (br0) is not one of them.
// Cellular and PPP uplinks face the provider, not the local network.
var skipInterfaces = []string{"lo", "docker", "veth", "br-", "virbr", "wg", "tun", "tap", "cni", "flannel", "zt", "tailscale", "ppp", "wwan", "rmnet"}

// Module answers mDNS questions for the device's local name.
type Module struct{}

// Name implements agent.Module.
func (*Module) Name() string { return name }

// Critical implements agent.Module.
func (*Module) Critical() bool { return false }

// Run implements agent.Module.
func (*Module) Run(ctx context.Context, d agent.Deps) error {
	cfgChanged := d.Signals.Subscribe(agent.Is(agent.ConfigChanged{}))
	defer cfgChanged.Close()
	for {
		d.Health.Tick(name)
		host, _ := wanted(d)
		if host == "" {
			d.Health.Set(name, agent.StateWaiting, nil)
			if !wait(ctx, cfgChanged, idle) {
				return nil
			}
			continue
		}
		if err := serve(ctx, d, cfgChanged, host); err != nil {
			return err
		}
		if ctx.Err() != nil {
			return nil
		}
	}
}

// wanted returns the name to answer for, or "" and why not.
func wanted(d agent.Deps) (string, string) {
	if c, err := config.Load(d.Paths.ConfigFile); err == nil && strings.EqualFold(c.LocalName, "off") {
		return "", "turned off in config.json"
	}
	id := d.Identity.PublicID()
	if !validPublicID(id) {
		return "", "no public ID yet (it comes with the first heartbeat)"
	}
	return Name(id), ""
}

func wait(ctx context.Context, cfgChanged *agent.Subscription, dur time.Duration) bool {
	t := time.NewTimer(dur)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-cfgChanged.C():
		cfgChanged.Take()
	case <-t.C:
	}
	return true
}

// serve answers for host until ctx ends, the setting changes or the name changes.
func serve(ctx context.Context, d agent.Deps, cfgChanged *agent.Subscription, host string) error {
	pc, err := groupConn()
	if err != nil {
		d.Health.Set(name, agent.StateFailed, err)
		d.Log.Warn("local name: cannot open the mDNS port", "err", err)
		// Not fatal for the agent: look again later.
		wait(ctx, cfgChanged, idle)
		return nil
	}
	defer pc.Close()
	p := ipv4.NewPacketConn(pc)
	if err := p.SetControlMessage(ipv4.FlagInterface, true); err != nil {
		return err
	}
	_ = p.SetMulticastTTL(255)
	_ = p.SetMulticastLoopback(false)

	r := &responder{d: d, p: p, host: host, joined: map[int]netip.Prefix{}}
	r.refresh()
	d.Health.Set(name, agent.StateRunning, nil)
	d.Log.Info("local name on", "name", host)

	done := make(chan struct{})
	go func() {
		defer close(done)
		r.read()
	}()
	tick := time.NewTicker(rescan)
	defer tick.Stop()
	defer func() {
		pc.Close()
		<-done
	}()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-done:
			return errors.New("local name: mDNS socket closed")
		case <-cfgChanged.C():
			cfgChanged.Take()
			if h, _ := wanted(d); h != host {
				d.Log.Info("local name changed", "old", host, "new", h)
				return nil
			}
		case <-tick.C:
			d.Health.Tick(name)
			if h, _ := wanted(d); h != host {
				return nil
			}
			r.refresh()
		}
	}
}

// groupConn opens UDP 224.0.0.251:5353. It is bound to the group address, not
// 0.0.0.0 (net.ListenPacket would bind the wildcard for a multicast address):
// unicast to this host's port 5353 then still reaches avahi, which holds
// 0.0.0.0:5353. SO_REUSEADDR lets both have the port.
func groupConn() (net.PacketConn, error) {
	fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, syscall.IPPROTO_UDP)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), "mdns")
	defer f.Close() // FilePacketConn dups the descriptor
	if err := syscall.SetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_REUSEADDR, 1); err != nil {
		return nil, err
	}
	if err := syscall.Bind(fd, &syscall.SockaddrInet4{Port: Port, Addr: [4]byte{224, 0, 0, 251}}); err != nil {
		return nil, err
	}
	return net.FilePacketConn(f)
}

// responder is one open mDNS socket.
type responder struct {
	d    agent.Deps
	p    *ipv4.PacketConn
	host string
	// joined maps interface index to the IPv4 address (and its subnet) answered there.
	joined map[int]netip.Prefix
}

// refresh joins the group on new interfaces and announces new addresses.
func (r *responder) refresh() {
	now := localInterfaces()
	for idx, addr := range now {
		old, ok := r.joined[idx]
		if !ok {
			ifi, err := net.InterfaceByIndex(idx)
			if err != nil {
				continue
			}
			if err := r.p.JoinGroup(ifi, group); err != nil {
				r.d.Log.Warn("local name: join mDNS group", "interface", ifi.Name, "err", err)
				continue
			}
		}
		r.joined[idx] = addr
		if !ok || old != addr {
			r.announce(idx, addr)
		}
	}
	for idx := range r.joined {
		if _, ok := now[idx]; !ok {
			if ifi, err := net.InterfaceByIndex(idx); err == nil {
				_ = r.p.LeaveGroup(ifi, group)
			}
			delete(r.joined, idx)
		}
	}
}

func (r *responder) announce(idx int, addr netip.Prefix) {
	msg, err := announcement(r.host, addr.Addr())
	if err != nil {
		return
	}
	cm := out(idx, addr)
	_, _ = r.p.WriteTo(msg, cm, group)
	go func() {
		time.Sleep(announceGap)
		_, _ = r.p.WriteTo(msg, cm, group)
	}()
}

// read answers questions until the socket closes.
func (r *responder) read() {
	buf := make([]byte, 9000)
	for {
		n, cm, src, err := r.p.ReadFrom(buf)
		if err != nil {
			return
		}
		if cm == nil {
			continue
		}
		addr, ok := ifaceAddr(cm.IfIndex)
		if !ok {
			continue
		}
		from, _ := src.(*net.UDPAddr)
		if from == nil {
			continue
		}
		fromIP, ok := netip.AddrFromSlice(from.IP)
		// RFC 6762 section 11: answer only questions from the local link.
		if !ok || !addr.Contains(fromIP.Unmap()) {
			continue
		}
		legacy := from.Port != Port
		reply, err := answer(buf[:n], r.host, addr.Addr(), legacy)
		if err != nil {
			continue
		}
		if legacy {
			_, _ = r.p.WriteTo(reply, out(cm.IfIndex, addr), from)
		} else {
			_, _ = r.p.WriteTo(reply, out(cm.IfIndex, addr), group)
		}
	}
}

// out sends on interface idx from its own address (the socket is bound to the
// group address, which is never a valid source).
func out(idx int, addr netip.Prefix) *ipv4.ControlMessage {
	return &ipv4.ControlMessage{IfIndex: idx, Src: addr.Addr().AsSlice()}
}

// localInterfaces returns the up, multicast-capable physical interfaces with
// their IPv4 address.
func localInterfaces() map[int]netip.Prefix {
	found := map[int]netip.Prefix{}
	ifs, err := net.Interfaces()
	if err != nil {
		return found
	}
	for _, ifi := range ifs {
		if !usable(ifi) {
			continue
		}
		if a, ok := firstIPv4(ifi); ok {
			found[ifi.Index] = a
		}
	}
	return found
}

func ifaceAddr(idx int) (netip.Prefix, bool) {
	ifi, err := net.InterfaceByIndex(idx)
	if err != nil || !usable(*ifi) {
		return netip.Prefix{}, false
	}
	return firstIPv4(*ifi)
}

func usable(ifi net.Interface) bool {
	if ifi.Flags&net.FlagUp == 0 || ifi.Flags&net.FlagMulticast == 0 || ifi.Flags&net.FlagLoopback != 0 {
		return false
	}
	for _, p := range skipInterfaces {
		if strings.HasPrefix(ifi.Name, p) {
			return false
		}
	}
	return true
}

func firstIPv4(ifi net.Interface) (netip.Prefix, bool) {
	addrs, err := ifi.Addrs()
	if err != nil {
		return netip.Prefix{}, false
	}
	// A DHCP address first; a link-local one (169.254.x.x, no DHCP server) otherwise.
	var linkLocal netip.Prefix
	for _, a := range addrs {
		n, ok := a.(*net.IPNet)
		if !ok {
			continue
		}
		ip, ok := netip.AddrFromSlice(n.IP)
		if !ok {
			continue
		}
		ip = ip.Unmap()
		ones, _ := n.Mask.Size()
		pfx := netip.PrefixFrom(ip, ones)
		switch {
		case !ip.Is4() || ip.IsLoopback() || !pfx.IsValid():
		case ip.IsLinkLocalUnicast():
			if !linkLocal.IsValid() {
				linkLocal = pfx
			}
		default:
			return pfx, true
		}
	}
	return linkLocal, linkLocal.IsValid()
}
