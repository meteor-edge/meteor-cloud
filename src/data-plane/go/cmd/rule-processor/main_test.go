package main

import (
	"slices"
	"testing"

	"meteorcloud/dataplane/internal/natsjs"
)

// Application events are read only when switched on, so a stream without app.v1.>
// (the default before app events) never breaks the consumer.
func TestRuleSubjects(t *testing.T) {
	e := &natsjs.Env{}
	if got := ruleSubjects(e); !slices.Equal(got, natsjs.DeviceSubjects) {
		t.Fatalf("off: %v", got)
	}
	t.Setenv("RULES_APP_EVENTS", "true")
	if got := ruleSubjects(e); !slices.Equal(got, natsjs.DefaultSubjects) {
		t.Fatalf("on: %v", got)
	}
	if loadEngineConfig(e).appPerSecond != 0 {
		t.Fatal("the per-organization limit is off by default")
	}
}
