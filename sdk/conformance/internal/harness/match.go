package harness

import (
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"sort"
	"strings"
)

// Match compares an actual JSON value with an expectation and returns every
// difference, each prefixed with its path.
//
// Rules:
//   - an object matches when every expected key matches (extra actual keys are fine);
//     an expected null matches a missing or null actual value
//   - an array matches element by element and must have the same length
//   - numbers compare as numbers, strings and booleans exactly
//   - an object whose keys all start with "$" is a matcher:
//     $len (number or matcher), $gte, $lte, $gt, $lt, $exists (bool),
//     $pattern (regular expression), $oneOf (list of values),
//     $each (matcher for every element), $contains (list: each matches some element),
//     $sum ({field: matcher}: sum of that field over the array), $not (matcher)
func Match(expected, actual any) []string {
	var diffs []string
	match("", expected, actual, &diffs)
	return diffs
}

func match(path string, expected, actual any, diffs *[]string) {
	fail := func(format string, args ...any) {
		p := path
		if p == "" {
			p = "$"
		}
		*diffs = append(*diffs, p+": "+fmt.Sprintf(format, args...))
	}
	switch exp := expected.(type) {
	case nil:
		if actual != nil {
			fail("want null, got %s", short(actual))
		}
	case map[string]any:
		if isMatcher(exp) {
			matchOps(path, exp, actual, diffs)
			return
		}
		act, ok := actual.(map[string]any)
		if !ok {
			fail("want an object, got %s", short(actual))
			return
		}
		keys := make([]string, 0, len(exp))
		for k := range exp {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			match(path+"."+k, exp[k], act[k], diffs)
		}
	case []any:
		act, ok := actual.([]any)
		if !ok {
			fail("want an array, got %s", short(actual))
			return
		}
		if len(act) != len(exp) {
			fail("want %d elements, got %d: %s", len(exp), len(act), short(actual))
			return
		}
		for i := range exp {
			match(fmt.Sprintf("%s[%d]", path, i), exp[i], act[i], diffs)
		}
	case float64:
		act, ok := actual.(float64)
		// An expected whole number (sequence number, count) must match exactly. An
		// expected fraction (a measurement, a computed average) allows rounding.
		if exp == math.Trunc(exp) {
			ok = ok && act == exp
		} else {
			ok = ok && math.Abs(act-exp) <= 1e-9*math.Abs(exp)
		}
		if !ok {
			fail("want %v, got %s", exp, short(actual))
		}
	default:
		if fmt.Sprint(expected) != fmt.Sprint(actual) || fmt.Sprintf("%T", expected) != fmt.Sprintf("%T", actual) {
			fail("want %s, got %s", short(expected), short(actual))
		}
	}
}

func isMatcher(m map[string]any) bool {
	if len(m) == 0 {
		return false
	}
	for k := range m {
		if !strings.HasPrefix(k, "$") {
			return false
		}
	}
	return true
}

func matchOps(path string, ops map[string]any, actual any, diffs *[]string) {
	fail := func(format string, args ...any) {
		p := path
		if p == "" {
			p = "$"
		}
		*diffs = append(*diffs, p+": "+fmt.Sprintf(format, args...))
	}
	names := make([]string, 0, len(ops))
	for k := range ops {
		names = append(names, k)
	}
	sort.Strings(names)
	for _, op := range names {
		arg := ops[op]
		switch op {
		case "$len":
			n, ok := length(actual)
			if !ok {
				fail("$len: not an array, object or string: %s", short(actual))
				continue
			}
			match(path+".$len", arg, float64(n), diffs)
		case "$gte", "$lte", "$gt", "$lt":
			want, ok1 := arg.(float64)
			got, ok2 := actual.(float64)
			if !ok1 || !ok2 {
				fail("%s: want numbers, got %s", op, short(actual))
				continue
			}
			okCmp := map[string]bool{"$gte": got >= want, "$lte": got <= want, "$gt": got > want, "$lt": got < want}[op]
			if !okCmp {
				fail("want %s %v, got %v", op[1:], want, got)
			}
		case "$exists":
			want, _ := arg.(bool)
			if (actual != nil) != want {
				fail("$exists %v, got %s", want, short(actual))
			}
		case "$pattern":
			s, ok := actual.(string)
			re, err := regexp.Compile(fmt.Sprint(arg))
			if err != nil {
				fail("bad $pattern: %v", err)
			} else if !ok || !re.MatchString(s) {
				fail("want a string matching %q, got %s", arg, short(actual))
			}
		case "$oneOf":
			list, _ := arg.([]any)
			found := false
			for _, v := range list {
				if len(Match(v, actual)) == 0 {
					found = true
					break
				}
			}
			if !found {
				fail("want one of %s, got %s", short(arg), short(actual))
			}
		case "$each":
			arr, ok := actual.([]any)
			if !ok {
				fail("$each: want an array, got %s", short(actual))
				continue
			}
			for i, v := range arr {
				match(fmt.Sprintf("%s[%d]", path, i), arg, v, diffs)
			}
		case "$contains":
			arr, ok := actual.([]any)
			list, _ := arg.([]any)
			if !ok {
				fail("$contains: want an array, got %s", short(actual))
				continue
			}
			for _, want := range list {
				found := false
				for _, v := range arr {
					if len(Match(want, v)) == 0 {
						found = true
						break
					}
				}
				if !found {
					fail("no element matches %s in %s", short(want), short(actual))
				}
			}
		case "$sum":
			arr, ok := actual.([]any)
			fields, _ := arg.(map[string]any)
			if !ok {
				fail("$sum: want an array, got %s", short(actual))
				continue
			}
			for field, want := range fields {
				total := 0.0
				for _, v := range arr {
					if obj, ok := v.(map[string]any); ok {
						if n, ok := obj[field].(float64); ok {
							total += n
						}
					}
				}
				match(path+".$sum."+field, want, total, diffs)
			}
		case "$not":
			if len(Match(arg, actual)) == 0 {
				fail("want not %s, got %s", short(arg), short(actual))
			}
		default:
			fail("unknown matcher %s", op)
		}
	}
}

func length(v any) (int, bool) {
	switch x := v.(type) {
	case []any:
		return len(x), true
	case map[string]any:
		return len(x), true
	case string:
		return len(x), true
	}
	return 0, false
}

func short(v any) string {
	raw, err := json.Marshal(v)
	if err != nil {
		return fmt.Sprint(v)
	}
	s := string(raw)
	if len(s) > 300 {
		s = s[:300] + "…"
	}
	return s
}

// MatchSubsequence reports whether the matchers appear in actual in order, with
// gaps allowed, and the first matcher that could not be found.
func MatchSubsequence(want []any, actual []any) (bool, int) {
	i := 0
	for _, v := range actual {
		if i < len(want) && len(Match(want[i], v)) == 0 {
			i++
		}
	}
	return i == len(want), i
}
