// Command conformance runs the shared SDK conformance cases against one SDK runner.
//
//	conformance -runner "python ../python/tests/conformance_runner.py" -dataplane /tmp/dataplane
//
// See sdk/conformance/README.md for the case format and the runner protocol.
package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"regexp"
	"strings"
	"time"

	"github.com/meteor-edge/meteor-cloud/sdk/conformance/internal/harness"
)

func main() {
	runner := flag.String("runner", "", "SDK runner command (split on spaces)")
	cases := flag.String("cases", "cases", "directory of case files")
	dataplane := flag.String("dataplane", os.Getenv("METEORCLOUD_DATAPLANE_BIN"), "data plane binary for real-server cases")
	only := flag.String("run", "", "only cases whose name matches this regular expression")
	verbose := flag.Bool("v", false, "print runner output of failed cases")
	keep := flag.Bool("keep", false, "keep the work directory of failed cases")
	timeout := flag.Duration("timeout", 2*time.Minute, "time limit per case")
	requireAll := flag.Bool("require-all", false, "fail if any selected case is skipped (missing capability or data plane binary)")
	flag.Parse()
	if *runner == "" {
		fmt.Fprintln(os.Stderr, "conformance: -runner is required")
		os.Exit(2)
	}
	list, err := harness.LoadCases(*cases)
	if err != nil {
		fmt.Fprintln(os.Stderr, "conformance:", err)
		os.Exit(2)
	}
	var filter *regexp.Regexp
	if *only != "" {
		if filter, err = regexp.Compile(*only); err != nil {
			fmt.Fprintln(os.Stderr, "conformance: -run:", err)
			os.Exit(2)
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	cmd := strings.Fields(*runner)
	caps, err := harness.Capabilities(ctx, cmd)
	if err != nil {
		fmt.Fprintln(os.Stderr, "conformance:", err)
		os.Exit(2)
	}
	opts := harness.Options{Runner: cmd, DataPlane: *dataplane, Timeout: *timeout, KeepFailed: *keep}
	passed, failed, skipped := 0, 0, 0
	for _, c := range list {
		if filter != nil && !filter.MatchString(c.Name) {
			continue
		}
		res := harness.Run(ctx, c, caps, opts)
		switch {
		case res.Skipped != "":
			skipped++
			fmt.Printf("SKIP %-40s %s\n", c.Name, res.Skipped)
		case res.Passed():
			passed++
			fmt.Printf("PASS %-40s %s\n", c.Name, res.Duration.Round(time.Millisecond))
		default:
			failed++
			fmt.Printf("FAIL %-40s %s\n", c.Name, res.Duration.Round(time.Millisecond))
			for _, p := range res.Problems {
				fmt.Printf("     - %s\n", p)
			}
			if *verbose && res.Output != "" {
				fmt.Printf("     runner output:\n%s\n", indent(res.Output))
			}
		}
		if ctx.Err() != nil {
			break
		}
	}
	fmt.Printf("\n%d passed, %d failed, %d skipped\n", passed, failed, skipped)
	if *requireAll && skipped > 0 {
		fmt.Printf("-require-all: %d case(s) skipped\n", skipped)
		os.Exit(1)
	}
	if failed > 0 || passed == 0 {
		os.Exit(1)
	}
}

func indent(s string) string {
	lines := strings.Split(strings.TrimRight(s, "\n"), "\n")
	if len(lines) > 80 {
		lines = append([]string{"…"}, lines[len(lines)-80:]...)
	}
	return "       " + strings.Join(lines, "\n       ")
}
