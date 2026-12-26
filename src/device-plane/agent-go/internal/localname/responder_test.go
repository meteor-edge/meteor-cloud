package localname

import (
	"errors"
	"net"
	"net/netip"
	"testing"

	"golang.org/x/net/dns/dnsmessage"
)

func query(t *testing.T, id uint16, name string, typ dnsmessage.Type, class dnsmessage.Class) []byte {
	t.Helper()
	b := dnsmessage.NewBuilder(nil, dnsmessage.Header{ID: id})
	if err := b.StartQuestions(); err != nil {
		t.Fatal(err)
	}
	if err := b.Question(dnsmessage.Question{Name: dnsmessage.MustNewName(name), Type: typ, Class: class}); err != nil {
		t.Fatal(err)
	}
	out, err := b.Finish()
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func parse(t *testing.T, b []byte) dnsmessage.Message {
	t.Helper()
	var m dnsmessage.Message
	if err := m.Unpack(b); err != nil {
		t.Fatal(err)
	}
	return m
}

var pi = netip.MustParseAddr("192.168.1.40")

func TestAnswersItsNameOnTheGroup(t *testing.T) {
	// Upper case and the unicast-response bit (QU) must not matter.
	q := query(t, 0, "Meteor-K7M2X.local.", dnsmessage.TypeA, dnsmessage.ClassINET|0x8000)
	reply, err := answer(q, Name("k7m2x"), pi, false)
	if err != nil {
		t.Fatal(err)
	}
	m := parse(t, reply)
	if !m.Response || !m.Authoritative || m.ID != 0 || len(m.Questions) != 0 {
		t.Fatalf("header: %+v, questions %d", m.Header, len(m.Questions))
	}
	if len(m.Answers) != 1 {
		t.Fatalf("answers: %d", len(m.Answers))
	}
	a := m.Answers[0]
	if a.Header.Name.String() != "meteor-k7m2x.local." || a.Header.TTL != ttl || uint16(a.Header.Class) != 0x8001 {
		t.Fatalf("answer header: %+v", a.Header)
	}
	if got := netip.AddrFrom4(a.Body.(*dnsmessage.AResource).A); got != pi {
		t.Fatalf("address %s", got)
	}
}

func TestLegacyResolverGetsItsIDAndQuestionBack(t *testing.T) {
	q := query(t, 4242, "meteor-k7m2x.local.", dnsmessage.TypeALL, dnsmessage.ClassINET)
	reply, err := answer(q, Name("k7m2x"), pi, true)
	if err != nil {
		t.Fatal(err)
	}
	m := parse(t, reply)
	if m.ID != 4242 || len(m.Questions) != 1 || m.Questions[0].Name.String() != "meteor-k7m2x.local." {
		t.Fatalf("legacy reply: %+v", m)
	}
	if m.Answers[0].Header.TTL != legacyTTL || m.Answers[0].Header.Class != dnsmessage.ClassINET {
		t.Fatalf("legacy answer header: %+v", m.Answers[0].Header)
	}
}

func TestIgnoresOtherQuestions(t *testing.T) {
	cases := map[string][]byte{
		"other name": query(t, 0, "printer.local.", dnsmessage.TypeA, dnsmessage.ClassINET),
		"AAAA":       query(t, 0, "meteor-k7m2x.local.", dnsmessage.TypeAAAA, dnsmessage.ClassINET),
		"longer":     query(t, 0, "x.meteor-k7m2x.local.", dnsmessage.TypeA, dnsmessage.ClassINET),
	}
	for name, q := range cases {
		if _, err := answer(q, Name("k7m2x"), pi, false); !errors.Is(err, errNotForUs) {
			t.Errorf("%s: err = %v", name, err)
		}
	}
	// Another responder's answer is not a question.
	ann, _ := announcement(Name("k7m2x"), pi)
	if _, err := answer(ann, Name("k7m2x"), pi, false); !errors.Is(err, errNotForUs) {
		t.Errorf("response: err = %v", err)
	}
	if _, err := answer([]byte{1, 2, 3}, Name("k7m2x"), pi, false); err == nil {
		t.Error("garbage: no error")
	}
}

func TestAnnouncementCarriesTheAddress(t *testing.T) {
	b, err := announcement(Name("k7m2x"), pi)
	if err != nil {
		t.Fatal(err)
	}
	m := parse(t, b)
	if !m.Response || len(m.Answers) != 1 || netip.AddrFrom4(m.Answers[0].Body.(*dnsmessage.AResource).A) != pi {
		t.Fatalf("announcement: %+v", m)
	}
}

func TestValidPublicID(t *testing.T) {
	for id, want := range map[string]bool{
		"k7m2x": true, "abcdefgh23456789": true,
		"": false, "K7M2X": false, "k7m2x.evil": false, "a-b": false, "abcdefgh234567891": false,
	} {
		if got := validPublicID(id); got != want {
			t.Errorf("validPublicID(%q) = %v", id, got)
		}
	}
}

func TestUsableSkipsVirtualInterfaces(t *testing.T) {
	up := net.FlagUp | net.FlagMulticast
	for n, want := range map[string]bool{"eth0": true, "wlan0": true, "end0": true, "docker0": false, "veth12": false, "br-3f": false, "wg0": false} {
		if got := usable(net.Interface{Name: n, Flags: up}); got != want {
			t.Errorf("usable(%s) = %v", n, got)
		}
	}
	if usable(net.Interface{Name: "eth0", Flags: net.FlagUp}) {
		t.Error("an interface without multicast is not usable")
	}
}
