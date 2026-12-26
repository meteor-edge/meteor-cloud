package localname

import (
	"errors"
	"net/netip"
	"strings"

	"golang.org/x/net/dns/dnsmessage"
)

// mDNS wire rules (RFC 6762) this responder follows:
//   - it answers A questions (and ANY) for one name, with the IPv4 address of
//     the interface the question came in on;
//   - answers to port 5353 go to the group, carry ID 0, no question, and the
//     cache-flush bit (the name is unique: it holds the device's public ID);
//   - a "legacy" one-shot resolver asks from another port: it gets a unicast
//     answer with its ID and question echoed and a short TTL.

const (
	// ttl is the record lifetime for mDNS caches (RFC 6762 recommends 120 s for host records).
	ttl = 120
	// legacyTTL caps the TTL for one-shot resolvers, which cache like normal DNS.
	legacyTTL = 10
	// cacheFlush and unicastResponse are the top bit of the class field.
	classTopBit = 0x8000
	// Port is the mDNS port.
	Port = 5353
)

var errNotForUs = errors.New("not a question for this name")

// Name is the .local name for a public ID: meteor-<id>.local.
func Name(publicID string) string {
	return "meteor-" + publicID + ".local"
}

// validPublicID accepts the control plane's public IDs (lower-case letters and
// digits, at most 16): they become a DNS label, so nothing else may pass.
func validPublicID(id string) bool {
	if id == "" || len(id) > 16 {
		return false
	}
	for _, r := range id {
		if (r < 'a' || r > 'z') && (r < '0' || r > '9') {
			return false
		}
	}
	return true
}

// answer returns the reply to an mDNS packet, or errNotForUs. legacy says the
// question came from a port other than 5353.
func answer(packet []byte, name string, ip netip.Addr, legacy bool) ([]byte, error) {
	var p dnsmessage.Parser
	h, err := p.Start(packet)
	if err != nil {
		return nil, err
	}
	if h.Response || h.OpCode != 0 {
		return nil, errNotForUs
	}
	qs, err := p.AllQuestions()
	if err != nil {
		return nil, err
	}
	var asked *dnsmessage.Question
	for i := range qs {
		q := &qs[i]
		class := dnsmessage.Class(uint16(q.Class) &^ classTopBit)
		if class != dnsmessage.ClassINET && class != dnsmessage.ClassANY {
			continue
		}
		if q.Type != dnsmessage.TypeA && q.Type != dnsmessage.TypeALL {
			continue
		}
		if sameName(q.Name.String(), name) {
			asked = q
			break
		}
	}
	if asked == nil {
		return nil, errNotForUs
	}
	if legacy {
		return record(name, ip, h.ID, asked, legacyTTL, false)
	}
	return record(name, ip, 0, nil, ttl, true)
}

// announcement is the unsolicited answer sent when the responder starts or the
// address changes, so caches that hold an old address update.
func announcement(name string, ip netip.Addr) ([]byte, error) {
	return record(name, ip, 0, nil, ttl, true)
}

func record(name string, ip netip.Addr, id uint16, q *dnsmessage.Question, seconds uint32, flush bool) ([]byte, error) {
	n, err := dnsmessage.NewName(name + ".")
	if err != nil {
		return nil, err
	}
	class := dnsmessage.ClassINET
	if flush {
		class = dnsmessage.Class(uint16(class) | classTopBit)
	}
	b := dnsmessage.NewBuilder(make([]byte, 0, 128), dnsmessage.Header{ID: id, Response: true, Authoritative: true})
	b.EnableCompression()
	if q != nil {
		if err := b.StartQuestions(); err != nil {
			return nil, err
		}
		echo := *q
		echo.Class = dnsmessage.Class(uint16(echo.Class) &^ classTopBit)
		if err := b.Question(echo); err != nil {
			return nil, err
		}
	}
	if err := b.StartAnswers(); err != nil {
		return nil, err
	}
	if err := b.AResource(dnsmessage.ResourceHeader{Name: n, Class: class, TTL: seconds}, dnsmessage.AResource{A: ip.As4()}); err != nil {
		return nil, err
	}
	return b.Finish()
}

func sameName(asked, name string) bool {
	return strings.EqualFold(strings.TrimSuffix(asked, "."), name)
}
